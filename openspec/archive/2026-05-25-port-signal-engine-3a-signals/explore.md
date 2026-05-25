# Exploration: Fase 3 — Signal Engine as Nautilus Strategy

> Backfilled from Engram observation #1071 (`sdd/port-signal-engine-strategy/explore`).
> This is the full Fase 3 exploration. Sub-lote 3a scope is carved out in `proposal.md`.

## Total LOC by component (signals/ package)

- engine.py: 1020
- exit_manager.py: 739
- trigger_evaluator.py: 465
- strategy_validator.py: 676
- semantic_validator.py: 544
- strategy_loader.py: 245
- freshness.py: 349
- market_mode.py: 110
- context_evaluator.py: 140
- context_state.py: 48
- models.py: 190
- signal_logger.py: 119

TOTAL: ~4648 LOC

## Old Signal Engine Architecture — evaluate() flow

Three-layer evaluation called every 5s (precise/full mode) or per-5m-bar (fast mode):

**LAYER 0 — Freshness check (live only, skipped in backtest):**
- `FreshnessTracker.has_critical_stale(now_ms)` → HOLD if aggTrade/depth stale
- In backtest: `_freshness_tracker = None`, gate disabled

**LAYER 1 — Context (recalculated only on 4H bar boundary, cached otherwise):**
- `ContextEvaluator.evaluate(now_ms, next_4h_close_ms)`
- `MarketModeClassifier.classify(now_ms)` → reads 7 indicators from registry
  (bar_stats_4h_history, vwap_session, vah_4h, val_4h, ohlcv_4h_close, oi_squeeze_4h, cvd_divergence_4h)
- `ContextState`: evaluated_at, valid_until, market_mode, long_ok, short_ok
- Cache invalidates when crossing a 4H UTC boundary

**LAYER EXIT — if position open:**
`ExitManager.check_exit(position, price, context, now_ms)`:
1. SL fixed/trailing (priority max)
2. TP1 (partial close)
3. TP2 (remainder after TP1)
4. Trailing stop: structure (VPOC/VWAP from registry) | percentage | breakeven
5. Context invalidation (market mode flip)
6. Max hold seconds
7. Tape exhaustion (depth module)

If ExitManager returns None → fallback to YAML exit_conditions.

**LAYER 2 — Triggers (only if NO open position):**
For each enabled strategy:
- Cooldown check (`now_ms - last_signal >= cooldown_s * 1000`)
- Daily limit check
- `TriggerEvaluator.evaluate_strategy(strategy, context, now_ms)`:
  1. Context validity / staleness check
  2. allowed_market_modes filter + `context.allows_direction()`
  3. required_conditions (ALL must be True — AND logic)
  4. optional_conditions (N of M logic — optional_passed >= min_required)
  5. Signal = strategy.direction if all pass, else HOLD
  6. If signal != HOLD: calculate SL, TP1, TP2, position_size_pct, RR
- Risk manager check (`PositionManager.can_open_position`)
- `OpenPosition` created from Signal, stored as `_current_position`

**How it reads indicators:** `registry.get(module, indicator_name)` — two-arg interface.
- module = "general" | "orderflow" | "depth"
- indicator_name = base + optional "_{tf}" suffix

## Current Backtest Integration (BacktestReplay → engine)

`BacktestReplay._replay_precise()`:
For each aggTrade:
- `general_mod.process_trade(trade)` → updates IndicatorRegistry
- `orderflow_mod.process_trade_sync(trade)` → updates IndicatorRegistry
Every `indicator_update_interval` (5s sim-time):
- `signal_engine.evaluate(timestamp_ms=trade["timestamp"])`
- ExitManager check happens inside evaluate()
- If SL/TP → `_on_signal` callback → `TradeSimulator.on_signal()`

`TradeSimulator`: simplified fill model
- Slippage: fixed pct (config.slippage_pct, default ~0.01%)
- No order book crossing, no queue priority
- No partial fills, no spread simulation
- Entry at signal price ± slippage_pct
- Exit at SL/TP levels ± slippage_pct

## RegistryAdapter API Mismatch — CRITICAL

Old engine calls: `registry.get(module, indicator_name)` — TWO args + `get_module(name)`.
Current `RegistryAdapter`: `registry.get(key)` — ONE flat key (no module prefix).

Existing Actor convention: actors call `self._registry.set(key, value)` where key is
already the flat key (e.g. "cvd_4h", "delta_5m"). No module prefix in the store.

**REQUIRED ADAPTER EXTENSION (RegistryBridge):**
- Add `get(module, key)` method → internally does `self._adapter.get(key)` (module prefix ignored)
- Add `get_module(name)` → return a stub when module is active, `None` for depth in fast/precise

**Decision:** flat namespace (no module prefix). The module arg in `get()` is redundant in
Nautilus, but `get_module()` is REQUIRED because the engine uses it to gate strategies that
reference an inactive module (depth = None in precise mode → `BacktestInvalidStrategyError`).

## Component-by-Component: Copy Verbatim vs Rewrite

| Component             | Decision        | Rationale |
|-----------------------|-----------------|-----------|
| strategy_loader.py    | COPY verbatim   | Pure YAML parsing, no registry dependency |
| models.py             | COPY verbatim   | Pure dataclasses, zero external deps |
| context_state.py      | COPY verbatim   | Pure dataclass with methods |
| market_mode.py        | COPY + sync     | Reads 7 registry keys; classify async→sync; adapt to bridge |
| context_evaluator.py  | COPY + sync     | Thin wrapper over MarketModeClassifier; evaluate async→sync |
| trigger_evaluator.py  | COPY + adapt    | Adapt two-arg `registry.get()` + `get_module()` check |
| exit_manager.py       | COPY + adapt    | Same: registry.get() + freshness_tracker=None (Fase 3b) |
| engine.py             | REWRITE thin    | Replace async evaluate() with on_trade_tick/on_bar lifecycle |
| freshness.py          | SKIP (backtest) | FreshnessTracker not used in backtest; _freshness_tracker=None |
| signal_logger.py      | SKIP initially  | Optional for paridad test; can port later |
| strategy_validator.py | COPY verbatim   | Validates indicators exist, useful for diagnostics |

## Nautilus Strategy Design (sketch)

```python
class YAMLSignalStrategy(Strategy):
    def __init__(self, registry, strategies_dir, mode):
        self._registry_adapter = registry        # the flat RegistryAdapter
        bridge = RegistryBridge(registry, active_modules=...)
        self._context_evaluator = ContextEvaluator(bridge, MarketModeClassifier(bridge))
        self._trigger_evaluator = TriggerEvaluator(bridge, freshness=None)
        self._context = ContextState()
        self.strategies = load_strategies(strategies_dir)

    def on_bar(self, bar):   # 4H → invalidate context cache, then _evaluate
        ...
    def on_trade_tick(self, tick):  # throttle 5s sim-time → _evaluate
        ...
    def _evaluate(self, now_ms):  # same 3-layer logic; collect Signals (no submit_order in 3a)
        ...
```

`RegistryBridge`: thin wrapper over RegistryAdapter that speaks the two-arg API:
- `get(module, key)` → `self._adapter.get(key)`
- `get_module(name)` → `_ModuleStub()` if active else `None`

## Approach: Paridad First, Matching Engine Later

**Phase 3a — Signal Paridad:** YAMLSignalStrategy emits same LONG/SHORT/HOLD signals at
same timestamps as old engine. No orders. Signal list accumulated. Test: old BacktestReplay
vs Nautilus node → compare signal lists by (strategy, direction, timestamp ±5s). ~3-4 days,
~1600 LOC port + ~200 new.

**Phase 3b — Exit Paridad + Position Tracking:** opens positions, manages SL/TP/trailing,
emits CLOSE. exit_manager.py (bridge) + OpenPosition lifecycle. Test: compare trade list
(entry, exit, reason, pnl_pct). ~2-3 days, exit_manager ~740 copy+adapt.

**Phase 3c — Real Nautilus Matching Engine:** replace TradeSimulator with native matching
(submit_order / SL / TP). INTENTIONALLY breaks PnL paridad (better fills, real spread).
Benchmark divergence vs 3b — expected and acceptable. ~2 days.

RECOMMENDATION: 3a → 3b → 3c. Do NOT skip to 3c — matching engine differences mask
interpreter bugs.

## A/B Test Design

- **Level 1 (3a):** old signals[] vs Nautilus signals by (strategy, direction, timestamp_ms),
  tolerance ±1 eval cycle (5000ms).
- **Level 2 (3b):** trade list (entry, exit, reason, pnl_pct), same slippage model.
- **Level 3 (not paridad):** PnL diverges once 3c matching engine is on — documented, accepted.

## Fidelity Risks

1. **WALL-CLOCK LEAK (HIGH):** `engine.evaluate()` uses `time.time() * 1000` fallback when
   `timestamp_ms=None`. Nautilus Strategy must ALWAYS pass `tick.ts_event // 1_000_000`.
2. **MODE_SINCE WALL-CLOCK (LOW):** `MarketModeClassifier.mode_since` falls back to wall-clock
   if `now_ms=None`. Ensure classify() always receives sim-time.
3. **CONTEXT 4H BOUNDARY (MEDIUM):** ContextEvaluator uses UTC 4H boundaries. on_bar(4h) must
   trigger context refresh before next evaluate. Ordering between bar close and next tick.
4. **FRESHNESS IN BACKTEST:** FreshnessTracker MUST stay None / disabled. Copy discipline.
5. **ASYNC → SYNC:** `context_evaluator.evaluate()` + `market_mode.classify()` are async but
   pure CPU (zero I/O). Convert to sync (the async is vestigial).
6. **DAILY RESET:** `engine.reset_daily()` clears daily_trade_count at UTC midnight. Replicate
   in on_bar/on_trade_tick when crossing UTC midnight.

## Red Flags / Blockers

1. **ASYNC TO SYNC CONVERSION:** two methods async; Nautilus handlers sync. Refactor cleanly.
2. **REGISTRY BRIDGE two-arg API:** ~30 LOC; flat namespace + active-modules stub. Must be
   written FIRST.
3. **POSITION MANAGER:** lives in the Strategy itself for Nautilus — no external PM to port.
4. **SIGNAL CALLBACKS:** no callbacks needed — accumulate in a list (3a/3b) or submit_order (3c).
5. **CRASH RECOVERY DB:** `_persist_position()` / `restore_position_from_db()` live-only — skip.

## Sub-lote Summary

- **3a:** strategy_loader + models + context_state + market_mode(sync) + context_evaluator(sync)
  + trigger_evaluator(adapt) + RegistryBridge + YAMLSignalStrategy skeleton + signal paridad test.
  ~1600 LOC port + ~200 new. 3-4 days.
- **3b:** exit_manager(adapt) + OpenPosition lifecycle + trade paridad test. ~740 port + ~150 new. 2-3 days.
- **3c:** real Nautilus orders + benchmark vs 3b. ~300 new. 2 days.

Total Fase 3: ~7-9 days.

## Affected Files (worktree)

- NEW: backend_nautilus/signals/models.py (copy)
- NEW: backend_nautilus/signals/strategy_loader.py (copy)
- NEW: backend_nautilus/signals/context_state.py (copy)
- NEW: backend_nautilus/signals/market_mode.py (copy+sync)
- NEW: backend_nautilus/signals/context_evaluator.py (copy+sync)
- NEW: backend_nautilus/signals/trigger_evaluator.py (copy+adapt registry)
- NEW: backend_nautilus/signals/exit_manager.py (copy+adapt registry) — 3b
- NEW: backend_nautilus/registry/bridge.py (new ~30 LOC)
- NEW: backend_nautilus/strategies/yaml_signal_strategy.py (rewrite ~300 LOC)
- NEW: backend_nautilus/tests/test_signal_paridad.py (3a test)
- NEW: backend_nautilus/tests/test_trade_paridad.py (3b test)
