# Design: Nautilus-Native Execution Cutover

## Technical Approach

Keep `compat_fixed_slippage` as the regression bridge and make `nautilus_trade_fill` the event-ledger validation path once gates pass. The change stays in `backend_nautilus/`: `YAMLSignalStrategy` submits/ closes Nautilus market orders, Nautilus events become the native source of truth, and CLI/API outputs preserve the compat report shape while labeling native-only fields.

## Architecture Decisions

| Area | Decision | Rationale |
|---|---|---|
| Execution modes | `BacktestConfig.execution_mode` keeps three values; default remains `compat_fixed_slippage`; `nautilus_l2_fill` hard-fails; `nautilus_trade_fill` is gated until parity green. | Avoids silent fidelity changes while allowing native validation. |
| Gate removal | Replace `--allow-native-experimental` with a small gate check/report helper; remove the flag only after determinism, parity, event sanity, and fee gates pass. | Gate removal must be a reversible CLI/API surface change, not mixed with economics. |
| Lifecycle | Entry uses `order_factory.market()` + `submit_order`; exits use reduce-only partial market orders or `close_all_positions`; no new entry while `_current_position` is open. | Matches existing signal cadence and position guard while moving fills to Nautilus. |
| Partial fills | Capture every `OrderFilled`; aggregate by `position_id`/client order into one trade row. `PositionChanged` updates remaining quantity; `PositionClosed` finalizes PnL. | Nautilus may emit multiple fills; metrics cannot assume one fill per order. |
| Ledger | Introduce a native event ledger adapter owned by the strategy or backtest result layer, exporting `native_trade_history`, `commission_events`, `all_equity`, and sanity counters. | Separates event sourcing from metric formulas and prevents TradeSimulator fallback. |
| Metrics | `BacktestMetrics` gets a native input path/proxy from ledger rows; compat path stays byte-stable. | Shared report shape, different source of truth. |
| Reconciliation | Add native-vs-compat comparator with explicit tolerances: trade count exact, entry/exit ±1 bar, PnL ±1%, win-rate ±0.5pp, fees ±0.01 USDT per trade. | Expected fill-model divergence is visible, not hidden. |
| Scope | No L2/queue modeling, cache consolidation, multi-strategy, paper/live real-money cutover, or legacy `backend/` changes. | Keeps Phase 1/2 focused on correctness before speed/live. |

## Data Flow

```text
5m bar close -> YAMLSignalStrategy._evaluate(now_ms)
  -> signal LONG/SHORT -> submit_order(MarketOrder)
  -> SimulatedExchange -> OrderFilled events
  -> PositionOpened/Changed/Closed events
  -> NativeEventLedger -> trade_history + fees + equity
  -> BacktestMetrics/report/json

ExitManager -> ExitSignal -> reduce-only order or close_all_positions
```

Event ordering assumption: strategy sees actor-updated registry before evaluation; native ledger sorts by `(ts_event, event_sequence)` before deriving trades/equity. All timestamps are Nautilus sim-time (`ts_event`); wall-clock is allowed only for output directory/run IDs, never decisions or metrics.

## File Changes

| File | Action | Description |
|---|---|---|
| `backend_nautilus/signals/yaml_signal_strategy.py` | Modify | Complete native lifecycle handlers, partial-fill aggregation, no TradeSimulator in native mode. |
| `backend_nautilus/backtest/metrics.py` | Modify | Add event-ledger/native metrics path while preserving compat output. |
| `backend_nautilus/backtest/engine_runner.py` | Modify | Return native trades/equity safely when `_sim is None`; fix verbose assumptions. |
| `scripts/run_backtest_nautilus.py` | Modify | Gate check/removal, parity report option/helper, native equity output, consistent summary. |
| `backend_nautilus/api/backtest_routes.py` | Modify | Mirror CLI execution-mode/gate semantics and remove experimental requirement after gates pass. |
| `backend_nautilus/tests/test_native_parity.py` | Create | Compat vs native reconciliation tests. |
| `backend_nautilus/tests/test_determinism_native.py` | Create/extend | Triple-run native metrics, trades, equity, fees. |

## Interfaces / Contracts

Native metrics output MUST keep `total_trades`, `win_rate`, `total_pnl`, `max_drawdown`, `sharpe_ratio`, `all_equity`, and `trade_history` types aligned with compat. Native-only metadata uses `_source: "event_ledger"` and includes `native_fills_count`, `commission_events_total`, `parity_warnings`, and `execution_mode`.

## Testing Strategy

| Layer | What to Test | Approach |
|---|---|---|
| Unit | Event dict parsing, partial-fill aggregation, fee attribution, equity curve. | Deterministic synthetic event tests. |
| Integration | Entry/exit lifecycle through Nautilus engine. | Existing native order/fill tests plus close/partial scenarios. |
| Fidelity | x3 replay, no wall-clock leaks, parity comparator, fee tolerance. | `backend_nautilus/tests/test_*native*`, `test_no_wall_clock_backtest_paths.py`. |
| API/CLI | Flags/fields and gate errors. | Existing API/CLI tests updated after gate removal. |

## Migration / Rollout

1. Build ledger + metrics behind gated `nautilus_trade_fill`.
2. Run gates and publish parity report with any expected divergence.
3. Remove experimental opt-in; compat remains default.
4. After repeated green gates, make native mode the validation target while keeping compat for rollback.

Rollback: run without `--execution-mode nautilus_trade_fill`; revert the gate-removal/API slice only if native selection regresses.

## Review Slicing

PR 1: ledger data model + unit tests. PR 2: strategy lifecycle/partial fills. PR 3: metrics/equity/report consistency. PR 4: parity/determinism gates. PR 5: CLI/API gate removal. Auto-chain any slice forecast above 400 changed lines.

## Open Questions

- None blocking.
