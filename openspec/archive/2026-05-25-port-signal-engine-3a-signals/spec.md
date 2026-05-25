# Spec — Fase 3a: Signal Parity (YAMLSignalStrategy)

## Purpose

Defines what MUST be true after Fase 3a is applied. Scope: RegistryBridge, async→sync
conversions of MarketModeClassifier and ContextEvaluator, adapted TriggerEvaluator, and
YAMLSignalStrategy producing signal-parity with the master SignalEngine on real-day aggTrade data.
No trade execution (deferred to 3b).

---

## Requirements

### Requirement: RegistryBridge — Two-Arg Get Translation (FR-RB-1)

`RegistryBridge.get(module, key)` MUST return `self._adapter.get(key)`, ignoring the module
argument. The module prefix is NOT stored in the flat RegistryAdapter namespace; the bridge MUST
discard it silently. The return value MUST be identical to what `RegistryAdapter.get(key)` returns.

#### Scenario: Indicator fetch ignores module prefix

- GIVEN a RegistryAdapter with key `"vwap_session_tap"` set to `True`
- WHEN `bridge.get("general", "vwap_session_tap")` is called
- THEN the bridge returns `True`
- AND `bridge.get("orderflow", "vwap_session_tap")` returns the same value

#### Scenario: Missing indicator returns None

- GIVEN a RegistryAdapter with no key `"nonexistent_key"`
- WHEN `bridge.get("general", "nonexistent_key")` is called
- THEN the bridge returns `None` without raising

---

### Requirement: RegistryBridge — Module Existence Gate (FR-RB-2)

`RegistryBridge.get_module(name)` MUST return a non-None stub when `name` is in `active_modules`,
and MUST return `None` when `name` is not in `active_modules`. The `active_modules` set MUST be
`{"general", "orderflow"}` for precise mode and `{"general", "orderflow", "depth"}` for full mode.
This replicates `IndicatorRegistry.get_module()` (master `base.py:192`).

#### Scenario: Depth module absent in precise mode

- GIVEN `RegistryBridge` constructed with mode `"precise"`
- WHEN `bridge.get_module("depth")` is called
- THEN the bridge returns `None`

#### Scenario: General and orderflow always present

- GIVEN `RegistryBridge` constructed with mode `"precise"`
- WHEN `bridge.get_module("general")` and `bridge.get_module("orderflow")` are called
- THEN both return non-None values

#### Scenario: Depth present in full mode

- GIVEN `RegistryBridge` constructed with mode `"full"`
- WHEN `bridge.get_module("depth")` is called
- THEN the bridge returns non-None

---

### Requirement: TriggerEvaluator — Module Gate Error Parity (FR-TE-1)

`TriggerEvaluator._evaluate_condition()` MUST raise `BacktestInvalidStrategyError` (verbatim
from master `trigger_evaluator.py:251-265`) when `bridge.get_module(condition.module)` returns
`None` in backtest mode. The error message MUST include the module name and mode label. Freshness
MUST be `None` (disabled); per-condition staleness check MUST be skipped entirely.

#### Scenario: Depth strategy aborts in precise mode

- GIVEN a strategy with at least one condition using `module: "depth"`
- AND `RegistryBridge` in precise mode (depth absent)
- WHEN `TriggerEvaluator.evaluate_strategy()` is called
- THEN `BacktestInvalidStrategyError` is raised
- AND the error is raised identically in both master SignalEngine and YAMLSignalStrategy

#### Scenario: General/orderflow conditions evaluate without error

- GIVEN a strategy whose conditions reference only `module: "general"` or `module: "orderflow"`
- AND `RegistryBridge` in precise mode
- WHEN `TriggerEvaluator.evaluate_strategy()` is called
- THEN no error is raised and evaluation proceeds to value comparison

#### Scenario: Freshness is always disabled

- GIVEN `TriggerEvaluator` constructed with `freshness=None`
- WHEN any condition is evaluated regardless of indicator source type
- THEN per-condition staleness check is NEVER executed

---

### Requirement: Sync Conversion — MarketModeClassifier and ContextEvaluator (FR-SC-1)

`MarketModeClassifier.classify()` and `ContextEvaluator.evaluate()` MUST be converted from
`async` coroutines to synchronous functions. The conversion MUST produce zero behavioral change:
same registry reads, same caching logic, same return values. No `asyncio.run()` or event-loop
bridging is permitted.

#### Scenario: Synchronous call from on_bar

- GIVEN `YAMLSignalStrategy.on_bar(bar)` receives a 4H bar event
- WHEN `context_evaluator.evaluate(now_ms)` is called synchronously inline
- THEN no `RuntimeError: no running event loop` is raised
- AND the returned `ContextState` is equivalent to what the async version would produce

---

### Requirement: YAMLSignalStrategy — Throttled On-Trade-Tick Evaluation (FR-SS-1)

`YAMLSignalStrategy.on_trade_tick()` MUST throttle evaluation to one call per 5-second sim-time
window. `now_ms` MUST be computed as `tick.ts_event // 1_000_000` on EVERY invocation. Using
`time.time()`, `time.monotonic()`, or any wall-clock source is absolutely prohibited.

#### Scenario: Throttle suppresses extra ticks within 5s

- GIVEN two consecutive trade ticks where `tick2.ts_event - tick1.ts_event < 5_000_000_000` (ns)
- WHEN both ticks are processed
- THEN `_evaluate()` is called only once (for tick1) and tick2 is suppressed

#### Scenario: Throttle fires at boundary

- GIVEN a trade tick at sim-time T and a prior evaluation at T-5000 ms
- WHEN the tick at T is processed
- THEN `_evaluate(now_ms=T)` is called

#### Scenario: Wall-clock not used

- GIVEN `time.time` is monkeypatched to raise `AssertionError`
- WHEN `on_trade_tick()` processes any tick
- THEN no `AssertionError` is raised and signals are produced normally

---

### Requirement: YAMLSignalStrategy — Context Refresh on 4H Bar (FR-SS-2)

`YAMLSignalStrategy.on_bar()` MUST refresh the ContextEvaluator whenever the bar's timeframe
is 4H. The refresh MUST occur BEFORE `_evaluate()` is called for that sim-time. If the current
`ContextState.is_valid()` returns False after refresh, `_evaluate()` MUST defensively recalculate
context (replicating `engine.py:365`).

#### Scenario: 4H bar triggers context refresh

- GIVEN `YAMLSignalStrategy` with a stale or expired `ContextState`
- WHEN `on_bar(bar_4h)` is received
- THEN `context_evaluator.evaluate(now_ms)` is called before any trigger evaluation

#### Scenario: Non-4H bar does not refresh context

- GIVEN `YAMLSignalStrategy` with a valid `ContextState`
- WHEN `on_bar(bar_5m)` is received
- THEN `context_evaluator.evaluate()` is NOT called
- AND prior `ContextState` is reused

#### Scenario: First tick before any 4H bar uses initial invalid context

- GIVEN no 4H bar has been received yet
- WHEN the first trade tick triggers `_evaluate()`
- THEN context is evaluated defensively (is_valid=False path) before trigger evaluation

---

### Requirement: YAMLSignalStrategy — Three-Layer Signal Production (FR-SS-3)

`YAMLSignalStrategy._evaluate()` MUST execute exactly the same three-layer sequence as
`SignalEngine.evaluate()`: Layer 1 (context validity + market mode), Layer Exit (skipped in 3a
— no position yet), Layer 2 (trigger evaluation per strategy). Each evaluation MUST append to
`self.signals[]` a `Signal` object with `(strategy_name, direction, timestamp_ms, price)`.
No order submission in 3a.

#### Scenario: LONG signal on vwap_session_tap=True

- GIVEN strategy `05152026_diagnostic_vwap_tap_fidelity` with `required_conditions[0]: vwap_session_tap == True`
- AND `RegistryAdapter` has `"vwap_session_tap" = True`
- AND cooldown not active, daily limit not reached, market mode in allowed set
- WHEN `_evaluate(now_ms)` is called
- THEN `Signal(type=LONG, strategy_name="05152026_diagnostic_vwap_tap_fidelity", timestamp_ms=now_ms)` is appended to `signals[]`

#### Scenario: HOLD when required condition is False

- GIVEN `"vwap_session_tap" = False` in registry
- WHEN `_evaluate(now_ms)` is called
- THEN no signal is appended to `signals[]`

#### Scenario: N-of-M optional conditions (vpoc_4h_breakout_long)

- GIVEN strategy `VPOC_4H_Breakout_Long` with `min_required: 1` on 2 optional conditions
- AND all required conditions pass
- AND exactly 1 optional condition passes
- WHEN `_evaluate(now_ms)` is called
- THEN a LONG signal is appended (N-of-M satisfied)

#### Scenario: HOLD when optional minimum not met

- GIVEN `VPOC_4H_Breakout_Long` with all required passing but 0 optional conditions passing
- WHEN `_evaluate(now_ms)` is called
- THEN no signal is appended

---

### Requirement: YAMLSignalStrategy — Daily Trade Count Reset (FR-SS-4)

`daily_trade_count` per strategy MUST reset to 0 on the first tick whose `now_ms` crosses UTC
midnight relative to the previous evaluation's date. The reset MUST use sim-time (now_ms), never
wall-clock.

#### Scenario: Reset at UTC midnight

- GIVEN last evaluation was at `2025-03-15 23:59:59 UTC` (now_ms=T_prev)
- WHEN a tick arrives at `2025-03-16 00:00:01 UTC` (now_ms=T_new)
- THEN `daily_trade_count` for all strategies is reset to 0 before trigger evaluation

#### Scenario: No reset mid-day

- GIVEN last evaluation at `2025-03-15 10:00:00 UTC` and new tick at `2025-03-15 18:00:00 UTC`
- WHEN `_evaluate()` runs
- THEN `daily_trade_count` is NOT reset

---

### Requirement: Signal Parity — Output Match with Master Engine (NFR-SP-1)

On a real-day aggTrade replay using strategy `05152026_diagnostic_vwap_tap_fidelity`, signals
produced by `YAMLSignalStrategy` MUST match signals produced by master `SignalEngine` by
`(strategy_name, direction, timestamp_ms)` with tolerance ±5000 ms (one evaluation cycle).
Unmatched signals MUST NOT exceed 1% of total signals produced by the master engine.

#### Scenario: Diagnostic VWAP tap parity on real-day replay

- GIVEN one day of real aggTrades replayed through both master BacktestReplay and a Nautilus
  backtest node using the same RegistryAdapter state
- WHEN both runs complete
- THEN for each signal in master output there exists a signal in YAMLSignalStrategy output
  within ±5000 ms with identical strategy_name and direction
- AND mismatch count / master_count <= 0.01

#### Scenario: vpoc_4h_breakout_long AND + N-of-M parity

- GIVEN `VPOC_4H_Breakout_Long` (enabled=true for test override) on same real-day replay
- WHEN both runs complete
- THEN same parity constraint holds (±5000 ms, <=1% mismatch)

---

### Requirement: No Trade Execution in 3a (FR-SS-5)

`YAMLSignalStrategy` MUST NOT submit any order, create any `OpenPosition`, or invoke any
exit logic in Fase 3a. `self.signals[]` is the only output.

#### Scenario: Signal appended but no order submitted

- GIVEN a LONG signal triggered
- WHEN `_evaluate()` runs
- THEN `signals[]` grows by one entry and no order submission method is called

---

### Requirement: No Master Modifications (NFR-NM-1)

The implementation MUST NOT modify any file under `backend/` in the master worktree
(`RTB-Flow-v1.0`). All new files MUST be created under `backend_nautilus/` in the
`RTB-Flow-nautilus` worktree. Running `git diff master -- backend/` on the master repo
MUST produce empty output.

#### Scenario: Git diff is clean

- GIVEN Fase 3a implementation complete
- WHEN `git diff master -- backend/` is executed on the master worktree
- THEN output is empty

---

## Edge Cases

| Case | Expected Behavior |
|---|---|
| Tick exactly at 5s boundary (now_ms - last_eval == 5000) | Evaluation MUST fire |
| 4H bar close and trade tick at same ts | on_bar fires first (context refreshed), then on_trade_tick evaluates with fresh context |
| Strategy condition references missing indicator key | `bridge.get(module, key)` returns `None`; condition evaluates to `False`; no crash |
| Dot-notation indicator (`oi_divergence.signal`) | TriggerEvaluator splits on `.` and extracts subfield; identical to master behavior |
| Strategy with cooldown active | Signal MUST be suppressed; no entry in `signals[]` |
| Strategy disabled (`enabled: false`) | Skipped entirely; never evaluated |
