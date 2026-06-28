# Tasks: Supervisor Data Safety Contract

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~580 (code ~226, tests ~250, docs ~105) |
| 400-line budget risk | High |
| Chained PRs recommended | Yes |
| Suggested split | PR 1 (trust + heartbeat) → PR 2 (escalation + recorder) → PR 3 (data pipeline + docs) |
| Delivery strategy | auto-chain |
| Chain strategy | stacked-to-main (chosen by user; overrides feature-branch-chain) |

> Note: corrective retries after review/verify exceeded the original forecast. Scope stayed narrow per retry, but cumulative diff is above the initial estimate.

Decision needed before apply: No
Chained PRs recommended: Yes
Chain strategy: feature-branch-chain
400-line budget risk: High

### Suggested Work Units (Stacked to Main)

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | Heartbeat contract + supervisor trust foundation | PR 1 → main | `BackendTrust`, `healthy:true` gate, shared `HEARTBEAT_STALE_S` constant |
| 2 | Supervisor escalation + debounce + DepthHF safety | PR 2 → main | Reason-specific debounce, trust escalation, writer marker, orphan sweep |
| 3 | Data pipeline + contract doc | PR 3 → main | UTC day-windows, parquet validity, sidecar visibility, invariants doc |

## Phase 1: Foundation — Trust Helpers + Heartbeat Contract

- [x] 1.1 Add `BackendTrust` frozen dataclass in `scripts/supervisor.py` with `status`, `pid`, `reason`
- [x] 1.2 Add `_get_backend_trust()` consolidated trust helper; gate all control-plane paths
- [x] 1.3 Require `healthy:true` in `_wait_for_backend()` — reject HTTP 200 without it
- [x] 1.4 Create `backend_nautilus/heartbeat_contract.py` with `HEARTBEAT_STALE_S = 45.0`
- [x] 1.5 Import shared constant in `live_routes.py` and `trading_supervisor.py`, replacing divergent 6s/45s values

## Phase 2: Supervisor Safety — Escalation + Debounce + Orphan Sweep

- [x] 2.1 Add reason-specific counters: `backend_no_response_count`, `hot_path_degraded_count`, `recorder_status_timeout_count`, `recorder_not_running_count`
- [x] 2.2 Implement trust escalation: ERROR log with occupant pid/command + wait on untrusted
- [x] 2.3 Implement no-response backoff up to 90s ceiling; do NOT restart within window
- [x] 2.4 Block all restart/stop/flush/health actions when trust status is `untrusted`
- [x] 2.5 Add flush-before-kill + `confirm_stop()` before DepthHF teardown
- [x] 2.6 Add orphan sweep: release stale DepthHF writer marker when holder PID is dead

## Phase 3: Data Pipeline — UTC Windows + Parquet Validation

- [x] 3.1 Add UTC day-window helper in `data_downloader.py` — timezone-aware UTC midnight for kline/OI
- [x] 3.2 Wire UTC helper into kline and OI day-boundary requests
- [x] 3.3 Add parquet structural validity check in `data_loader.py` (readable footer/schema)
- [x] 3.4 Wire validity check into skip-download: corrupt file triggers re-download

## Phase 4: DepthHF — Single-Writer + Sidecar Visibility

- [x] 4.1 Add writer marker via `os.open(O_CREAT|O_EXCL)` in `depth_snapshots/` with PID/root/start metadata
- [x] 4.2 Release writer marker on orderly `stop()`
- [x] 4.3 Expose `writer_lock`, `recovery_sidecars_count`, `recovery_sidecars` in DepthHF status
- [x] 4.4 Log sidecar path/size/rows on new session start; do NOT auto-merge

## Phase 5: Scenario Tests

- [x] 5.1 `test_healthy_true_gate` — mock `/health` returns `{healthy:false}` then `{healthy:true}`
- [x] 5.2 `test_trust_gate_escalation` — untrusted PID triggers ERROR log + wait (no silent no-op)
- [x] 5.3 `test_cooldown_persistence` — reason-specific counters survive backoff across cycles
- [x] 5.4 `test_utc_day_boundaries` — UTC midnight boundary regardless of host local TZ offset
- [x] 5.5 `test_orphan_sweep` — stale DepthHF marker cleaned when PID dead; no cleanup when alive
- [x] 5.6 `test_sidecar_recovery_visibility` — sidecar logged with path/size/rows; not auto-merged
- [x] 5.7 `test_heartbeat_consistency` — both consumers import identical `HEARTBEAT_STALE_S`

## Phase 6: Documentation

- [x] 6.1 Create `docs/SUPERVISOR_DATA_SAFETY_CONTRACT.md` — pinned invariant reference
- [x] 6.2 Update `docs/DEPTH_AND_SUPERVISOR.md` with trust gate + DepthHF marker/sidecar visibility
- [x] 6.3 Update `docs/PLAYWRIGHT_VISUAL_TESTING.md` with absolute `--app-dir` requirement

## Corrective Retries

- [x] CRR-28 Surface final DepthHF stop flush failure to API/supervisor, keep failed-stop state explicitly unsafe in recorder status, allow retry stop attempts while buffered snapshots remain dirty, and preserve the writer marker until a clean final flush succeeds
- [x] CRR-29 Reject stopped-but-unsafe DepthHF states during manual supervisor stop, and make the stop API surface non-`stop_failed` unsafe inactive states instead of collapsing them into safe 409 inactive
- [x] CRR-29 follow-up Reject unconfirmed manual DepthHF stop timeouts (`code == 0`) during `cmd_stop()` unless `_wait_for_recorder_stopped()` confirms a safe stopped state
- [x] CRR-30 Abort backend restart and graceful shutdown destructive kill paths when `confirm_stop()` cannot confirm a safe recorder stop state
- [x] CRR-31 Let free-port dead-backend recovery skip `confirm_stop()` when no project backend remains to stop, while still aborting restart when an existing trusted backend cannot confirm a safe recorder stop state
