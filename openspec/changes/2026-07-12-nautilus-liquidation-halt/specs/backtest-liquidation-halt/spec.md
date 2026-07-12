# Backtest Liquidation Halt Specification

## Purpose

Define the intrabar maintenance-margin breach halt for the Nautilus **native**
backtest lane (`nautilus_trade_fill`). Today the backtester floors equity at 0
post-hoc and never stops execution when an open position breaches Binance
USDT-M maintenance margin intrabar, letting a strategy "survive" a price
excursion that real capital would not — fabricating edge. This spec makes the
halt real: detected and enforced during `on_bar`, not relabeled after the run.
Scope: native lane only; compat lane (`TradeSimulator`) mirror is a deferred
fast-follow and out of scope here.

## Requirements

### Requirement: Intrabar Breach Detection

The system MUST evaluate, on every 5m bar with an open position, whether the
bar's worst-case intrabar price (`bar.low` for LONG, `bar.high` for SHORT)
breaches the position's maintenance-margin threshold under cross margin,
using the existing `_update_mtm_drawdown` seam.

#### Scenario: Breach detected

- GIVEN an open LONG position and cross account equity
- WHEN a 5m bar's `low` reaches or crosses the computed liquidation price
- THEN the system MUST flag a maintenance-margin breach for that bar

#### Scenario: No breach — bit-exact preserved

- GIVEN an open position
- WHEN a 5m bar's worst-case price does NOT reach the liquidation price
- THEN no breach is flagged, the position remains open, and the run's outputs
  MUST be bit-exact identical to the pre-change behavior

### Requirement: Forced Close at Liquidation Price

WHEN a breach is detected for a bar, the system MUST force-close the position
at the computed liquidation price, applying the normal taker exit fee, BEFORE
evaluating the strategy's normal SL/TP exit logic for that bar.

#### Scenario: Forced close precedes SL/TP evaluation

- GIVEN a bar that both breaches maintenance margin AND would independently
  hit the strategy's SL/TP level
- WHEN `on_bar` processes the bar
- THEN the forced liquidation close MUST execute first, and the SL/TP exit
  logic MUST NOT execute afterward for the already-closed position

#### Scenario: Realized loss and equity accounting

- GIVEN a forced liquidation close at price `P_liq` with taker fee `f`
- WHEN the close is booked
- THEN the trade's realized PnL MUST reflect `P_liq` and the taker fee, and
  `_native_current_equity` MUST be updated to reflect the loss

### Requirement: Post-Halt Order Suppression

WHEN a position is forced-closed by a liquidation halt on a bar, the system
MUST NOT open any new position from that same bar's signal evaluation.

#### Scenario: No re-entry on the liquidation bar

- GIVEN a bar that triggers a forced liquidation close
- WHEN the strategy would otherwise emit a new entry signal on that same bar
- THEN no new order MUST be submitted for that bar

### Requirement: Trade Record Distinguishes Liquidation Exits

Each forced liquidation close MUST be recorded with an `exit_reason` distinct
from normal SL/TP/manual exits, so downstream reporting can identify it.

#### Scenario: Liquidation exit reason recorded

- GIVEN a forced liquidation close
- WHEN the trade row is written
- THEN `exit_reason` MUST identify it as a liquidation exit (not `stop_loss`,
  `take_profit`, or any other existing reason)

### Requirement: Metrics Flag Reconciliation

The existing `liquidated`, `equity_floor_masked`, and `mtm_liquidation_breach`
metrics flags MUST reconcile with (confirm) an upstream real halt rather than
being derived purely post-hoc from a floored-equity heuristic.

(Previously: these flags were set post-hoc from equity-floor detection with no
upstream halt ever having occurred — a strategy could show `liquidated=true`
while having kept trading past the breach point within the same run.)

#### Scenario: Flags confirm a real halt occurred

- GIVEN a run in which a liquidation halt fired on at least one bar
- WHEN metrics are computed for that run
- THEN `liquidated` MUST be true, and it MUST correspond to an actual forced
  close event, not merely a floored-equity value with no matching halt

#### Scenario: No halt, no liquidation flag

- GIVEN a run in which no bar ever breached maintenance margin
- WHEN metrics are computed
- THEN `liquidated` MUST be false

### Requirement: Fee and Equity Reconciliation

The forced liquidation close MUST reconcile 3-way with the run's trade ledger,
equity curve, and `total_fees` accounting (per existing fidelity gate F9) —
the liquidation exit is an ordinary fee-bearing trade for reconciliation
purposes, not an out-of-band adjustment.

#### Scenario: Liquidation trade reconciles like any other trade

- GIVEN a run containing one forced liquidation close among other normal exits
- WHEN the F9 3-way reconciliation check runs (trades vs equity vs total_fees)
- THEN the liquidation trade's fee and PnL MUST reconcile exactly, with no
  discrepancy attributable to the liquidation path

### Requirement: Native-Lane Scope Only

This liquidation halt MUST apply only to the native execution lane
(`nautilus_trade_fill`). The compat lane (`TradeSimulator`,
`compat_fixed_slippage`) MUST NOT be affected by this change and remains
without an intrabar halt until a separate fast-follow change.

#### Scenario: Compat lane unaffected

- GIVEN a backtest run using `--execution-mode compat_fixed_slippage`
- WHEN a bar would have breached maintenance margin under the native
  formula
- THEN no liquidation halt occurs in the compat lane (unchanged behavior)

### Requirement: Determinism

Given identical code, data, and config, a run that includes a liquidation
halt MUST produce bit-exact identical results across repeated executions.

#### Scenario: Repeated liquidating run is bit-exact

- GIVEN a scenario that triggers a liquidation halt
- WHEN the same backtest is run twice with identical inputs
- THEN both runs MUST produce identical trade sequences, exit prices, and
  metrics
