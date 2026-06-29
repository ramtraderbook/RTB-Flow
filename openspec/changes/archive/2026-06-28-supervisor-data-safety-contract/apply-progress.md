## Apply Progress — All Work Units (stacked-to-main)

**Date**: 2026-06-27
**Mode**: Strict TDD
**Scope**: Phase 1–6 complete + corrective retries through the pre-commit reliability free-port restart recovery closure

### Previously Completed — Work Unit 1 / PR 1 (Phase 1)

- [x] **1.1** Added `BackendTrust` frozen dataclass in `scripts/supervisor.py`.
- [x] **1.2** Added `_get_backend_trust()` consolidated trust helper and trust-gated control-plane paths.
- [x] **1.3** Updated `_wait_for_backend()` to require `healthy:true`.
- [x] **1.4** Created `backend_nautilus/heartbeat_contract.py` with shared `HEARTBEAT_STALE_S = 45.0`.
- [x] **1.5** Imported the shared heartbeat constant in `live_routes.py` and `trading_supervisor.py`.

### Previously Completed — Work Unit 2 / PR 2 (Phase 2 + Phase 4)

- [x] **2.1** Added reason-specific counters for backend and recorder failure modes.
- [x] **2.2** Implemented trust escalation with explicit `untrusted_occupant` ERROR logging.
- [x] **2.3** Added bounded no-response backoff up to the 90s ceiling.
- [x] **2.4** Blocked restart/stop/flush/health actions when trust is untrusted.
- [x] **2.5** Added flush-before-kill / `confirm_stop()` recorder teardown behavior.
- [x] **2.6** Added orphan sweep for stale DepthHF writer markers.
- [x] **4.1** Added atomic `.writer_lock` acquisition in `depth_snapshots/`.
- [x] **4.2** Released the writer marker on orderly stop.
- [x] **4.3** Exposed `writer_lock`, `recovery_sidecars_count`, and `recovery_sidecars` in recorder status.
- [x] **4.4** Logged recovery sidecars on session start without auto-merging.

### Previously Completed — Work Unit 3 / PR 3 (Phase 3 + Phase 5 + Phase 6)

- [x] **3.1** Added UTC day-boundary helper in `backend/backtest/data_downloader.py`.
- [x] **3.2** Wired the UTC helper into kline and OI downloads.
- [x] **3.3** Added parquet structural validation to the legacy data loader.
- [x] **3.4** Wired corrupt-file detection into skip-download availability checks.
- [x] **5.1–5.7** Added and passed the requested scenario-level supervisor/data-safety tests.
- [x] **6.1** Created `docs/SUPERVISOR_DATA_SAFETY_CONTRACT.md`.
- [x] **6.2** Updated `docs/DEPTH_AND_SUPERVISOR.md` for trust gate and DepthHF marker/sidecar behavior.
- [x] **6.3** Updated `docs/PLAYWRIGHT_VISUAL_TESTING.md` for the absolute `--app-dir` requirement.

### Corrective Retries Already Merged Before This Follow-up

- [x] Hardened untrusted no-response startup/main-loop behavior and persisted dead restart reasons.
- [x] Drained in-flight DepthHF flush tasks before final stop/shutdown flushes.
- [x] Restricted writer-marker release to the owning PID and normalized malformed marker metadata.
- [x] Passed `ROOT_DIR` to PowerShell via environment instead of interpolating command source.
- [x] Added legacy + Nautilus parquet metadata/schema availability validation parity.
- [x] Skipped free-port backend HTTP control-plane calls and preserved fresh partial/corrupt writer markers during grace windows.
- [x] Excluded recovery sidecars from canonical recorder/loader day enumeration while keeping sidecar visibility.
- [x] Required PID-matched trusted backend ownership before startup health probing.
- [x] Updated stale orphan-detection tests to patch `confirm_stop()` instead of the removed helper.
- [x] `cmd_stop()` no longer calls raw `_kill_port(5173)` and now kills a frontend only when the tracked PID can be revalidated as this repo's frontend process.
- [x] `_graceful_shutdown()` and `cmd_stop()` now revalidate tracked frontend PIDs before kill, and `cmd_stop()` revalidates `state["supervisor_pid"]` against this repo's supervisor script before kill.
- [x] `_process_command_mentions_path()` now enforces path boundaries so supervisor ownership checks reject sibling clone paths like `RTB-Flow-v1.0-clone` while still accepting the real repo path.
- [x] `_is_pid_trusted_frontend()` now accepts parent-based frontend trust only when the parent PID matches AND `_is_pid_trusted_supervisor()` validates that supervisor PID.
- [x] **CRR-23** Added `_trusted_get()` / `_trusted_post()` wrappers so every recorder/scheduler control-plane request revalidates the current port-8000 listener immediately before the HTTP call.
- [x] **CRR-24** Routed recorder/scheduler control-plane calls through per-request trust revalidation.
- [x] **CRR-25** Made DepthHF executor writes cancellation-safe by shielding/draining in-flight `run_in_executor()` futures.
- [x] **CRR-26** Changed supervisor free-port policy so a missing expected backend on port 8000 restarts immediately.
- [x] **CRR-27** Removed stale helper coverage in favor of `confirm_stop()` and accepted both snake_case/camelCase OI parquet schemas in the Nautilus loader.

### R3 Critical Corrective Retry

- [x] **CRR-28** Made final `DepthHFRecorder.stop()` flush failures visible to the API and supervisor, prevented clean `stopped` success on failed final persistence, and preserved `.writer_lock` ownership when buffered snapshots remain at risk.

### R3 Critical Corrective Retry — Follow-up Closure

- [x] **CRR-28 follow-up** `DepthHFRecorder.get_status()` now exposes explicit failed-stop safety state (`status`, `stop_failed`, `dirty_buffer`, `pending_buffer_count`) after a final flush failure.
- [x] **CRR-28 follow-up** `/recorder/depth-hf/stop` now allows retry attempts while the recorder remains in failed-stop recovery instead of collapsing to a safe-looking 409 inactive response.
- [x] **CRR-28 follow-up** `confirm_stop()` now rejects `running:false` as safe whenever failed-stop state, dirty pending buffer, or `.writer_lock` ownership still exists.

### R3 Critical Corrective Retry — Manual Stop Unsafe-State Closure

- [x] **CRR-29** `_wait_for_recorder_stopped()` now returns `False` for any stopped-but-unsafe DepthHF state instead of treating `running:false` alone as clean shutdown confirmation.
- [x] **CRR-29** `cmd_stop()` now aborts manual shutdown before frontend/backend/supervisor termination whenever the recorder final stop state remains unsafe.
- [x] **CRR-29** `/recorder/depth-hf/stop` now surfaces non-`stop_failed` stopped-but-unsafe states as explicit HTTP 500 unsafe failures instead of a misleading safe inactive 409.

### R3 Critical Corrective Retry — Manual Stop Unconfirmed Timeout Closure

- [x] **CRR-29 follow-up** `cmd_stop()` now treats `_trusted_post('/recorder/depth-hf/stop')` timeout/unconfirmed responses (`code == 0`) as unsafe until `_wait_for_recorder_stopped()` confirms a safe stopped status.
- [x] **CRR-29 follow-up** Manual shutdown now aborts before frontend/backend/supervisor termination when that confirmation cannot be obtained after an unconfirmed stop timeout.

### Pre-commit Reliability Critical — Unsafe `confirm_stop()` Abort Closure

- [x] **CRR-30** `_restart_backend()` now aborts and returns `False` before `_safe_kill_port_8000()`, tracked backend PID kills, orphan backend sweeps, or relaunch when `confirm_stop()` cannot confirm a safe recorder stop state.
- [x] **CRR-30** `_graceful_shutdown()` now logs an explicit destructive-teardown abort and skips frontend/backend kill paths when `confirm_stop()` cannot confirm a safe recorder stop state, protecting the dirty DepthHF buffer.
- [x] **CRR-30** Updated focused supervisor/orphan tests so destructive teardown coverage uses the current `confirm_stop()` contract instead of stale pre-helper assumptions.

### Pre-commit Reliability Critical — Free-Port Restart Recovery Closure

- [x] **CRR-31** `_restart_backend()` now skips `confirm_stop()` only when port 8000 is free and no trusted/tracked/orphan RTB backend remains to stop, allowing dead-backend recovery to reach `_start_uvicorn()`.
- [x] **CRR-31** `_restart_backend()` still requires `confirm_stop()` and aborts destructive restart when a trusted/tracked/orphan RTB backend may still own a dirty recorder state.
- [x] **CRR-31** Added a focused regression proving free-port dead-backend recovery starts uvicorn instead of aborting, while preserving the existing unsafe-confirm-stop abort coverage for active project backends.

### TDD Cycle Evidence — Pre-commit Reliability Free-Port Restart Recovery Closure

| Task | Test File | Layer | Safety Net | RED | GREEN | TRIANGULATE | REFACTOR |
|------|-----------|-------|------------|-----|-------|-------------|----------|
| CRR-31 | `backend/tests/test_supervisor_reliability.py` | Unit | ✅ `python -m pytest backend/tests/test_supervisor_reliability.py` → 86 passed | ✅ Added a failing regression first proving `_restart_backend()` still called `confirm_stop()` and aborted even when port 8000 was free and no backend remained to stop | ✅ `python -m pytest backend/tests/test_supervisor_reliability.py -k "restart_backend_skips_confirm_stop_when_port_is_free_and_no_backend_is_tracked or restart_backend_aborts_before_kills_when_confirm_stop_is_unsafe"` → 2 passed | ✅ Covered the opposite branch too: free-port/no-backend recovery now starts uvicorn, while existing trusted-backend unsafe-confirm-stop still aborts | ➖ None needed |

### Test Summary — Pre-commit Reliability Free-Port Restart Recovery Closure

- **Safety net**: `python -m pytest backend/tests/test_supervisor_reliability.py` → 86 passed
- **Representative RED run**: `python -m pytest backend/tests/test_supervisor_reliability.py -k "restart_backend_skips_confirm_stop_when_port_is_free_and_no_backend_is_tracked or restart_backend_aborts_before_kills_when_confirm_stop_is_unsafe"` → 1 failed, 1 passed
- **GREEN / targeted verification**: `python -m pytest backend/tests/test_supervisor_reliability.py` → 87 passed

### Files Changed — Pre-commit Reliability Free-Port Restart Recovery Closure

| File | Action | Description |
|------|--------|-------------|
| `scripts/supervisor.py` | Modified | Made `_restart_backend()` require `confirm_stop()` only when a trusted/tracked/orphan project backend still exists, preserving unsafe aborts while allowing free-port recovery to relaunch uvicorn. |
| `backend/tests/test_supervisor_reliability.py` | Modified | Added a focused regression for free-port dead-backend recovery and kept the unsafe existing-backend abort branch covered. |
| `openspec/changes/supervisor-data-safety-contract/tasks.md` | Modified | Recorded CRR-31 in the persisted tasks artifact. |

### TDD Cycle Evidence — Pre-commit Reliability Abort-on-Unsafe-Confirm-Stop Closure

| Task | Test File | Layer | Safety Net | RED | GREEN | TRIANGULATE | REFACTOR |
|------|-----------|-------|------------|-----|-------|-------------|----------|
| CRR-30 | `backend/tests/test_supervisor_reliability.py`, `scripts/test_supervisor_orphan_detection.py` | Unit | ✅ `python -m pytest backend/tests/test_supervisor_reliability.py scripts/test_supervisor_orphan_detection.py` → 137 passed | ✅ Added failing tests first proving `_restart_backend()` and `_graceful_shutdown()` still reached destructive kill paths after `confirm_stop()` returned `False` | ✅ Focused selector passed after both paths aborted before any backend/frontend/orphan kill calls when safe recorder stop confirmation was unavailable | ✅ Covered both destructive entry points plus the stale orphan test contract that now patches `confirm_stop()` directly | ✅ Kept the delta localized to two guard clauses, focused regressions, and artifact updates |

### Test Summary — Pre-commit Reliability Abort-on-Unsafe-Confirm-Stop Closure

- **Representative RED run**: `python -m pytest backend/tests/test_supervisor_reliability.py -k "graceful_shutdown_aborts_destructive_teardown_when_confirm_stop_is_unsafe or restart_backend_aborts_before_kills_when_confirm_stop_is_unsafe"` → 2 failed
- **GREEN / targeted verification**: `python -m pytest backend/tests/test_supervisor_reliability.py scripts/test_supervisor_orphan_detection.py` → 139 passed

### Files Changed — Pre-commit Reliability Abort-on-Unsafe-Confirm-Stop Closure

| File | Action | Description |
|------|--------|-------------|
| `scripts/supervisor.py` | Modified | Made `_restart_backend()` and `_graceful_shutdown()` abort destructive teardown immediately when `confirm_stop()` cannot prove the recorder is safely stopped. |
| `backend/tests/test_supervisor_reliability.py` | Modified | Added focused RED/GREEN regressions for restart and graceful-shutdown abort behavior on unsafe `confirm_stop()` results. |
| `scripts/test_supervisor_orphan_detection.py` | Modified | Updated out-of-default-collection shutdown trust tests to patch `confirm_stop()` consistently with the current supervisor contract. |
| `openspec/changes/supervisor-data-safety-contract/tasks.md` | Modified | Recorded CRR-30 in the persisted tasks artifact. |

### TDD Cycle Evidence — R3 Manual Stop Unconfirmed Timeout Closure

| Task | Test File | Layer | Safety Net | RED | GREEN | TRIANGULATE | REFACTOR |
|------|-----------|-------|------------|-----|-------|-------------|----------|
| CRR-29 follow-up | `backend/tests/test_supervisor_reliability.py` | Unit | ✅ `python -m pytest backend/tests/test_supervisor_reliability.py` → 84 passed | ✅ Added a failing test first for `cmd_stop()` when `/recorder/depth-hf/stop` returns `code == 0` and no safe stop confirmation exists | ✅ Focused selector passed after making `cmd_stop()` require `_wait_for_recorder_stopped()` even for timeout/unconfirmed stop responses | ✅ Reused the existing safe-stopped waiter contract instead of adding a new stop path | ✅ Kept the delta localized to `cmd_stop()`, one regression test, and persisted task/apply artifacts |

### Test Summary — R3 Manual Stop Unconfirmed Timeout Closure

- **Representative RED run**: `python -m pytest backend/tests/test_supervisor_reliability.py -k "cmd_stop_aborts_shutdown_when_recorder_stop_timeout_is_unconfirmed"` → 1 failed
- **GREEN / targeted verification**: `python -m pytest backend/tests/test_supervisor_reliability.py` → 84 passed

### TDD Cycle Evidence — R3 Manual Stop Unsafe-State Closure

| Task | Test File | Layer | Safety Net | RED | GREEN | TRIANGULATE | REFACTOR |
|------|-----------|-------|------------|-----|-------|-------------|----------|
| CRR-29 | `backend/tests/test_supervisor_reliability.py` | Unit | ✅ `python -m pytest backend/tests/test_depth_hf_recorder.py backend/tests/test_supervisor_reliability.py` → 98 passed | ✅ Added failing tests first for manual `cmd_stop()` abort on unsafe recorder stop, `_wait_for_recorder_stopped()` rejecting stopped-but-dirty status, and stop-route unsafe inactive status surfacing | ✅ Focused selectors passed after teaching the waiter to reject unsafe stopped status, aborting manual shutdown on that result, and surfacing non-`stop_failed` unsafe inactive API states as HTTP 500 | ✅ Covered supervisor CLI shutdown flow plus API unsafe-inactive visibility without broad recorder refactors | ✅ Kept the delta localized to `cmd_stop()`, `_wait_for_recorder_stopped()`, the stop route, and focused tests |

### Test Summary — R3 Manual Stop Unsafe-State Closure

- **Representative RED run**: `python -m pytest backend/tests/test_supervisor_reliability.py -k "cmd_stop_aborts_shutdown_when_recorder_stop_state_is_unsafe or wait_for_recorder_stopped_rejects_unsafe_stopped_status or depth_hf_stop_route_rejects_unsafe_inactive_status_without_stop_failed"` → 3 failed
- **GREEN / targeted verification**: `python -m pytest backend/tests/test_depth_hf_recorder.py backend/tests/test_supervisor_reliability.py` → 98 passed

### Files Changed — R3 Manual Stop Unsafe-State Closure

| File | Action | Description |
|------|--------|-------------|
| `scripts/supervisor.py` | Modified | Reused the unsafe stopped-state contract in `_wait_for_recorder_stopped()` and made `cmd_stop()` abort before teardown when the recorder stop state remains unsafe. |
| `backend/api/routes.py` | Modified | Surfaced stopped-but-unsafe inactive recorder states as explicit HTTP 500 unsafe stop failures instead of safe-looking 409 inactive responses. |
| `backend/tests/test_supervisor_reliability.py` | Modified | Added RED/GREEN coverage for manual stop abort, waiter unsafe-state rejection, and unsafe inactive stop-route behavior. |
| `openspec/changes/supervisor-data-safety-contract/tasks.md` | Modified | Recorded CRR-29 in the persisted tasks artifact. |

### Files Changed — R3 Manual Stop Unconfirmed Timeout Closure

| File | Action | Description |
|------|--------|-------------|
| `scripts/supervisor.py` | Modified | Required manual `cmd_stop()` to reuse `_wait_for_recorder_stopped()` after timeout/unconfirmed stop responses before any backend/frontend termination. |
| `backend/tests/test_supervisor_reliability.py` | Modified | Added focused regression coverage for timeout/unconfirmed stop responses aborting shutdown unless safe stop confirmation is obtained. |
| `openspec/changes/supervisor-data-safety-contract/tasks.md` | Modified | Recorded the CRR-29 timeout follow-up in the persisted tasks artifact. |

### TDD Cycle Evidence — R3 Failed-Stop Unsafe-State Follow-up

| Task | Test File | Layer | Safety Net | RED | GREEN | TRIANGULATE | REFACTOR |
|------|-----------|-------|------------|-----|-------|-------------|----------|
| CRR-28 follow-up | `backend/tests/test_depth_hf_recorder.py`, `backend/tests/test_supervisor_reliability.py` | Unit | ✅ `python -m pytest backend/tests/test_depth_hf_recorder.py backend/tests/test_supervisor_reliability.py scripts/test_supervisor_orphan_detection.py` → 148 passed | ✅ Added failing tests first for explicit failed-stop status fields, retryable stop after failed flush, unsafe `confirm_stop()` on stopped-but-dirty status, and retry stop route behavior | ✅ Focused selectors passed after persisting failed-stop state in `DepthHFRecorder`, letting the stop route retry when that unsafe state exists, and teaching `confirm_stop()` to reject stopped-but-dirty status | ✅ Covered recorder-local retry semantics plus API/supervisor control-plane visibility of the same unsafe state | ✅ Kept the delta localized to the recorder stop/status contract, the stop route precondition, and supervisor stop confirmation |

### Test Summary — R3 Failed-Stop Unsafe-State Follow-up

- **Representative RED run**: `python -m pytest backend/tests/test_depth_hf_recorder.py::test_stop_reports_final_flush_failure_and_keeps_writer_marker backend/tests/test_depth_hf_recorder.py::test_stop_retries_failed_final_flush_until_buffer_persists_cleanly backend/tests/test_supervisor_reliability.py::TestConfirmStop::test_confirm_stop_treats_stopped_but_dirty_status_as_unsafe backend/tests/test_supervisor_reliability.py::TestConfirmStop::test_depth_hf_stop_route_allows_retry_after_failed_stop_state` → 4 failed
- **GREEN / targeted verification**: `python -m pytest backend/tests/test_depth_hf_recorder.py backend/tests/test_supervisor_reliability.py scripts/test_supervisor_orphan_detection.py` → 148 passed

### TDD Cycle Evidence — R3 Critical Corrective Retry

| Task | Test File | Layer | Safety Net | RED | GREEN | TRIANGULATE | REFACTOR |
|------|-----------|-------|------------|-----|-------|-------------|----------|
| CRR-28 | `backend/tests/test_depth_hf_recorder.py`, `backend/tests/test_supervisor_reliability.py` | Unit | ✅ `python -m pytest backend/tests/test_depth_hf_recorder.py backend/tests/test_supervisor_reliability.py scripts/test_supervisor_orphan_detection.py` → 142 passed | ✅ Added failing tests first for stop failure contract, API 500 surfacing, and unsafe supervisor confirmation | ✅ Focused selector passed after surfacing final flush failure from `stop()`, converting API stop failure to HTTP 500, and short-circuiting `confirm_stop()` on failed stop responses | ✅ Covered direct recorder failure path plus API/supervisor visibility path | ✅ Kept the change localized to `DepthHFRecorder.stop()`, the stop route, and `confirm_stop()` |

### Test Summary — R3 Critical Corrective Retry

- **Safety net**: `python -m pytest backend/tests/test_depth_hf_recorder.py backend/tests/test_supervisor_reliability.py scripts/test_supervisor_orphan_detection.py` → 142 passed
- **Representative RED run**: `python -m pytest backend/tests/test_depth_hf_recorder.py::test_stop_reports_final_flush_failure_and_keeps_writer_marker backend/tests/test_supervisor_reliability.py::TestConfirmStop::test_confirm_stop_treats_failed_stop_response_as_unsafe backend/tests/test_supervisor_reliability.py::TestConfirmStop::test_depth_hf_stop_route_surfaces_failed_final_flush` → 3 failed
- **GREEN / targeted verification**: `python -m pytest backend/tests/test_depth_hf_recorder.py backend/tests/test_supervisor_reliability.py scripts/test_supervisor_orphan_detection.py` → 145 passed
- **Layers used**: Unit
- **Approval tests**: None — behavior intentionally tightened per review finding
- **Pure functions created**: 0

### Files Changed — R3 Critical Corrective Retry

| File | Action | Description |
|------|--------|-------------|
| `backend/recorder/depth_hf_recorder.py` | Modified | Final `stop()` flush now surfaces failures and preserves the writer marker/buffer when persistence fails. |
| `backend/api/routes.py` | Modified | `/recorder/depth-hf/stop` now returns HTTP 500 when the recorder reports an unsafe stop failure. |
| `scripts/supervisor.py` | Modified | `confirm_stop()` now treats failed stop responses as unsafe and stops before claiming confirmation. |
| `backend/tests/test_depth_hf_recorder.py` | Modified | Added regression coverage for failed final flush visibility and marker preservation. |
| `backend/tests/test_supervisor_reliability.py` | Modified | Added API/supervisor stop-failure visibility regressions and refreshed the successful stop mock contract. |
| `openspec/changes/supervisor-data-safety-contract/tasks.md` | Modified | Recorded CRR-28 in the persisted tasks artifact. |

### Files Changed — R3 Failed-Stop Unsafe-State Follow-up

| File | Action | Description |
|------|--------|-------------|
| `backend/recorder/depth_hf_recorder.py` | Modified | Persisted explicit failed-stop state in recorder status and made `stop()` retryable while dirty buffered snapshots remain. |
| `backend/api/routes.py` | Modified | Allowed `/recorder/depth-hf/stop` to retry/surface failed-stop state instead of returning a misleading inactive 409. |
| `scripts/supervisor.py` | Modified | `confirm_stop()` now rejects stopped-but-dirty recorder status when the writer marker or pending buffer still makes shutdown unsafe. |
| `backend/tests/test_depth_hf_recorder.py` | Modified | Added failed-stop status and retry regression coverage. |
| `backend/tests/test_supervisor_reliability.py` | Modified | Added unsafe stopped-status and retry-route regression coverage. |
| `openspec/changes/supervisor-data-safety-contract/tasks.md` | Modified | Expanded CRR-28 task wording to reflect explicit failed-stop state and retry behavior. |

### Deviations from Design

None — implementation stays within the existing recorder trust/stop contract and only closes the pre-commit destructive-teardown safety gap.

### Issues Found

`scripts/test_supervisor_orphan_detection.py` is still outside default `pytest` collection, so targeted verification must keep calling it explicitly.

### Remaining Tasks

- None.

### Workload / PR Boundary

- Mode: stacked PR slice
- Current work unit: CRR-31 pre-commit free-port restart recovery closure
- Boundary: `_restart_backend()` confirm-stop gating for free-port dead-backend recovery vs existing-backend unsafe abort protection
- Estimated review budget impact: tiny localized delta across one restart guard and one focused reliability regression

### Status

All 34 persisted tasks remain complete. The pre-commit free-port restart recovery closure is now applied and targeted supervisor reliability tests are green; ready for verify re-run.
