# Fidelity Gates Specification

## Purpose

Deterministic, reproducible, and parity-verified backtesting. Every optimization or mode change MUST prove it doesn't alter signals, trades, or PnL before becoming canonical.

## Requirements

### Requirement: Determinism Gate

Same config + same data MUST produce bit-exact identical trades, metrics, and PnL across repeated runs. No wall-clock dependency in any decision path.

#### Scenario: Triple-run determinism

- GIVEN a backtest config with fixed data and parameters
- WHEN the backtest runs three times sequentially
- THEN all three runs produce identical trade lists, PnL values, and aggregate metrics

#### Scenario: No wall-clock leak

- GIVEN indicator or signal code that uses timestamps
- WHEN backtest mode is active
- THEN all time references resolve to sim-time (`trade["timestamp"]`); `time.monotonic()` or `datetime.now()` MUST NOT appear in decision paths

### Requirement: Signal Parity Gate

The dependency-aware actor planner MUST produce signals identical to the full actor plan for the same strategy and data. No indicator dependency may be dropped implicitly.

#### Scenario: Dependency plan matches full plan

- GIVEN a representative set of YAML strategies
- WHEN dependency-plan and full-plan backtests run on same data
- THEN signal lists (type, timestamp, convergence) are identical

#### Scenario: Missing dependency detected

- GIVEN a YAML strategy that references an indicator whose actor is not in the dependency plan
- WHEN the planner resolves dependencies
- THEN an error is raised before replay starts, listing the missing actor/key

### Requirement: Trade Parity Gate

Compatibility mode (`compat_fixed_slippage`) MUST reproduce the current `TradeSimulator` trade history within declared tolerances. This gate MUST pass before any other mode promotion.

#### Scenario: Compat trade parity

- GIVEN same strategy, data, config
- WHEN `compat_fixed_slippage` and legacy `TradeSimulator` runs are compared
- THEN entry/exit times match within 1 bar, prices within 0.01%, PnL within 0.1%, trade count exact match

### Requirement: Cache-vs-Full Parity Gate

Indicator stream cache MUST be an acceleration layer, not a replacement for execution truth. Cached indicator values for any timestamp MUST match values produced by a full replay within floating-point tolerance.

#### Scenario: Cache indicator value parity

- GIVEN a day with cached indicator snapshots
- WHEN cached values are compared against a fresh full replay of the same day
- THEN every registry value at every 5s tick matches within 1e-10 absolute tolerance

#### Scenario: Cache key invalidation on code change

- GIVEN a cache built with code hash H1
- WHEN indicator actor code changes (new hash H2)
- THEN the cache MUST emit a warning and MUST NOT be used without explicit rebuild

### Requirement: Performance Benchmark Gate

Performance benchmarks MUST be recorded for 1d, 4d, 30d, and projected 100d runs. No optimization that alters signals/trades is acceptable regardless of speed gain.

#### Scenario: Benchmark report produced

- GIVEN a standard hardware reference
- WHEN a benchmark run completes for each duration
- THEN a report lists wall-time, CPU-time, memory peak, trade count, and final PnL for each duration

#### Scenario: Optimization preserves fidelity

- GIVEN an optimization that changes actor plan or cache behavior
- WHEN benchmarked against canonical full plan
- THEN signals and trades MUST be identical; speedup alone does not justify promotion

### Requirement: Nautilus Event Sanity Gate

In `nautilus_trade_fill` mode, order/fill/position events MUST be internally consistent: no overlapping positions unless the strategy explicitly allows, every fill has a corresponding order, every closed position has a matching `on_position_closed`.

#### Scenario: Fill-order correspondence

- GIVEN a `nautilus_trade_fill` backtest
- WHEN all fills are collected
- THEN every fill references an order submitted by the strategy; no orphan fills exist

#### Scenario: No spurious overlapping positions

- GIVEN a single-direction strategy (no hedging)
- WHEN a new signal opens a position before the prior position closes
- THEN the system MUST reject or queue the order; no simultaneous opposing positions exist for the same instrument