# Execution Specification

## Purpose

Nautilus-native order path for `YAMLSignalStrategy`: signals produce Nautilus orders, fills/PnL/trades come from Nautilus events, not `TradeSimulator`. Compatibility mode preserved as regression bridge.

## Requirements

### Requirement: Execution Mode Configuration

The system SHALL expose an `execution_mode` config with three values: `compat_fixed_slippage`, `nautilus_trade_fill`, `nautilus_l2_fill`. Default MUST be `compat_fixed_slippage`. After fidelity gates pass, `nautilus_trade_fill` MUST be selectable without an experimental opt-in flag.

#### Scenario: Default mode is compatibility

- GIVEN a backtest config with no explicit execution_mode
- WHEN the engine initializes
- THEN execution_mode defaults to `compat_fixed_slippage` and behavior matches current `TradeSimulator`

#### Scenario: Native mode selectable without experimental flag after gates pass

- GIVEN all fidelity gates for `nautilus_trade_fill` pass (determinism x3, trade parity, event sanity)
- WHEN `--execution-mode nautilus_trade_fill` is used without `--allow-native-experimental`
- THEN the backtest runs in `nautilus_trade_fill` mode without error or warning about experimental status

#### Scenario: Native mode still gated before parity green

- GIVEN fidelity gates for `nautilus_trade_fill` have NOT passed
- WHEN `--execution-mode nautilus_trade_fill` is used without `--allow-native-experimental`
- THEN the system MUST reject with a clear error message listing which gates failed

### Requirement: Nautilus Order Submission

In `nautilus_trade_fill` mode, `YAMLSignalStrategy` MUST convert each signal into a Nautilus market order with deterministic quantity derived from sizing config (capital, leverage, convergence score). No `TradeSimulator` bookkeeping.

#### Scenario: Long signal produces market order

- GIVEN strategy evaluates a LONG signal with sizing 0.01 BTC
- WHEN signal is dispatched in `nautilus_trade_fill` mode
- THEN a Nautilus `MarketOrder` with quantity=0.01 and side=BUY is submitted; strategy tracks correlation via client_order_id

#### Scenario: Short signal produces market order

- GIVEN strategy evaluates a SHORT signal with sizing 0.01 BTC
- WHEN signal is dispatched in `nautilus_trade_fill` mode
- THEN a Nautilus `MarketOrder` with quantity=0.01 and side=SELL is submitted

### Requirement: Fill and Position Lifecycle

`YAMLSignalStrategy` MUST handle Nautilus events — `on_order_filled`, `on_position_opened`, `on_position_changed`, `on_position_closed` — as the sole source of trade/PnL truth in `nautilus_trade_fill` mode. Equity curve MUST be built from cumulative fill events, not from a single-endpoint snapshot.

#### Scenario: Order fills produce position lifecycle events

- GIVEN a market order submitted by the strategy
- WHEN Nautilus `SimulatedExchange` fills the order
- THEN the strategy receives `on_order_filled` and `on_position_opened`; trade/PnL data is built from these events, not from `TradeSimulator`

#### Scenario: Position closes on exit signal

- GIVEN an open position and ExitManager produces an exit
- WHEN strategy handles exit in `nautilus_trade_fill` mode
- THEN a closing/reduce-only order is submitted; `on_position_closed` event provides final PnL

#### Scenario: Equity curve derived from fill events

- GIVEN a `nautilus_trade_fill` backtest with multiple trades
- WHEN the backtest completes
- THEN `all_equity` contains an entry for every fill event timestamp, with cumulative PnL computed from fill prices and fees; no single-endpoint approximation is used

#### Scenario: Close path uses Nautilus position events

- GIVEN an open position and SL/TP/trailing exit is triggered
- WHEN ExitManager submits a closing order
- THEN `on_position_closed` provides final PnL; the strategy does NOT compute PnL from indicator values or approximations

### Requirement: Native-Compat Parity Reporting

The system MUST report divergence between `nautilus_trade_fill` and `compat_fixed_slippage` explicitly. When native PnL, trade count, or timing diverges beyond tolerances, the metrics output MUST include a `parity_warnings` list with specific diverging fields. Divergence SHALL NOT be hidden or silently dropped.

#### Scenario: Native PnL diverges from compat beyond tolerance

- GIVEN a strategy run in both `nautilus_trade_fill` and `compat_fixed_slippage` modes
- WHEN native PnL differs from compat by more than 1%
- THEN metrics include `parity_warnings` with entry `pnl_divergence_pct: X.X%` and the native result is clearly labeled as divergent

#### Scenario: Native trade count matches compat

- GIVEN a strategy run in both execution modes on identical data
- WHEN trade counts match exactly
- THEN `parity_warnings` is empty for the trade_count field

### Requirement: Native Entry Sizing Uses Rolling Equity

`_native_entry_quantity()` in `YAMLSignalStrategy` MUST compute position size from `self._native_current_equity` (rolling equity, updated on every `on_position_closed` event) instead of `cfg.initial_capital` (frozen at run start). This is required for compat↔native fidelity: compat sizing through `TradeSimulator` also uses rolling account balance, so freezing capital at `initial_capital` breaks parity after trade 1.

`_native_current_equity` MUST be initialized to `cfg.initial_capital` before the first trade and MUST be updated to `initial_capital + cumulative_realized_pnl` on each `on_position_closed` event.

(Previously: `_native_entry_quantity()` used `cfg.initial_capital` throughout the backtest run, producing identical sizing for every trade regardless of prior PnL — breaking fidelity after the first fill.)

#### Scenario: First trade uses initial capital

- GIVEN a `nautilus_trade_fill` backtest starting with `initial_capital = 10000 USDT` and no prior trades
- WHEN the first entry signal fires and `_native_entry_quantity()` is called
- THEN the computed quantity equals `(initial_capital * position_pct * leverage) / entry_price`; `_native_current_equity` equals `initial_capital` at this point

#### Scenario: Sizing grows after a winning trade

- GIVEN a `nautilus_trade_fill` backtest where trade 1 closes with `realized_pnl = +200 USDT`
- WHEN `on_position_closed` is processed and trade 2's entry signal fires
- THEN `_native_current_equity` equals `initial_capital + 200`; the computed quantity for trade 2 is strictly greater than the quantity computed for trade 1 at the same `position_pct` and `entry_price`

#### Scenario: Sizing shrinks after a losing trade

- GIVEN a `nautilus_trade_fill` backtest where trade 1 closes with `realized_pnl = -150 USDT`
- WHEN `on_position_closed` is processed and trade 2's entry signal fires
- THEN `_native_current_equity` equals `initial_capital - 150`; the computed quantity for trade 2 is strictly less than the quantity computed for trade 1 at the same `position_pct` and `entry_price`

#### Scenario: Rolling equity survives multiple trades

- GIVEN a `nautilus_trade_fill` backtest with three sequential trades with PnL of +100, -80, +60 USDT
- WHEN all three `on_position_closed` events are processed
- THEN `_native_current_equity` after trade 3 equals `initial_capital + 80`; trade 4 sizing (if any) uses that accumulated equity

#### Scenario: Frozen-capital path is removed

- GIVEN any active code path in `_native_entry_quantity()`
- WHEN the method computes position size
- THEN `cfg.initial_capital` MUST NOT be the sole sizing input; only `_native_current_equity` is used after initialization

### Requirement: ExitManager Nautilus Integration

In `nautilus_trade_fill` mode, ExitManager MUST convert exit decisions into Nautilus closing orders (SL, TP1/TP2, trailing, max-hold, exit-condition, end-of-data force close). Low-before-high-close conservative ordering MUST be preserved when compatibility mode requires it.

#### Scenario: SL triggers closing order

- GIVEN open position and price hits SL level
- WHEN ExitManager evaluates stop-loss
- THEN a closing market order is submitted at Nautilus; position closes via event

#### Scenario: TP1 partial close

- GIVEN open position and price hits TP1
- WHEN ExitManager evaluates take-profit-one
- THEN a reduce-only order for partial quantity is submitted; position changed event reflects reduced size

### Requirement: Compatibility Mode Preservation

`compat_fixed_slippage` mode MUST produce identical trade history to the current `TradeSimulator` path. No regression in existing parity tests.

#### Scenario: Compat mode matches TradeSimulator

- GIVEN same strategy, data, and config
- WHEN a backtest runs in `compat_fixed_slippage` mode
- THEN trades, PnL, and entry/exit prices match the legacy `TradeSimulator` within declared tolerances

#### Scenario: Compat mode labeled as bridge

- GIVEN any result from `compat_fixed_slippage` mode
- WHEN results are reported or logged
- THEN output MUST include a label indicating this is a compatibility bridge, not final fidelity

### Requirement: Experimental Mode Guardrails

Execution modes follow a three-state gate model based on fidelity gate results:

| Gate State | `nautilus_trade_fill` | `nautilus_l2_fill` / unsupported |
|------------|----------------------|----------------------------------|
| Untested / unknown | Warning + allow + reconciliation metadata | Hard-reject |
| Tested and failed | Hard-reject | Hard-reject |
| Tested and passed | Promotion (no warning) | N/A (no gate path yet) |

Results produced under warning+allow MUST include a `reconciliation` metadata block listing which gates are untested or failing. `nautilus_l2_fill` and unsupported modes MUST always hard-reject regardless of gate state.

#### Scenario: Native mode with untested gates — warning + allow

- GIVEN `nautilus_trade_fill` is selected and fidelity gates have not been run or are unknown
- WHEN the backtest initializes
- THEN the system logs a warning listing untested gates; results include `reconciliation` metadata with `gate_status: untested`; the backtest proceeds

#### Scenario: Native mode with failed gates — hard-reject

- GIVEN `nautilus_trade_fill` is selected and at least one fidelity gate has been tested and failed
- WHEN the backtest initializes
- THEN the system MUST reject with an error listing which gate(s) failed; no backtest runs

#### Scenario: Native mode with passed gates — promotion

- GIVEN all fidelity gates for `nautilus_trade_fill` pass (determinism x3, trade parity, event sanity)
- WHEN `--execution-mode nautilus_trade_fill` is used without `--allow-native-experimental`
- THEN the backtest runs without warning; no experimental label in output

#### Scenario: L2 fill or unsupported mode — always hard-reject

- GIVEN `nautilus_l2_fill` or an unsupported execution mode is selected
- WHEN the backtest initializes
- THEN the system MUST hard-reject regardless of gate state with an error: "execution mode not supported for backtesting"

#### Scenario: Strategy-specific minimal actor plan guardrail

- GIVEN a backtest uses the VAH-specific minimal actor plan
- WHEN results are output
- THEN metadata MUST include a warning: "experimental minimal actor plan — not for trust/edge claims"