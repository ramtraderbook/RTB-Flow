# Exploration: Supervisor Data Safety Contract

## Current State

### Supervisor (`scripts/supervisor.py`)
- 1513-line synchronous supervisor managing backend (uvicorn), frontend (npm), and DepthHFRecorder
- Health check via `GET /health/hot-path` every 30s; `healthy:true/false` drives restart decisions
- Port 8000 ownership via `_find_rtb_backend_pids()` (PowerShell `Get-CimInstance`) with `--app-dir` marker as primary trust signal
- Cooldown: 3 restarts in 10min → 30min cooldown (state persisted to `supervisor_state.json` via atomic temp+replace)
- Orphan sweep: startup + each `_restart_backend()` kills stale uvicorn processes
- Frontend: started once, never restarted; raw `_kill_port(5173)` on shutdown

### Data Downloader (`backend/backtest/data_downloader.py`)
- Klines 1m and OI history use `datetime.datetime.combine(date, datetime.time.min).timestamp()` for day window boundaries
- This is **local timezone** — not UTC. On a machine with non-UTC local time, day boundaries shift relative to Binance's UTC-based data partitioning
- aggTrades downloader uses data.binance.vision ZIPs (inherently UTC-named by date) — no timestamp arithmetic needed
- Atomic writes: `tempfile.mkstemp` + `os.replace` ✅
- Parquet validation: checks existence + readability + non-empty + expected columns ✅

### DepthHFRecorder (`backend/recorder/depth_hf_recorder.py`)
- 1s snapshots to daily Parquet files (`data/btcusdt/depth_snapshots/YYYY-MM-DD.parquet`)
- Buffer: 3600 records; periodic flush every 300s + flush-on-full
- `_flush_lock` serializes periodic + buffer-full flushes (prevents read-modify-write race on same Parquet)
- Sidecar recovery: if existing Parquet is corrupt, writes new data to `{date}.recovery_{ns}.parquet`
- **Interprocess race**: two backends writing to the same daily Parquet file concurrently. The supervisor's orphan sweep mitigates this but has a window between detection and kill where concurrent writes can occur
- `stop()` cancels in-flight flush tasks before final flush ✅

### Live Routes (`backend_nautilus/api/live_routes.py`)
- `_HEARTBEAT_STALE_S = 6.0` — snapshot considered dead if heartbeat > 6s old
- Publisher writes heartbeat every ~0.5s

### Trading Supervisor (`scripts/trading_supervisor.py`)
- `HEARTBEAT_STALE_S = 45.0` — node considered hung if heartbeat > 45s old
- **Mismatch**: live_routes uses 6s, trading_supervisor uses 45s for the same heartbeat field
- Both read `heartbeat_ts` in milliseconds from the same snapshot files

---

## Affected Areas

- `scripts/supervisor.py` — port trust, restart policy, recorder control, orphan sweep, frontend kill
- `backend/backtest/data_downloader.py` — UTC day window bug in klines/OI downloaders
- `backend/recorder/depth_hf_recorder.py` — interprocess Parquet race, sidecar recovery visibility
- `backend/backtest/data_loader.py` — availability check (only checks file existence, not validity)
- `backend_nautilus/api/live_routes.py` — heartbeat threshold (6s) vs trading_supervisor (45s)
- `scripts/trading_supervisor.py` — heartbeat threshold mismatch
- `docs/DEPTH_AND_SUPERVISOR.md` — docs say "mata proceso en puerto 8000" (imprecise after trust-gate work)
- `docs/PLAYWRIGHT_VISUAL_TESTING.md` — uses `--app-dir .` (relative), but supervisor uses absolute `--app-dir <ROOT_DIR>`

---

## Verified Knots and Evidence

### KNOT-1: Untrusted Port 8000 → No Restart, No Cooldown Break
**Severity: P0**
**Evidence**: `supervisor.py:1117-1132` — when port 8000 is occupied by an untrusted process, the supervisor skips the entire lifecycle iteration. If the backend is truly down (not responding to health), but some other process holds port 8000, the supervisor logs a debug message and does nothing. No restart, no cooldown activation, no recorder control. The system stays in a zombie state indefinitely.

**Current behavior**: The trust gate at line 1121 catches untrusted occupants. But the consequence is silent no-op — the operator gets no actionable signal (only a DEBUG log).

**Root cause**: The trust gate correctly prevents killing untrusted processes, but has no escalation path for "port occupied by unknown process AND our backend is dead."

### KNOT-2: Local Timezone in Kline/OI Day Windows
**Severity: P0**
**Evidence**: `data_downloader.py:68-73` and `data_downloader.py:282-287`:
```python
start_ts = int(
    datetime.datetime.combine(date, datetime.time.min).timestamp() * 1000
)
end_ts = int(
    datetime.datetime.combine(date, datetime.time.max).timestamp() * 1000
)
```
`datetime.datetime.combine(date, datetime.time.min)` creates a naive datetime. `.timestamp()` converts from **local timezone** to epoch. On a machine with UTC-3 (e.g., Argentina), `2026-03-01 00:00:00` becomes `2026-02-28 21:00:00 UTC`, shifting the day window by 3 hours. Binance partitions data by UTC day.

**Impact**: Downloaded klines and OI data may have missing or duplicate rows at day boundaries. For aggTrades this is not an issue (ZIP files are UTC-named).

### KNOT-3: No-Response Debounce (Backend Busy ≠ Dead)
**Severity: P1**
**Evidence**: `supervisor.py:1161-1178` — when `/recorder/depth-hf/status` returns `None` (timeout), the supervisor increments `recorder_not_running_count`. After `RECORDER_RESTART_CONSECUTIVE_FAILS` (2) consecutive timeouts, it restarts the recorder.

**Problem**: A backend that's busy (heavy LLM run, backtest, event loop lag) will timeout on the status endpoint. Two consecutive 30s cycles = 60s of busy triggers a recorder restart. This is a false positive under load. The current debounce (2 cycles) may be too aggressive for heavy workloads.

**Mitigation already in place**: The comment at line 1163 acknowledges this. But the threshold is hardcoded and not tunable per workload.

### KNOT-4: DepthHFRecorder Interprocess Parquet Race
**Severity: P1**
**Evidence**: `depth_hf_recorder.py:201-300` — the `_write_parquet` method does read-modify-write on daily Parquet files. The `_flush_lock` serializes flushes within a single process. But if two backend processes exist (orphan + new), both write to the same daily Parquet concurrently.

**Current mitigation**: Supervisor's orphan sweep at startup and restart kills stale backends. But there's a window: between the new backend starting and the orphan being detected+killed, concurrent writes can corrupt the Parquet.

**Sidecar recovery**: The sidecar path (`{date}.recovery_{ns}.parquet`) catches corrupt reads but doesn't prevent the race. The sidecar files are never automatically merged back.

### KNOT-5: Heartbeat Threshold Mismatch (6s vs 45s)
**Severity: P1**
**Evidence**:
- `live_routes.py:88`: `_HEARTBEAT_STALE_S = 6.0`
- `trading_supervisor.py:133`: `HEARTBEAT_STALE_S = 45.0`

Both read `heartbeat_ts` from the same snapshot files. The live_routes API considers a session dead after 6s without heartbeat; the trading_supervisor waits 45s. If a session is alive (heartbeat < 6s), both agree it's running. But in the 6-45s window, live_routes says "offline" while trading_supervisor says "running" — the operator sees contradictory status.

**Impact**: The frontend (via live_routes) shows "offline" while the trading_supervisor keeps the node alive. The operator may issue a `/stop` for a session the supervisor will immediately restart.

### KNOT-6: `_wait_for_backend` Accepts `healthy:false`
**Severity: P1**
**Evidence**: `supervisor.py:559-573`:
```python
def _wait_for_backend(...):
    ...
    if _get("/health/hot-path") is not None:
        return True
```
The function returns `True` if the endpoint responds at all, regardless of the `healthy` field. A degraded backend (healthy=false) passes the startup check.

**Impact**: After a restart, the supervisor declares success even if the hot path is degraded. The recorder starts against a degraded backend.

### KNOT-7: Frontend 5173 Raw Kill
**Severity: P2**
**Evidence**: `supervisor.py:952-954`:
```python
killed_fe = _kill_port(5173)
if killed_fe and killed_fe != fe_pid:
    logger.info("Proceso residual en puerto 5173 (PID %d) terminado", killed_fe)
```
On shutdown, the supervisor kills whatever process is on port 5173 without trust verification. Unlike port 8000 (which has `_is_pid_trusted_backend`), port 5173 has no ownership check.

**Impact**: Low — frontend is not critical. But if another service uses port 5173, it would be killed.

### KNOT-8: Docs Imprecision
**Severity: P2**
**Evidence**:
- `docs/DEPTH_AND_SUPERVISOR.md:68`: "Mata el proceso en puerto 8000" — this is no longer accurate after the trust-gate work. The supervisor only kills trusted processes.
- `docs/PLAYWRIGHT_VISUAL_TESTING.md:31`: Uses `--app-dir .` (relative). The supervisor uses `--app-dir <ROOT_DIR>` (absolute). The relative form works from the project root but is fragile if cwd differs.

---

## Proposed Invariants / Contract Bullets

### Supervisor Ownership Contract
1. **INV-PORT-TRUST**: Port 8000 occupant MUST be verified as project-owned (`--app-dir` marker or venv ExecutablePath) before ANY control-plane action (kill, recorder start/stop, health evaluation).
2. **INV-NO-KILL-UNTRUSTED**: A process on port 8000 that fails trust verification MUST NOT be killed. The supervisor MUST escalate (ERROR log, operator notification) instead.
3. **INV-ORPHAN-SWEEP**: Orphan uvicorn processes (project-owned but not port-listening) MUST be detected and killed at startup and before each restart.
4. **INV-HEALTH-HONEST**: `_wait_for_backend` MUST check `healthy:true` (not just HTTP 200) before declaring startup success.
5. **INV-COOLDOWN-PERSIST**: Cooldown state MUST survive supervisor crashes (atomic write to `supervisor_state.json`).
6. **INV-COOLDOWN-RESET**: Cooldown timestamps older than the sliding window MUST be purged on state load.

### Restart Policy Contract
7. **INV-RESTART-REASON**: Every restart MUST be logged with the triggering condition (degraded count, no-response, manual).
8. **INV-NO-RESTART-UNTRUSTED**: If port 8000 is occupied by an untrusted process, the supervisor MUST NOT restart. It MUST log ERROR and wait for operator intervention.
9. **INV-DEBOUNCE-REASONABLE**: No-response debounce MUST distinguish "backend busy" from "backend dead." Timeout on status endpoint alone is insufficient evidence of death.

### Recorder Control-Plane Contract
10. **INV-RECORDER-GATED**: All recorder control-plane calls (start/stop/status) MUST be gated behind port trust verification.
11. **INV-RECORDER-FLUSH-BEFORE-KILL**: Before killing the backend, the supervisor MUST attempt a bounded flush of the HFRecorder (max 15s).
12. **INV-RECORDER-CONFIRM-STOP**: After requesting recorder stop, the supervisor MUST poll until confirmed stopped or timeout.

### Data Safety Contract
13. **INV-UTC-DAY-WINDOWS**: Kline and OI downloaders MUST use UTC day boundaries (`datetime.datetime.combine(date, datetime.time.min, tzinfo=timezone.utc)`) for API request timestamps.
14. **INV-ATOMIC-WRITE**: All Parquet writes MUST use temp-file + `os.replace` pattern.
15. **INV-PARQUET-VALIDATE**: Before skipping a download, the existing Parquet MUST be validated (readable, non-empty, expected columns).
16. **INV-SIDECAR-RECOVERY**: When a daily Parquet is corrupt, new data MUST be written to a sidecar file, never overwriting the corrupt original.
17. **INV-SINGLE-PROCESS-RECORDER**: Only one backend process MUST write to a given daily Parquet file. Orphan sweep is the enforcement mechanism.

### Heartbeat Contract
18. **INV-HEARTBEAT-CONSISTENT**: All consumers of `heartbeat_ts` from snapshot files MUST use the same staleness threshold, or document the divergence and its rationale.

---

## Approaches

### Approach A: Targeted Fixes (Minimal)
Fix each knot individually without introducing a formal contract document.

- **Pros**: Low effort, incremental, no process overhead
- **Cons**: Warnings keep regenerating because there's no shared invariant reference. Each fix is isolated; future changes reintroduce issues.
- **Effort**: Low

### Approach B: Formal Contract + Enforcement (Recommended)
Define the invariants as a contract (this exploration), then implement fixes that enforce each invariant with tests.

- **Pros**: Single source of truth for ownership/restart/recorder/data safety. Tests verify invariants, not just behavior. Future changes reference the contract.
- **Cons**: More upfront effort. Requires writing scenario-level tests.
- **Effort**: Medium

### Approach C: Full Supervisor Rewrite
Rewrite `scripts/supervisor.py` with the contract baked into the architecture.

- **Pros**: Clean slate, no legacy debt
- **Cons**: High risk, high effort, existing behavior is mostly correct. The knots are edge cases, not architectural failures.
- **Effort**: High

---

## Recommendation

**Approach B: Formal Contract + Enforcement.** The existing supervisor code is solid — the knots are edge cases and missing invariants, not architectural failures. A formal contract with targeted fixes and scenario-level tests gives the highest safety-per-effort ratio.

Key actions:
1. Fix UTC day windows in data_downloader (P0, trivial fix)
2. Make `_wait_for_backend` check `healthy:true` (P1, trivial fix)
3. Add escalation path for untrusted port occupant (P0, moderate)
4. Align heartbeat thresholds or document divergence (P1, trivial)
5. Add scenario-level tests for restart/recorder/data flows (medium)
6. Update docs to reflect current trust-gate behavior (P2, trivial)

---

## Risks to Cached Data and Backtest↔Paper/Live Fidelity

1. **UTC day window bug** → Downloaded klines/OI may have gaps or duplicates at day boundaries. If indicator cache is built from this data, the cache inherits the error. Strategies tested on corrupt cache may show false edge.
2. **Interprocess Parquet race** → Corrupt depth_snapshots Parquet. If used in backtesting (`mode=full`), corrupt data produces unreliable results.
3. **Restart during recorder flush** → Buffer data lost (up to 3600 records / 1 hour). Impact: depth data gaps for the affected period.
4. **Degraded backend accepted at startup** → Recorder starts against a backend with stale data sources. First minutes of recording may have stale prices.

---

## Recommended Test Strategy

### Scenario-Level Tests Needed (not just helper tests)

1. **Supervisor restart trust gate**: Given port 8000 occupied by untrusted process AND backend dead → supervisor does NOT kill, logs ERROR, waits for operator.
2. **Supervisor restart healthy check**: Given backend responds HTTP 200 but `healthy:false` → `_wait_for_backend` returns False, triggers restart.
3. **Supervisor cooldown persistence**: Given supervisor crashes during cooldown → new supervisor instance loads state, respects remaining cooldown.
4. **Supervisor orphan sweep**: Given 2 stale uvicorn processes + 1 listening on port 8000 → startup kills only the 2 orphans, keeps the listener.
5. **Data downloader UTC boundaries**: Given local timezone UTC-3 → kline download uses UTC day boundaries (not shifted by 3h).
6. **DepthHFRecorder sidecar recovery**: Given corrupt daily Parquet → new data writes to sidecar, original preserved.
7. **Heartbeat threshold alignment**: Given snapshot with heartbeat 10s old → live_routes and trading_supervisor agree on alive/dead status (or document why they differ).
8. **No-response debounce**: Given backend busy for 90s (status timeouts) → supervisor does NOT restart recorder (debounce window not exceeded).

---

## What Should NOT Be Included

1. **Real-money B5 work** — postponed; this change is about reliability contracts, not execution path to real trading.
2. **Broad frontend ownership** — frontend port 5173 kill without trust is a P2; fix only if trivial.
3. **Speculative warnings** — only address knots with verified evidence in code. No "what if" scenarios.
4. **Nautilus live architecture changes** — heartbeat threshold alignment is a constant-level fix, not an architecture change.
5. **Full supervisor rewrite** — existing architecture is sound; target edge cases only.

---

## Proposed Scope Boundary for Proposal/Spec/Design/Tasks

**IN SCOPE:**
- UTC day window fix in `data_downloader.py` (klines + OI)
- `_wait_for_backend` healthy:true check
- Untrusted port escalation path (ERROR log + optional notification)
- Heartbeat threshold alignment or documented divergence
- Doc updates for trust-gate behavior
- Scenario-level tests for the 8 scenarios above

**OUT OF SCOPE:**
- Real-money execution (B5)
- Frontend 5173 trust gate (P2, separate change)
- Supervisor rewrite
- Nautilus live architecture changes
- Sidecar auto-merge (separate change)

---

## Ready for Proposal

**Yes.** The exploration has identified 8 verified knots with code evidence, proposed 18 invariants, and defined a clear scope boundary. The recommended approach (B: Formal Contract + Enforcement) balances safety and effort. The orchestrator can proceed to `sdd-propose`.
