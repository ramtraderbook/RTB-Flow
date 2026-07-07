# Delta for tick-dispatch-memo

## ADDED Requirements

### Requirement: VPCalculator Compute Memoization Parity

`_VPCalculator.compute()` memoization MUST return bit-identical scalars (`vpoc`, `vah`, `val`, `total_volume`) and field-equivalent profile entries when profile state is unchanged. "Field-equivalent": same keys, same rounded values; object identity MAY differ.

#### Scenario: Identical output on repeated compute (no mutation)

- GIVEN a `_VPCalculator` with accumulated trades
- WHEN `compute()` is called twice without intervening mutation (`add_trade`, `on_bar_close`, `seed_from_klines`)
- THEN scalars are bit-identical and profile entries (if `include_profile=True`) have same keys with same rounded values

#### Scenario: Invalidation on add_trade

- GIVEN a `_VPCalculator` with cached output
- WHEN `add_trade()` is called
- THEN cache is invalidated; next `compute()` recomputes reflecting the new trade

#### Scenario: Invalidation on on_bar_close

- GIVEN a `_VPCalculator` with cached output
- WHEN `on_bar_close()` is called
- THEN cache is invalidated before internal compute; pre-reset profile is captured; subsequent `compute()` returns fresh/empty result

#### Scenario: Invalidation on seed_from_klines

- GIVEN a `_VPCalculator` with cached output
- WHEN `seed_from_klines()` is called
- THEN cache is invalidated; next `compute()` recomputes from seeded profile

### Requirement: Memoization Must Not Alter Observable Output

Memoization MUST NOT change published key names, value rounding, signal cadence, or live/backtest parity.

#### Scenario: Published keys unchanged

- GIVEN `VolumeProfileActor` with memoization active
- THEN registry key set and names are identical to non-memoized baseline

#### Scenario: Rounding and cadence unchanged

- GIVEN memoization active with 250ms sim-time throttle
- THEN `round()` results and publish intervals match non-memoized baseline

#### Scenario: Live/backtest parity preserved

- GIVEN memoized VP in both modes
- THEN same trade sequence produces identical indicator values

### Requirement: RegistryAdapter Batch Write

`RegistryAdapter.set_multi()` MUST set multiple key-value pairs atomically. Final registry state MUST match sequential `set()` calls.

#### Scenario: set_multi equivalence

- GIVEN a `RegistryAdapter`
- WHEN `set_multi({"a": 1, "b": 2})` is called
- THEN result equals sequential `set("a", 1); set("b", 2)`

#### Scenario: Empty set_multi is no-op

- GIVEN a `RegistryAdapter`
- WHEN `set_multi({})` is called
- THEN registry state is unchanged

### Requirement: BarStats to_dict Consistency

If `_BarAccumulator.to_dict()` uses template reuse, output MUST be field-equivalent to current implementation.

#### Scenario: Template reuse produces identical output

- GIVEN a `_BarAccumulator` with trades
- WHEN `to_dict()` is called with and without template reuse
- THEN both dicts have same keys and values (float equality)

#### Scenario: Zero-state correctness

- GIVEN a fresh `_BarAccumulator` (no trades)
- WHEN `to_dict()` is called
- THEN result has `low: 0.0` (not `inf`), `trade_count: 0`, `oi_change: None`

### Requirement: Performance Improvement Verification

Memoization SHOULD produce measurable wall-time reduction distinguishable from noise (≥1.0s on 50k ticks for primary slice).

#### Scenario: Primary slice (VP memoization) improvement

- GIVEN 50k-tick replay benchmark
- WHEN VP memoization is active vs baseline
- THEN wall-time reduction ≥1.0s and registry snapshots are field-equivalent

#### Scenario: Secondary slice (set_multi) improvement

- GIVEN 50k-tick replay benchmark
- WHEN `set_multi()` is adopted by VP, BarStats, OHLCV actors
- THEN measurable improvement ≥0.1s cumulative

### Requirement: Determinism Gate Passes with Memoization

Existing determinism/parity tests MUST pass unmodified. No wall-clock dependency in memoization code.

#### Scenario: Triple-run determinism

- GIVEN Nautilus backtest with memoized VP
- WHEN run three times with same config/data
- THEN all three produce bit-exact trade lists and metrics

#### Scenario: No wall-clock leak in memoization

- GIVEN memoization dirty-flag and cache logic
- WHEN inspected for time references
- THEN no `time.monotonic()`, `time.time()`, or `datetime.now()` in decision paths; dirty flags set by data mutation only