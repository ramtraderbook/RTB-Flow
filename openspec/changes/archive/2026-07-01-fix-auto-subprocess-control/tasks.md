# Tasks: Fix AUTO-run subprocess control-plane

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~300 (backend ~120, frontend ~40, tests ~150) |
| 400-line budget risk | Low |
| Chained PRs recommended | No |
| Suggested split | Single PR |
| Delivery strategy | ask-on-risk |
| Chain strategy | pending |

Decision needed before apply: No
Chained PRs recommended: No
Chain strategy: pending
400-line budget risk: Low

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | Single cohesive control-plane PR: all 6 fixes + tests | PR 1 | One root cause (#3 global leak) ties the fixes; under budget, no split needed |

## Phase 1: Stash Recovery + Foundation Fix

- [x] 1.1 On branch `fix-auto-subprocess-control`, run `git stash apply stash@{0}` and review each hunk individually against design.md sections FIX #3 and FIX #5 — do NOT blind-apply. Confirm the `2 files, 10/10` stash only touches `generator_routes.py` (FIX #3 `global` line) and `worker.py` (partial FIX #5 storage-build reorder).
- [x] 1.2 If stash unavailable, author FIX #3 by hand: `backend/api/generator_routes.py:582` — add `_current_process` to `global _current_run_id, _current_task` in `start_run`.
- [x] 1.3 Verify `_current_process = n_proc` (`generator_routes.py:684`) now assigns module scope, not a local shadow.

## Phase 2: Core Backend Fixes

- [x] 2.1 (FIX #4) In `start_run`, wrap `_launch_nautilus_worker(venv_python, run_id, db_path)` (`generator_routes.py:683-684`) in try/except: on exception, log, clear `_current_run_id = None` and `_current_process = None`, raise `HTTPException(500, ...)`. Preserve `_current_process = n_proc` only on success.
- [x] 2.2 (FIX #1) Rewrite `GET /status` (`generator_routes.py:1031`) to use the liveness triple: if `_current_run_id is None` return `idle`; else fetch `storage.get_run_detail(_current_run_id)`, check `_current_process is not None and _current_process.poll() is None`; if alive return `running` with DB progress; else if DB status in `("pending","in_progress","paused")` return `running`; else return `idle`. Remove the `engine._current_run` read.
- [x] 2.3 (FIX #2) Confirm no additional mechanism needed: the existing `_watch_auto_nautilus` final WS emit (`:698-711`) plus FIX #2.1's DB-backed `/status` already gives AUTO the same progress path as MANUAL. No code change beyond 2.2 — mark this task as a verification-only checkpoint referencing design.md section FIX #2.
- [x] 2.4 (FIX #5a) In `backend/generator/worker.py`, apply/confirm the stash's reorder: build `GeneratorStorage` before the `UPDATE ... status='in_progress'` at `:193-197`.
- [x] 2.5 (FIX #5b) Move the D5 legacy-engine guard block (`worker.py:208-223`) to run immediately after storage build and BEFORE the `in_progress` UPDATE, with an early `return` on reject.
- [x] 2.6 (FIX #5c) Change the guard's reject path to call `await _mark_run_failed(conn, run_id, LEGACY_ENGINE_RETIRED_MSG)` (`worker.py:120`, writes `status='error'`) instead of `storage.mark_run_failed` (which writes `'failed'` and is used by LLM paths — leave `storage.mark_run_failed` itself untouched).
- [x] 2.7 (FIX #6) Add module-level helper `_is_auto_run(run_id: str) -> bool` in `generator_routes.py`: `return run_id.startswith("gen_") and not run_id.startswith("gen_manual_")`. MUST-CARRY: the `not startswith("gen_manual_")` exclusion is required — `gen_manual_` starts with `gen_`, so a bare `startswith("gen_")` check would misclassify MANUAL runs as AUTO and wrongly 501-reject MANUAL pause/resume.
- [x] 2.8 (FIX #6) In `POST /pause` (`generator_routes.py:991`) and `POST /resume` (`:1011`), insert `if _is_auto_run(_current_run_id): raise HTTPException(501, "Pause/resume no soportado para runs AUTO (subprocess Nautilus). Usá /stop.")` AFTER the existing `_current_run_id` None/mismatch guards and BEFORE `engine.request_pause()`/`engine.request_resume()`. Leave the MANUAL fallthrough call byte-for-byte unchanged.

## Phase 3: Frontend Wiring

- [x] 3.1 In `frontend/src/components/generator/ConfigPanel.jsx`, remove the `runType === 'auto'` pause/resume button block (`:2174-2201`) so AUTO renders only the STOP button (`:2232`). Leave the LLM block (`:2202-2231`) and STOP button byte-for-byte.
- [x] 3.2 Confirm `useGenerator.js` `pauseRun`/`resumeRun` non-LLM branches (`:380-389`, `:406-415`) surface the backend 501 as a non-crashing UI message (no unhandled rejection) if invoked directly; add a `.catch`/error-branch message if none exists today.

## Phase 4: Testing

- [x] 4.1 Create `backend/tests/test_generator_run_control.py` (import `backend.api.generator_routes as _gr`, pattern from `test_generator_nautilus_preflight.py:33`).
- [x] 4.2 Test `test_status_running_when_auto_subprocess_alive` — set `_current_run_id`, fake `_current_process.poll() → None`, stub `get_run_detail`; assert `/status` returns `running` with `progress.run_id`.
- [x] 4.3 Test `test_status_idle_when_process_dead_and_db_terminal` — fake dead process + terminal DB status; assert `/status` returns `idle`.
- [x] 4.4 Test `test_stop_terminates_auto_subprocess` — fake Popen assigned via `start_run`'s global path; call `/stop`; assert `terminate()` invoked (guards FIX #3 leak regression).
- [x] 4.5 Test `test_phantom_run_cleared_on_launch_failure` — monkeypatch `_launch_nautilus_worker` to raise; call `/run`; assert HTTP 500 AND `_current_run_id is None` and `_current_process is None` afterward.
- [x] 4.6 Test `test_pause_auto_returns_501` and `test_resume_auto_returns_501` — `_current_run_id = 'gen_1'`; assert 501 and `engine.request_pause`/`request_resume` NOT called.
- [x] 4.7 MUST-CARRY test `test_pause_manual_still_calls_engine` — `_current_run_id = 'gen_manual_1'`; assert `engine.request_pause` IS invoked and no 501 is raised (locks the `gen_manual_` exclusion in `_is_auto_run`).
- [x] 4.8 Create `backend/tests/test_worker_guard_order.py`, test `test_legacy_reject_before_in_progress` — persist a run row with `use_nautilus=false`; run `_run`; assert final DB status is `'error'` (not `'failed'`) AND the status transition sequence never passed through `'in_progress'` (spy/assert UPDATE call order).
- [x] 4.9 MUST-CARRY test `test_error_status_recognized_as_terminal` — assert a run with DB status `'error'` is treated as terminal by `stop_run`'s check (`("completed","stopped","error")`, `generator_routes.py:959`) — locks the `'failed'`→`'error'` terminal-recognition fix.
- [x] 4.10 Create `frontend/src/components/generator/ConfigPanel.pauseHidden.test.jsx` (pattern from `NautilusScreening.test.jsx`): render with `runType:'auto', status:'generating'`, assert no PAUSAR/REANUDAR button and DETENER present; second case `runType:'llm'` asserts pause/resume still render.

## Phase 5: Verification

- [x] 5.1 Run `pytest backend/tests/test_generator_run_control.py backend/tests/test_worker_guard_order.py -v` and confirm all pass.
- [x] 5.2 Run full `pytest` (default `backend/tests` scope) and confirm no regressions, with special attention to `backend/tests/test_backtest_determinism.py` staying green (control-plane edits touch no indicator/replay/fill path).
- [x] 5.3 Run `cd frontend && npm test` and confirm `ConfigPanel.pauseHidden.test.jsx` and existing MANUAL/LLM control tests pass.
- [x] 5.4 Manual sanity check: confirm no edits touched Nautilus dispatch/fill/execution paths or SCREENING→VALIDATED promotion gates (out of scope, per design.md and spec).
