# Delta for Fidelity

## ADDED Requirements

### Requirement: Native Execution Determinism Gate

In `nautilus_trade_fill` mode, the system MUST pass a triple-run determinism test producing bit-exact trades, metrics, and equity curve. Any wall-clock or non-deterministic dependency in the native execution path constitutes a gate failure.

#### Scenario: Native triple-run determinism

- GIVEN a `nautilus_trade_fill` backtest with fixed data and config
- WHEN the backtest runs three times sequentially with identical parameters
- THEN all three runs produce identical trade lists, PnL values, equity curves, and aggregate metrics — including fees and fill timestamps

#### Scenario: No wall-clock leak in native execution path

- GIVEN indicator, signal, or exit code that could reference wall-clock time
- WHEN `nautilus_trade_fill` mode is active
- THEN all time references in the order/fill/position/lifecycle path resolve to Nautilus sim-time; `time.monotonic()` or `datetime.now()` MUST NOT appear in any decision path that affects order submission, fill handling, or PnL computation

### Requirement: Native-Compat Trade Parity Gate

`nautilus_trade_fill` mode MUST reproduce `compat_fixed_slippage` trade history within declared tolerances for the same strategy and data. This gate MUST pass before `nautilus_trade_fill` can be promoted as default.

#### Scenario: Native trade parity within tolerance

- GIVEN a strategy run in both `nautilus_trade_fill` and `compat_fixed_slippage` on identical data
- WHEN trade lists are compared
- THEN trade count is exactly equal; entry/exit times match within 1 bar; PnL per trade matches within 1%; win rate matches within 0.5 percentage points

#### Scenario: L2 queue modeling not required

- GIVEN the current change scope
- WHEN fidelity gates are evaluated
- THEN `nautilus_l2_fill` execution mode and depth-based fill modeling are explicitly excluded from parity requirements; only `nautilus_trade_fill` and `compat_fixed_slippage` are compared

## MODIFIED Requirements

### Requirement: Determinism Gate

Same config + same data MUST produce bit-exact identical trades, metrics, and PnL across repeated runs. No wall-clock dependency in any decision path. This requirement now applies to BOTH compat and native execution modes.

(Previously: determinism gate only covered compat mode.)

#### Scenario: Triple-run determinism

- GIVEN a backtest config with fixed data and parameters
- WHEN the backtest runs three times sequentially
- THEN all three runs produce identical trade lists, PnL values, and aggregate metrics

#### Scenario: No wall-clock leak

- GIVEN indicator or signal code that uses timestamps
- WHEN backtest mode is active
- THEN all time references resolve to sim-time (`trade["timestamp"]`); `time.monotonic()` or `datetime.now()` MUST NOT appear in decision paths

#### Scenario: Native mode determinism x3

- GIVEN a `nautilus_trade_fill` config with fixed data and parameters
- WHEN the backtest runs three times sequentially
- THEN all three runs produce identical native event sequences, trade lists, equity curves, and fee totals

### Requirement: Nautilus Event Sanity Gate

In `nautilus_trade_fill` mode, order/fill/position events MUST be internally consistent: no overlapping positions unless the strategy explicitly allows, every fill has a corresponding order, every closed position has a matching `on_position_closed`.

(Previously: existed but without explicit fee reconciliation scenario.)

#### Scenario: Fill-order correspondence

- GIVEN a `nautilus_trade_fill` backtest
- WHEN all fills are collected
- THEN every fill references an order submitted by the strategy; no orphan fills exist

#### Scenario: No spurious overlapping positions

- GIVEN a single-direction strategy (no hedging)
- WHEN a new signal opens a position before the prior position closes
- THEN the system MUST reject or queue the order; no simultaneous opposing positions exist for the same instrument

#### Scenario: Fee reconciliation from commission events

- GIVEN a `nautilus_trade_fill` backtest that completes with N trades
- WHEN all Nautilus commission events are summed
- THEN the total fees from commission events MUST match the sum of per-trade fees in the metrics output within 0.01%