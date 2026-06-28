# Supervisor Data Safety Contract

> **Source of truth** for invariants governing the supervisor/data-pipeline boundary.
> Every invariant is backed by a scenario-level test in
> `backend/tests/test_supervisor_reliability.py`.

## Invariants

### I-1: Port-8000 Ownership (Trust Gate)

The supervisor MUST treat port 8000 as project-owned. The occupant is trusted
only when it passes the boundary-safe `--app-dir <ROOT_DIR>` marker check via
`_get_backend_trust()`. When the occupant is untrusted:

- An ERROR is logged with occupant identity (PID, reason).
- The supervisor enters a wait state — no silent no-op.
- All control-plane actions (restart, stop, flush, recorder) are skipped with
  reason `untrusted_occupant`.

**Test**: `test_trust_gate_escalation` · **Helper**: `BackendTrust` frozen dataclass
with `status: free | trusted | untrusted`, `pid`, `reason`.

### I-2: Healthy-True Gate

`_wait_for_backend()` MUST require `healthy: true` in the `/health/hot-path`
response. A bare HTTP 200 or `healthy: false` is treated as not-ready.

**Test**: `test_healthy_true_gate`

### I-3: Restart Debounce (Reason-Specific)

The supervisor MUST distinguish busy (transient load ≤ 90s) from dead
(unresponsive beyond ceiling) via bounded exponential backoff:

- `_compute_no_response_backoff()`: base 5s, ceiling 90s.
- Below ceiling: backend is BUSY — no restart.
- At ceiling: backend is DEAD — restart triggered with reason `dead`.

Separate counters track each failure mode:

| Counter | Condition | Meaning |
|---------|-----------|---------|
| `backend_no_response_count` | Health endpoint returns `None` | Backend unreachable |
| `hot_path_degraded_count` | `healthy: false` response | Subsystems not ready |
| `recorder_status_timeout_count` | Recorder endpoint timeout | Backend busy (load) |
| `recorder_not_running_count` | `running: false` status | Recorder crashed/stopped |

**Tests**: `test_cooldown_persistence`, `test_no_response_backoff_constants_exist`,
`test_compute_backoff_increases`, `test_compute_backoff_capped_at_ceiling`,
`test_backoff_hits_ceiling_exactly`

### I-4: No Control-Plane Interaction with Untrusted Backend

The supervisor MUST NOT kill, adopt, flush, restart, or query an untrusted
port-8000 occupant. Every control-plane path gates through `_is_port_8000_trusted()`
or `_get_backend_trust()` before acting.

**Test**: `test_untrusted_action_block`

### I-5: DepthHF Flush-Before-Kill

Before killing the backend, the supervisor MUST flush the DepthHF recorder and
confirm it has stopped (`confirm_stop()`). This prevents data loss in the
in-memory buffer.

**Test**: `test_confirm_stop`

### I-6: DepthHF Orphan Sweep

On supervisor startup, stale DepthHF writer markers (`.writer_lock`) whose
holder PID is dead MUST be removed. This prevents a dead recorder from blocking
a new session indefinitely.

**Test**: `test_orphan_sweep`

### I-7: DepthHF Single-Writer Safety

DepthHFRecorder MUST enforce single-writer access via an atomic marker
(`os.O_CREAT | os.O_EXCL` in `depth_snapshots/.writer_lock`). A second
concurrent writer attempt is rejected.

TOCTOU guard: when a stale marker is removed and re-acquired, the code catches
`FileExistsError` and returns `False` instead of crashing — another process may
have created a fresh marker between the remove and the open.

**Tests**: `test_writer_marker_created_on_start`, `test_writer_marker_released_on_stop`,
`test_start_fails_when_marker_held_by_live_process`

### I-8: DepthHF Sidecar Visibility

Sidecar Parquet files (`*recovery_*.parquet`) from crash recovery MUST be
reported to the operator for review. The system SHALL NOT auto-merge sidecars
into daily files.

Sidecars are logged at WARNING level on session start with path, size, and row
count. They are also exposed in `get_status()` under `recovery_sidecars_count`
and `recovery_sidecars`.

**Tests**: `test_recovery_sidecars_in_status`, `test_sidecar_logging_in_start`

### I-9: UTC Day Windows for Downloads

All kline and OI day-boundary calculations in `data_downloader.py` MUST use UTC
midnight (`_utc_day_bounds()`) regardless of host local timezone. The helper
produces timezone-aware `datetime` objects with `tzinfo=datetime.timezone.utc`
and converts to ms timestamps via `.timestamp()`.

**Tests**: `test_utc_day_bounds_*` (5 cases: function exists, midnight ms,
24h span, DST immunity, epoch day)

### I-10: Parquet Structural Validation

The data loader MUST validate parquet file structural integrity (readable
footer/schema) via `_validate_parquet_structural()` before treating a file as
available. Corrupt files are flagged as missing in `check_data_availability()`,
triggering re-download.

**Tests**: `test_valid_parquet_passes`, `test_corrupt_file_fails`,
`test_empty_file_fails`, `test_missing_file_fails`

### I-11: Heartbeat Constant Consistency

Both `backend_nautilus/api/live_routes.py` and `scripts/trading_supervisor.py`
MUST import `HEARTBEAT_STALE_S` from a single shared source:
`backend_nautilus/heartbeat_contract.py`. Value: `45.0` seconds.

**Tests**: `test_heartbeat_constant_shared_source`,
`test_trading_supervisor_uses_shared_constant`,
`test_heartbeat_constant_is_positive`

## Out of Scope (separate changes)

- Frontend port 5173 trust gate (P2)
- Sidecar auto-merge into daily Parquet
- Broad supervisor rewrite / Nautilus live architecture changes
- Real-money B5 execution

## Verification

```bash
# Run all contract tests
python -m pytest backend/tests/test_supervisor_reliability.py -v

# Run targeted regression tests
python -m pytest backend/tests/test_data_downloader.py -v
python -m pytest backend/tests/test_depth_hf_recorder.py -v
```

## References

- `scripts/supervisor.py` — Supervisor 24/7 with trust gate, debounce, orphan sweep
- `backend/recorder/depth_hf_recorder.py` — DepthHF recorder with writer marker
- `backend/backtest/data_downloader.py` — Data downloader with UTC day windows
- `backend/backtest/data_loader.py` — Data loader with parquet validation
- `backend_nautilus/heartbeat_contract.py` — Shared heartbeat constant
- `docs/DEPTH_AND_SUPERVISOR.md` — Depth recorders and supervisor operational docs
