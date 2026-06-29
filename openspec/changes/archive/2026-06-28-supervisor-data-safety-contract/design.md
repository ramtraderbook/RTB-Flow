# Design: Supervisor Data Safety Contract

## Technical Approach

Implement the reliability contract as narrow guardrails around the existing supervisor, downloader, DepthHF recorder, and Nautilus heartbeat consumers. No process-model rewrite: add explicit trust/status helpers, reason-specific counters, UTC timestamp helpers, a stdlib single-writer marker, and scenario tests that lock the invariants.

## Architecture Decisions

| Decision | Choice | Alternatives considered | Rationale |
|---|---|---|---|
| Port 8000 ownership | Trust only an explicit absolute `--app-dir <ROOT_DIR>` marker; keep venv path as diagnostic fallback only if needed, but management decisions must pass a single trust helper. | Continue scattered `_is_pid_trusted_backend()` calls. | The absolute marker is already injected by `_start_uvicorn()` and is boundary-safe; one helper prevents future bypasses. |
| Untrusted listener behavior | If port 8000 has an untrusted PID, log ERROR, skip restart/cooldown/recorder control, and wait for operator. Applies even when `/health/hot-path` returns `None`. | Kill unknown PID or start another backend. | Prevents collateral damage and avoids infinite restart/cooldown loops while making the zombie state visible. |
| Restart policy | Separate counters: backend no-response, degraded health, recorder status timeout, recorder `running=false`. `_wait_for_backend()` succeeds only on `healthy:true`. | One generic failure counter. | Each condition has different confidence: `healthy:false` is degraded, no response may be dead, recorder timeout may only be load. |
| Recorder control plane | Every status/start/stop/flush call must pass the port trust helper first. | Trust only top-level loop. | Defense-in-depth: CLI shutdown, periodic status, and restart paths cannot touch sibling backends. |
| UTC downloader | Add a UTC day-window helper using timezone-aware UTC min/max boundaries for klines and OI; do not mutate existing valid files automatically. | Re-download all historical files. | Fixes future downloads safely; existing data remediation remains an explicit operator action. |
| DepthHF single writer | Add a stdlib atomic writer marker (`os.open(..., O_CREAT|O_EXCL)`) in `depth_snapshots/`, with PID/root/start metadata. Recorder `start()` fails/409s if held; stale marker cleanup only when holder is dead. | New file-lock dependency or sidecar auto-merge. | Cross-platform enough for Windows, no new dependency, prevents concurrent daily Parquet writers. |
| Heartbeat policy | Create one shared constant, e.g. `backend_nautilus/heartbeat_contract.py::HEARTBEAT_STALE_S = 45.0`, imported by `live_routes.py` and `scripts/trading_supervisor.py`. | Keep 6s API / 45s supervisor split. | The same `heartbeat_ts` field must not produce contradictory operator state. 45s preserves current kill cadence; API no longer reports false offline during short stalls. |

## Data Flow

```text
Supervisor loop
  -> inspect port 8000 PID
  -> BackendTrust(status=free|trusted|untrusted, pid, reason)
  -> health/restart/recorder action only when free/trusted
  -> reason counter -> bounded action

DepthHF start -> acquire writer marker -> record/flush -> release marker
              -> corrupt primary -> recovery sidecar reported, not merged
```

## File Changes

| File | Action | Description |
|---|---|---|
| `scripts/supervisor.py` | Modify | Add trust helper, ERROR escalation, reason-specific debounce constants/counters, `healthy:true` startup check. |
| `backend/backtest/data_downloader.py` | Modify | Add UTC day-window helper and use it for kline/OI requests. |
| `backend/backtest/data_loader.py` | Modify | Use readable/non-empty Parquet checks for availability where needed. |
| `backend/recorder/depth_hf_recorder.py` | Modify | Add writer marker lifecycle and recovery sidecar status fields. |
| `backend_nautilus/heartbeat_contract.py` | Create | Shared heartbeat staleness constant, no Nautilus imports. |
| `backend_nautilus/api/live_routes.py` | Modify | Import shared heartbeat constant. |
| `scripts/trading_supervisor.py` | Modify | Import shared heartbeat constant; update docs/tests. |
| `backend/tests/test_supervisor_reliability.py` | Create | Scenario-level contract tests. |
| `docs/SUPERVISOR_DATA_SAFETY_CONTRACT.md` | Create | Source-of-truth invariants. |
| `docs/DEPTH_AND_SUPERVISOR.md`, `docs/PLAYWRIGHT_VISUAL_TESTING.md` | Modify | Trust gate, absolute `--app-dir`, sidecar/marker visibility. |

## Interfaces / Contracts

```python
@dataclass(frozen=True)
class BackendTrust:
    status: Literal["free", "trusted", "untrusted"]
    pid: int | None
    reason: str
```

Counters: `backend_no_response_count`, `hot_path_degraded_count`, `recorder_status_timeout_count`, `recorder_not_running_count`.

DepthHF status adds `writer_lock`, `recovery_sidecars_count`, and `recovery_sidecars`.

## Testing Strategy

| Layer | What to Test | Approach |
|---|---|---|
| Unit | UTC boundaries, `healthy:true`, heartbeat constant equality, marker acquire/release | Mock HTTP/time/processes; no real daemons. |
| Scenario | Trust escalation, no-response debounce, degraded restart, recorder timeout busy case, orphan sweep, sidecar visibility | `backend/tests/test_supervisor_reliability.py` with monkeypatching. |
| Regression | Existing downloader, recorder, trading supervisor | Run targeted tests plus `pytest backend/tests`. |

Targeted commands: `pytest backend/tests/test_data_downloader.py backend/tests/test_depth_hf_recorder.py backend/tests/test_supervisor_reliability.py` and `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_trading_supervisor.py`.

## Migration / Rollout

No automatic data migration. UTC fix applies to future downloads; operators may explicitly delete/re-download affected kline/OI days and rebuild caches. Recovery sidecars stay visible for manual audit only. Roll back by reverting each slice; no B5/real-money changes.

## Open Questions

- [ ] None blocking.
