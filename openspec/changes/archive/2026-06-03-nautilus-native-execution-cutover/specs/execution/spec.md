# Delta for Execution

## ADDED Requirements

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

## MODIFIED Requirements

### Requirement: Execution Mode Configuration

The system SHALL expose an `execution_mode` config with three values: `compat_fixed_slippage`, `nautilus_trade_fill`, `nautilus_l2_fill`. Default MUST be `compat_fixed_slippage`. After fidelity gates pass, `nautilus_trade_fill` MUST be selectable without an experimental opt-in flag.

(Previously: `nautilus_trade_fill` required `--allow-native-experimental`; this change removes that gate after parity is green.)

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

### Requirement: Fill and Position Lifecycle

`YAMLSignalStrategy` MUST handle Nautilus events — `on_order_filled`, `on_position_opened`, `on_position_changed`, `on_position_closed` — as the sole source of trade/PnL truth in `nautilus_trade_fill` mode. Equity curve MUST be built from cumulative fill events, not from a single-endpoint snapshot.

(Previously: equity was a single-point approximation; this change requires tick-level equity from events.)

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