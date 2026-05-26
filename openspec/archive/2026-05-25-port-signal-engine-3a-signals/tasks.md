# Tasks: Fase 3a — Signal Parity (YAMLSignalStrategy)

Change: `port-signal-engine-3a-signals`
Worktree (write): `C:\Users\ramir\Desktop\RTB-Flow-nautilus`
Master (READ-ONLY): `C:\Users\ramir\Desktop\RTB-Flow-v1.0`

---

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~1 800 (bridge 35 + 7 copied/adapted files ~1 400 + strategy ~200 + 2 test files ~250) |
| 400-line budget risk | High |
| Chained PRs recommended | Yes |
| Suggested split | size:exception (single PR — all files are NEW under backend_nautilus/; no master diffs) |
| Delivery strategy | single-pr |
| Chain strategy | size-exception |

Decision needed before apply: No
Chained PRs recommended: No
Chain strategy: size-exception
400-line budget risk: High

Rationale: every file is a NEW addition under `backend_nautilus/` — git diff master -- backend/ stays empty (NFR-NM-1). The review budget is High by LOC count but the diff is entirely additive with no master-side risk. `size:exception` was pre-approved in the change setup.

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | Phase A+B: bridge + copied/adapted components | single-pr | Green before Phase C starts |
| 2 | Phase C+D: YAMLSignalStrategy + parity tests | single-pr | Depends on Unit 1 |

---

## Phase A — RegistryBridge (GATE — write first)

- [ ] A.1 Create `backend_nautilus/registry/bridge.py` (~35 LOC): `_ModuleStub` sentinel, `ACTIVE_MODULES` dict, `RegistryBridge.__init__(adapter, active_modules)`, `get(module, key) → adapter.get(key)`, `get_module(name) → _MODULE_STUB | None`. Spec: FR-RB-1, FR-RB-2.
- [ ] A.2 Create `backend_nautilus/tests/test_registry_bridge.py`: `test_get_ignores_module_prefix` (bridge returns adapter value regardless of module arg), `test_get_missing_returns_none` (no KeyError), `test_get_module_precise_depth_is_none` (FR-RB-2 negative), `test_get_module_general_orderflow_truthy` (FR-RB-2 positive), `test_get_module_full_depth_truthy`. All 5 must pass before Phase B.
- [ ] A.3 **Engram checkpoint**: `mem_save` title="sdd/port-signal-engine-3a-signals/apply-progress" — record Phase A done + test counts.

---

## Phase B — Copy Pure Components

- [ ] B.1 Create `backend_nautilus/signals/__init__.py` (empty).
- [ ] B.2 Copy `backend/signals/models.py` → `backend_nautilus/signals/models.py`; rewrite `from backend.signals.` → `from backend_nautilus.signals.` only. No logic changes. Spec: signal model reuse verbatim.
- [ ] B.3 Copy `backend/signals/context_state.py` → `backend_nautilus/signals/context_state.py`; same import-path rewrite only.
- [ ] B.4 Copy `backend/signals/strategy_loader.py` → `backend_nautilus/signals/strategy_loader.py`; same import-path rewrite only.
- [ ] B.5 Verify B.2–B.4 parse cleanly: `python -c "from backend_nautilus.signals.models import Signal, SignalType, BacktestInvalidStrategyError"` — no ImportError.
- [ ] B.6 Copy `backend/signals/market_mode.py` → `backend_nautilus/signals/market_mode.py`; import-path rewrite + drop `async` keyword from `classify` (line 28); verify zero `await` remains in file. Spec: FR-SC-1.
- [ ] B.7 Copy `backend/signals/context_evaluator.py` → `backend_nautilus/signals/context_evaluator.py`; import-path rewrite + drop `async` from `evaluate` (line 56), `_calculate_context` (line 104); drop two `await` at lines 77 and 116. Spec: FR-SC-1.
- [ ] B.8 Copy `backend/signals/trigger_evaluator.py` → `backend_nautilus/signals/trigger_evaluator.py`; import-path rewrite; drop `from backend.signals.freshness import ...` line; replace registry parameter type with `RegistryBridge`; hard-code `freshness_tracker=None` (no freshness checks). Spec: FR-TE-1.
- [ ] B.9 **Engram checkpoint**: merge into apply-progress — Phase B done, list files created and any import issues found.

---

## Phase C — YAMLSignalStrategy + Parity

- [ ] C.1 Implement `backend_nautilus/signals/yaml_signal_strategy.py` skeleton (~80 LOC): `YAMLSignalStrategyConfig` (dataclass — registry, strategies_dir, mode), `YAMLSignalStrategy(Strategy).__init__` (stores config fields, initialises `self.signals: list[Signal] = []`, `_last_eval_ts_s`, `_last_day`, `_daily_count`, `_last_signal_time`).
- [ ] C.2 Implement `on_start`: load strategies via `strategy_loader`, build `RegistryBridge(adapter, ACTIVE_MODULES[mode])`, instantiate `MarketModeClassifier(bridge)` + `ContextEvaluator(bridge, market_mode)` + `TriggerEvaluator(bridge, freshness_tracker=None)`; set `_backtest_mode=True` on all three; build `ContextState()`; subscribe to 4H bars. Spec: FR-SS-1.
- [ ] C.3 Implement `on_trade_tick`: derive `now_ms = tick.ts_event // 1_000_000`, call `_maybe_daily_reset(now_ms)`, apply 5 s throttle on `now_s = tick.ts_event / 1e9`, set `_last_eval_ts_s`, call `_evaluate(now_ms)`. Spec: FR-SS-1.
- [ ] C.4 Implement `on_bar`: filter 4H bar, derive `now_ms`, call `_update_context(now_ms)`. Spec: FR-SS-2.
- [ ] C.5 Implement `_maybe_daily_reset(now_ms)`: UTC day index, clear `_daily_count` on day change. Spec: FR-SS-4.
- [ ] C.6 Implement `_update_context(now_ms)`: call `context_evaluator.evaluate(now_ms, next_4h_close)` sync; store result in `self._context`. Spec: FR-SS-2.
- [ ] C.7 Implement `_evaluate(now_ms)`: read price via `adapter.get("ohlcv_close")` → fallback `ohlcv_4h_close`; early return if `<= 0`; ctx validity check + defensive `_update_context` if invalid; per-strategy enabled/cooldown/daily-limit gates; `trigger_evaluator.evaluate_strategy`; if not HOLD call `_create_signal` → append to `self.signals`; update `_last_signal_time` + `_daily_count`. Spec: FR-SS-3, FR-SS-5.
- [ ] C.8 Implement `_create_signal`: port master `engine.py:792–823` (no position manager, no signal_logger); return `Signal` object. Spec: FR-SS-3.
- [ ] C.9 **Engram checkpoint**: merge into apply-progress — Phase C done, LOC count, any design deviations.

---

## Phase D — Tests

- [ ] D.1 Create `backend_nautilus/tests/test_signal_parity.py`:
  - `test_wall_clock_not_used`: monkeypatch `time.time` to raise `AssertionError`; replay 100 ticks through `YAMLSignalStrategy`; assert no AssertionError raised. Spec: FR-SS-1 wall-clock scenario.
  - `test_throttle_suppresses_within_5s`: two ticks <5 s apart in sim-time; assert `_evaluate` called once. Spec: FR-SS-1 throttle scenario.
  - `test_throttle_fires_at_boundary`: tick exactly 5000 ms after last eval; assert `_evaluate` called. Spec: FR-SS-1 boundary.
  - `test_daily_reset_at_utc_midnight`: inject ticks straddling midnight; assert `_daily_count` cleared. Spec: FR-SS-4.
  - `test_depth_strategy_raises_in_precise`: load a strategy with `module: depth` condition; assert `BacktestInvalidStrategyError` raised in both master `TriggerEvaluator` and `YAMLSignalStrategy`. Spec: FR-TE-1 negative.
  - `test_4h_bar_triggers_context_refresh`: assert `_update_context` called on `on_bar` with 4H bar, not on 5m bar. Spec: FR-SS-2.
- [ ] D.2 Create `backend_nautilus/tests/test_parity_real_day.py` (integration — skipped in CI if data absent):
  - `test_diagnostic_vwap_tap_parity`: master `BacktestReplay` + signal callback → `old_signals`; Nautilus `BacktestEngine` (19 Actors + `YAMLSignalStrategy`) → `strategy.signals`; match by `(strategy_name, direction, |Δts| ≤ 5000 ms)`; assert `mismatch_count / len(old_signals) <= 0.01`. Spec: NFR-SP-1.
  - `test_no_master_diff`: assert `git diff master -- backend/` is empty. Spec: NFR-NM-1.
- [ ] D.3 Run full suite: `pytest backend_nautilus/tests/ -v`; all tests green.
- [ ] D.4 Verify `git diff master -- backend/` output is empty (NFR-NM-1).
- [ ] D.5 **Engram checkpoint**: merge into apply-progress — Phase D done, test summary (N passed / N skipped), parity mismatch ratio if data available.

---

## Apply Instructions for Sub-Agent

1. **Phase gate order is strict**: A must be green (5 tests pass) before B; B must parse cleanly before C; C implemented before D.
2. **now_ms source**: always `tick.ts_event // 1_000_000`. Never `time.time()` or `datetime.now()` in any decision path.
3. **Price source**: `adapter.get("ohlcv_close")` → fallback `adapter.get("ohlcv_4h_close")` in `_evaluate`. Never `tick.price` for signal evaluation.
4. **`_backtest_mode=True`**: set on `MarketModeClassifier`, `ContextEvaluator`, `TriggerEvaluator` in `on_start`.
5. **`get_module` gate**: `None` for inactive modules is non-negotiable. Test D.1 `test_depth_strategy_raises_in_precise` is a regression guard.
6. **Engram checkpoints A.3, B.9, C.9, D.5 are MANDATORY** — call `mem_save` with `topic_key="sdd/port-signal-engine-3a-signals/apply-progress"` and `project="rtb-flow-v1.0"` after each phase, merging with prior content (read → merge → write).
7. **No master edits**: zero changes to `C:\Users\ramir\Desktop\RTB-Flow-v1.0\backend\`.
