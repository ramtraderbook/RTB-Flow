# Tasks: Nautilus Backtester UI — Advanced Controls

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | 300–460 (backend ~120, frontend ~160–200, tests ~80–140) |
| 400-line budget risk | Medium |
| Chained PRs recommended | No — single PR feasible, monitor during implementation |
| Suggested split | Single PR with 4 logical commits (backend → frontend → tests → cleanup) |
| Delivery strategy | ask-on-risk |
| Chain strategy | pending |

Decision needed before apply: No
Chained PRs recommended: No
Chain strategy: pending
400-line budget risk: Medium

---

## Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | Backend: RunBody extensions + cmd builder + result metadata | Single PR | Commits: backend model/validation, backend cmd + result passthrough |
| 2 | Frontend: Advanced section + banners + cache badge | Same PR | Commits: Advanced section, banners/badges |
| 3 | Tests: API validation + subprocess argv tests | Same PR | Commit: new test cases |
| 4 | Cleanup: docs/comments | Same PR | Commit: inline docs if needed |

---

## Phase 1: Backend — RunBody model + validation

- [x] 1.1 In `backend_nautilus/api/backtest_routes.py`, extend `RunBody` class with 5 new optional fields: `execution_mode: str = "compat_fixed_slippage"`, `planner_mode: str = "warn"`, `max_ticks: Optional[int] = None`, `use_indicator_cache: bool = False`, `allow_native_experimental: bool = False`
- [x] 1.2 Add validation in `run_backtest()`: if `execution_mode` in (`nautilus_trade_fill`, `nautilus_l2_fill`) and `allow_native_experimental` is `False`, raise HTTP 400 with message `"allow_native_experimental=true required for native execution modes"`
- [x] 1.3 Validate `execution_mode` enum: must be one of `compat_fixed_slippage`, `nautilus_trade_fill`, `nautilus_l2_fill`; validate `planner_mode` enum: must be one of `strict`, `warn`, `compat`; validate `max_ticks >= 1` if provided
- [x] 1.4 Update `_BacktestRun.__init__` to accept and store the 5 new fields as instance attributes (needed for cmd building)
- [x] 1.5 Append CLI flags to subprocess cmd in `run_backtest()`: always append `--execution-mode <execution_mode>` and `--planner-mode <planner_mode>`; append `--max-ticks <n>` only when `max_ticks` is not None; append `--use-indicator-cache` only when True; append `--allow-native-experimental` only when True

## Phase 2: Backend — result metadata passthrough

- [x] 2.1 In `get_run_result()`, extract `execution_mode`, `validation_status`, `actor_plan`, `cache_stats` from `metrics.json` (if present) and surface them as top-level convenience fields in the response dict alongside `trades`, `metrics`, `equity_curve`, `report_text`
- [x] 2.2 In `get_run_result()`, attach `execution_mode` (from `_BacktestRun` instance or metrics) to the result dict

## Phase 3: Frontend — Advanced section + warning banners

- [x] 3.1 In `NautilusPanel.jsx`, add local state for: `executionMode` (default `"compat_fixed_slippage"`), `plannerMode` (default `"warn"`), `maxTicks` (default `""`), `useIndicatorCache` (default `false`), `allowNativeExperimental` (default `false`)
- [x] 3.2 Add a collapsible `<details>` section labeled **ADVANCED** below the PARAMETERS section, containing: `<select>` for execution_mode (3 options: compat_fixed_slippage / nautilus_trade_fill / nautilus_l2_fill), `<select>` for planner_mode (strict / warn / compat), `<input type="number">` for max_ticks (placeholder empty, no limit), `<label><input type="checkbox">` for use_indicator_cache, `<label><input type="checkbox">` for allow_native_experimental (disabled unless execution_mode is native)
- [x] 3.3 Add red experimental banner above METRICS when result contains `execution_mode` !== `"compat_fixed_slippage"`: `"⚠ Experimental — native execution not parity-approved. Results may differ from backtesting."`
- [x] 3.4 Add yellow warning banner when result contains `actor_plan.warning`: display the warning text verbatim
- [x] 3.5 Add cache stats badge in results panel showing `"Cache: {days_cached}/{total} days"` or `"Cache: nautilus_native ({elapsed}s)"` from `cache_stats` fields if present
- [x] 3.6 Pass all 5 new fields in the POST body from `handleRun()` — map `executionMode` → `execution_mode`, `plannerMode` → `planner_mode`, `maxTicks` (parse to int or null) → `max_ticks`, `useIndicatorCache` → `use_indicator_cache`, `allowNativeExperimental` → `allow_native_experimental`
- [x] 3.7 Add a static warning below the Advanced section: `"⚠ 3-day parity gate is manual/CI. See docs/NAUTILUS_BACKTESTER_USAGE.md."` — not a button, not a link to a run, just static text

## Phase 4: Tests

- [x] 4.1 Add test `test_run_native_mode_without_allow_native_experimental_returns_400` in `backend_nautilus/tests/test_api_backtest.py`: POST with `execution_mode: "nautilus_trade_fill"` and no `allow_native_experimental` field → expect 400 with message containing `"allow_native_experimental"`
- [x] 4.2 Add test `test_run_invalid_execution_mode_returns_400`: POST with `execution_mode: "invalid_mode"` → expect 400
- [x] 4.3 Add test `test_run_invalid_planner_mode_returns_400`: POST with `planner_mode: "invalid_mode"` → expect 400
- [x] 4.4 Add test `test_run_max_ticks_zero_returns_400`: POST with `max_ticks: 0` → expect 400
- [x] 4.5 Add test `test_run_max_ticks_negative_returns_400`: POST with `max_ticks: -5` → expect 400
- [x] 4.6 Add test `test_run_allow_native_experimental_false_but_compat_mode_accepted` (sanity check): POST with `execution_mode: "compat_fixed_slippage"` and `allow_native_experimental: false` → expect 200 (compat mode doesn't need the flag)
- [x] 4.7 Add test `test_run_subprocess_cmd_includes_advanced_flags`: mock `subprocess.Popen`, POST with all 5 advanced fields set, assert argv list includes `--execution-mode`, `--planner-mode`, `--max-ticks`, `--use-indicator-cache`, `--allow-native-experimental`
- [x] 4.8 Add test `test_run_subprocess_cmd_max_ticks_not_appended_when_none`: mock `subprocess.Popen`, POST with `max_ticks` omitted, assert argv list does NOT contain `--max-ticks`
- [x] 4.9 Add test `test_run_result_includes_metadata_fields`: after a successful mocked run with done status, GET `/result` and verify top-level convenience fields `execution_mode`, `validation_status`, `actor_plan`, `cache_stats` are present in response (mock metrics.json with these fields)

## Phase 5: Cleanup (only if needed after implementation)

- [x] 5.1 Verify all existing tests still pass with `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_api_backtest.py -v`
- [ ] 5.2 Verify no regression in frontend: manual visual check that NautilusPanel renders without console errors

---

## Acceptance Criteria

| # | Criterion |
|---|-----------|
| AC1 | API accepts `execution_mode`, `planner_mode`, `max_ticks`, `use_indicator_cache`, `allow_native_experimental` in POST body |
| AC2 | POST with `execution_mode: "nautilus_trade_fill"` and `allow_native_experimental: false` → HTTP 400 |
| AC3 | POST with `execution_mode: "nautilus_trade_fill"` and `allow_native_experimental: true` → HTTP 200 |
| AC4 | Advanced section in NautilusPanel is collapsed by default (`<details>` closed) |
| AC5 | Red experimental banner renders when result `execution_mode` is native |
| AC6 | Yellow warning banner renders when result `actor_plan.warning` is present |
| AC7 | Cache stats badge shows in results panel from `cache_stats` |
| AC8 | All new tests pass (backend_nautilus venv pytest) |
| AC9 | No regression — existing tests still green |

---

## Verification Commands

```bash
# Backend tests (Nautilus venv)
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_api_backtest.py -v

# Manual frontend check (no new Vitest tests added by default for this slice)
# 1. cd frontend && npm run dev
# 2. Navigate to /nautilus
# 3. Verify Advanced section exists and is collapsed
# 4. Open Advanced, select "nautilus_trade_fill", verify red banner appears
# 5. Run a backtest, verify cache stats badge in results
```

---

## Notes

- **Exclude 3-day parity gate from UI workflow.** The warning in task 3.7 is static text only — no button, no CLI invocation. Users who need parity certification run `scripts/run_backtest_nautilus.py --check-parity` manually in CI or as a separate step.
- **No Zustand changes.** All UI state is local `useState` in `NautilusPanel.jsx` per existing convention.
- **No new files.** Changes are additive to existing files: `backtest_routes.py`, `NautilusPanel.jsx`, `test_api_backtest.py`.
- **Review budget guard:** If total changed lines exceed 400 at implementation time, move Phase 4 tests to a follow-up PR. Backend (Phase 1+2) and Frontend (Phase 3) are the hard dependency; tests are independent and can ship in a second commit without breaking anything.
