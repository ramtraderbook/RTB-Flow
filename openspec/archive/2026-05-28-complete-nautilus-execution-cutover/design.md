# Design: Complete Nautilus Execution Cutover

## Architecture target

```text
Historical/live data
  -> Nautilus BacktestEngine / TradingNode
  -> RTB indicator actors (3.0, 3.1) + TechnicalIndicatorsActor (3.3)
  -> RegistryAdapter / future custom data bridge
  -> YAMLSignalStrategy
  -> Nautilus orders
  -> SimulatedExchange / LiveExecutionClient
  -> order/fill/position events
  -> metrics, reports, paper/live state
```

The Strategy must stop being a private trade simulator. It should become the same decision layer in backtest and paper/live: read indicators, decide, submit orders, react to Nautilus events.

## Canonical vs experimental paths

| Path | Status | Rule |
|---|---|---|
| Full actor plan | Canonical default | Runs all required 3.0/3.1/3.3 actors and context dependencies. |
| Dependency actor plan | Allowed after parity | Generic planner; can become default after full-plan parity across multiple YAMLs. |
| Strategy-specific minimal actors | Experimental only | Must require explicit flag and cannot be used for trust/edge claims. |
| RTB `TradeSimulator` | Compatibility bridge | Useful for A/B with legacy economics, not the final execution engine. |
| Nautilus orders/fills | Target | Required before declaring migration complete. |

## Phase 1 — Safety + audit

1. Preserve current uncommitted work; do not overwrite other-agent changes.
2. Audit active processes before tests that hit API/frontend.
3. Fix operational regressions with small tests first:
   - `run_backtest_nautilus.py --info` must work without strategy/date args.
   - progress final trade count must include `engine.end()` forced exits or clearly label pre-final counts.
4. Add a guard around VAH minimal plan:
   - default OFF;
   - explicit flag/env only;
   - warning in logs/results if used.

## Phase 2 — Dependency-aware actor planner

Create `backend_nautilus/backtest/actor_planner.py`.

Inputs:
- selected YAML strategy name;
- required, optional, exit conditions;
- sizing config;
- allowed market modes/context dependencies;
- selected execution mode.

Outputs:
- actor classes/configs to instantiate;
- dependency manifest written into result metadata;
- missing/unsupported indicator errors before replay.

Minimum dependency groups:

| Dependency | Actors |
|---|---|
| Price/exits | `OHLCVActor` always when exits are enabled. |
| Market mode | `OHLCVActor`, `BarStatsActor`, `VWAPActor`, `CVDActor`, `OISignalsActor` as required by classifier. |
| Volume profile keys | `VolumeProfileActor`. |
| VWAP keys | `VWAPActor`, `VwapMultiperiodActor` depending key. |
| General volume/trade activity | `GeneralAccumulatorsActor`. |
| OI keys | `OITrackerActor`, `OISignalsActor`. |
| Orderflow CVD/delta/aggressive/etc. | Corresponding 3.1 actors. |
| Technical 3.3 keys | `TechnicalIndicatorsActor`. |
| Footprint keys | `FootprintActor`. |

Planner test gate:
- For N representative YAMLs, planner plan output must include all actors whose keys are read at runtime.
- Full plan vs dependency plan must produce identical signals/trades in compatibility mode.

## Phase 3 — Nautilus-native execution adapter

Add execution mode to config, e.g.:

```python
execution_mode: Literal[
    "compat_fixed_slippage",
    "nautilus_trade_fill",
    "nautilus_l2_fill",
]
```

### Compatibility mode

Purpose: preserve current results while refactoring.

- Existing `TradeSimulator` remains available.
- All current parity tests continue to pass.
- This mode is explicitly labeled as compatibility, not final fidelity.

### Nautilus trade-fill mode

Purpose: first real Nautilus execution path using trade ticks.

`YAMLSignalStrategy` changes:
- On signal: calculate quantity from sizing/capital/leverage and submit Nautilus market or bracket-equivalent orders.
- Store mapping from strategy signal to order/client IDs.
- Use `on_order_filled`, `on_position_opened`, `on_position_changed`, `on_position_closed` for lifecycle.
- ExitManager requests exits by submitting closing/reduce-only orders or cancel/replace where appropriate.
- Metrics are built from Nautilus events, not from `TradeSimulator`.

Backtest engine changes:
- Configure venue with deterministic `FillModel` and optional `LatencyModel`.
- Keep `trade_execution=True` for trade-tick matching.
- Add fee model explicitly matching Binance futures settings.

### Nautilus L2-fill mode

Purpose: realistic scalping validation once depth history is available.

- Feed order book deltas/depth snapshots.
- Use `BookType.L2_MBP` and liquidity consumption/queue settings.
- Run only where depth coverage is audited.

## Phase 4 — Performance path after correctness

Performance is improved only after Phase 2/3 gates are green.

Order:
1. Pre-convert aggTrades to Nautilus catalog once.
2. Avoid pandas->object conversion per run when catalog exists.
3. Add Nautilus indicator stream cache:
   - key = date + symbol + code hash + actor plan hash + execution mode;
   - stores registry snapshots and bar segment data;
   - invalidates on actor code changes.
4. Batch-evaluate YAMLs against cached snapshots only for signal hunting; final candidates still run through full Nautilus order/fill backtest.

## Phase 5 — Verification matrix

| Gate | Required evidence |
|---|---|
| Unit | Planner, sizing, order creation, exit event handling. |
| Indicator parity | Existing actor parity tests stay green. |
| Full-plan determinism | same config/data ×3 = identical metrics/trades. |
| Dependency-plan parity | dependency plan equals full plan for representative YAMLs. |
| Compatibility trade parity | old `TradeSimulator` path equals compat mode. |
| Nautilus event sanity | orders/fills/positions are internally consistent; no overlapping position unless strategy allows. |
| Performance | benchmark report for 1d/4d/30d and projection to 100d. |
| Live/paper | same Strategy path; freshness and OI polling active. |

## Documentation updates

- `docs/NAUTILUS_COMPLETION_PLAN.md`: human-facing roadmap and trust gates.
- `docs/MIGRACION_NAUTILUS.md`: update current status after implementation.
- `docs/NAUTILUS_BACKTESTER_USAGE.md`: clarify execution modes and catalog/cache workflow.
- `CLAUDE.md`: add a critical note that Nautilus is canonical but execution cutover is not complete until orders/fills are Nautilus-native.
