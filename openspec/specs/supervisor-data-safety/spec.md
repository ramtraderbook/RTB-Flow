# Supervisor Data Safety Specification

## Purpose

Reliability contract for the supervisor/data-pipeline boundary. Covers port-8000
ownership trust, restart policy with reason-specific debounce, recorder
control-plane safety, downloader UTC day windows, DepthHF single-writer
enforcement, and sidecar recovery visibility. Excludes real-money B5 execution
and frontend port 5173 trust (separate changes).

---

## Requirements

### Requirement: Project-Owned Port-8000 Trust Gate

The supervisor MUST treat port 8000 as project-owned. When the occupant is not
the expected RTB-Flow backend, the supervisor MUST log ERROR identifying the
untrusted occupant and wait. It SHALL NOT silently proceed or no-op.

#### Scenario: Trusted occupant

- GIVEN port 8000 is bound by the project backend process
- WHEN supervisor performs its trust check
- THEN it proceeds with normal operations

#### Scenario: Untrusted occupant escalation

- GIVEN port 8000 is bound by a non-project process
- WHEN supervisor performs its trust check
- THEN an ERROR is logged with occupant identity (pid/command)
- AND supervisor enters a wait state (does not proceed silently)

---

### Requirement: No Control-Plane Interaction with Untrusted Backend

The supervisor MUST NOT kill, adopt, or send control-plane commands (stop,
flush, restart, health-query) to an untrusted port-8000 occupant.

#### Scenario: Untrusted occupant blocks control actions

- GIVEN port 8000 hosts an untrusted process
- WHEN supervisor evaluates restart, stop, or flush actions
- THEN no kill signal, adopt, or control command is sent to that process
- AND the action is logged as skipped with reason "untrusted_occupant"

---

### Requirement: Healthy-True Gate for Backend Readiness

`_wait_for_backend` MUST require a health response containing `healthy: true`,
not merely HTTP 200. A 200 response without `healthy: true` SHALL be treated as
not-ready.

#### Scenario: HTTP 200 without healthy flag

- GIVEN backend returns HTTP 200 with body `{healthy: false}` or no healthy key
- WHEN `_wait_for_backend` evaluates the response
- THEN it continues waiting and does not report backend as ready

#### Scenario: Healthy response

- GIVEN backend returns HTTP 200 with `{healthy: true}`
- WHEN `_wait_for_backend` evaluates the response
- THEN it reports backend as ready and returns

---

### Requirement: Restart Debounce with Reason-Specific Handling

The supervisor MUST distinguish busy (transient load ≤ 90s) from dead
(unresponsive beyond ceiling) via bounded exponential backoff. It SHALL NOT
restart a backend that is merely busy.

#### Scenario: Transient busy within ceiling

- GIVEN backend is unresponsive due to a bounded operation (< 90s)
- WHEN supervisor detects no-response
- THEN it applies exponential backoff up to the busy ceiling
- AND does not restart during the backoff window

#### Scenario: Dead backend after ceiling

- GIVEN backend has been unresponsive beyond the busy ceiling
- WHEN backoff expires without any response
- THEN supervisor triggers a restart with reason "dead"
- AND the restart reason is persisted in the cooldown state

---

### Requirement: UTC Day Windows for Kline and OI Downloads

All kline and OI day-boundary calculations in `data_downloader.py` MUST use UTC
midnight regardless of host local timezone.

#### Scenario: Host in non-UTC timezone

- GIVEN host local time is UTC-3 (or any non-UTC offset)
- WHEN downloader computes day boundaries for a date range
- THEN boundaries align to UTC midnight, not local midnight

#### Scenario: Cross-midnight UTC boundary

- GIVEN a download request spanning a UTC midnight
- WHEN klines or OI data are fetched and stored
- THEN each day's file contains only that UTC day's candles/data points

---

### Requirement: Parquet Validation Before Skip-Download

The data loader MUST validate parquet file structural validity (readable
footer/schema) before deciding to skip re-download for an existing date.

#### Scenario: Corrupt parquet file

- GIVEN a parquet file exists but has an unreadable footer or invalid schema
- WHEN data loader checks file availability
- THEN it flags the file as invalid and triggers re-download for that date

#### Scenario: Valid parquet file

- GIVEN a structurally valid parquet file exists for the requested date
- WHEN data loader checks file availability
- THEN it skips download for that date

---

### Requirement: DepthHF Single-Writer Protection

DepthHFRecorder MUST enforce single-writer access to its parquet output path.
A second concurrent writer attempt MUST be rejected or deferred.

#### Scenario: Second writer attempt blocked

- GIVEN a DepthHFRecorder instance is actively writing to a parquet path
- WHEN a second instance attempts to write to the same path
- THEN the second instance receives an error or defers to the active writer

#### Scenario: Orphan writer detected via sweep

- GIVEN a stale lock or sidecar from a dead writer exists beyond the sweep window
- WHEN a new writer starts
- THEN it detects the orphan and takes over safely after logging the orphan pid

---

### Requirement: Sidecar Recovery Visibility

Sidecar parquet files from DepthHF crash recovery MUST be reported to the
operator for review. The system SHALL NOT auto-merge sidecars into daily files.

#### Scenario: Sidecar present after crash recovery

- GIVEN a sidecar parquet exists from a previous incomplete session
- WHEN DepthHFRecorder starts a new session
- THEN it logs the sidecar path, size, and row count for operator review
- AND does not merge the sidecar into the daily parquet automatically

---

### Requirement: Scenario-Level Test Coverage

The implementation MUST include scenario-level tests covering each requirement
above. Tests SHALL reside in `backend/tests/test_supervisor_reliability.py`.

| Test | Covers Requirement |
|------|-------------------|
| `test_utc_day_boundaries` | UTC Day Windows |
| `test_healthy_true_gate` | Healthy-True Gate |
| `test_trust_gate_escalation` | Port-8000 Trust Gate |
| `test_cooldown_persistence` | Restart Debounce |
| `test_orphan_sweep` | DepthHF Single-Writer |
| `test_sidecar_recovery_visibility` | Sidecar Recovery |
| `test_heartbeat_consistency` | (paper-session-control delta) |

#### Scenario: All tests pass

- GIVEN the implementation is complete
- WHEN `pytest backend/tests/test_supervisor_reliability.py` runs
- THEN all 7 tests pass with no regressions in `pytest backend/tests`
