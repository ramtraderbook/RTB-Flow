# Execution Specification

## Purpose

Nautilus-native order path for `YAMLSignalStrategy`: signals produce Nautilus orders, fills/PnL/trades come from Nautilus events, not `TradeSimulator`. Compatibility mode preserved as regression bridge.

## Requirements

### Requirement: Execution Mode Configuration

The system SHALL expose an `execution_mode` config with three values: `compat_fixed_slippage`, `nautilus_trade_fill`, `nautilus_l2_fill`. Default MUST be `compat_fixed_slippage` until fidelity gates pass.

#### Scenario: Default mode is compatibility

- GIVEN a backtest config with no explicit execution_mode
- WHEN the engine initializes
- THEN execution_mode defaults to `compat_fixed_slippage` and behavior matches current `TradeSimulator`

#### Scenario: Explicit native mode before gates pass

- GIVEN a config with `execution_mode: nautilus_trade_fill`
- WHEN the engine starts
- THEN a warning MUST be logged that this mode is experimental until fidelity gates pass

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

`YAMLSignalStrategy` MUST handle Nautilus events — `on_order_filled`, `on_position_opened`, `on_position_changed`, `on_position_closed` — as the sole source of trade/PnL truth in `nautilus_trade_fill` mode.

#### Scenario: Order fills produce position lifecycle events

- GIVEN a market order submitted by the strategy
- WHEN Nautilus `SimulatedExchange` fills the order
- THEN the strategy receives `on_order_filled` and `on_position_opened`; trade/PnL data is built from these events, not from `TradeSimulator`

#### Scenario: Position closes on exit signal

- GIVEN an open position and ExitManager produces an exit
- WHEN strategy handles exit in `nautilus_trade_fill` mode
- THEN a closing/reduce-only order is submitted; `on_position_closed` event provides final PnL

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

`nautilus_trade_fill` and `nautilus_l2_fill` MUST NOT become default execution modes until all fidelity gates (see fidelity spec) pass. Results produced under experimental modes MUST carry a warning in logs and result metadata.

#### Scenario: Promoting native mode without gates

- GIVEN `nautilus_trade_fill` passes its own unit tests but trade-parity gate fails
- WHEN a user attempts to set it as default
- THEN the system MUST reject the change; default remains `compat_fixed_slippage`

#### Scenario: Strategy-specific minimal actor plan guardrail

- GIVEN a backtest uses the VAH-specific minimal actor plan
- WHEN results are output
- THEN metadata MUST include a warning: "experimental minimal actor plan — not for trust/edge claims"