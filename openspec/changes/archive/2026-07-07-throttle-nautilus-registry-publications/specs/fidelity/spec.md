# Delta for Fidelity

## ADDED Requirements

### Requirement: Throttled Registry Parity Gate

Backtests with registry throttling enabled (`_throttle_registry_writes=True`) MUST produce bit-exact identical strategy decisions, trade history, and aggregate metrics as unthrottled runs (`_throttle_registry_writes=False`) on identical data and config.

#### Scenario: Throttled-vs-unthrottled determinism

- GIVEN identical strategy, data, and config
- WHEN two backtest runs differ only in `_throttle_registry_writes` (True vs False)
- THEN the strategy signal list (type, timestamp, convergence) is identical; trade history is bit-exact; PnL and all aggregate metrics match

#### Scenario: Registry snapshot parity at bar boundaries

- GIVEN both throttled and unthrottled runs over the same data
- WHEN registry snapshots are captured at each 5m evaluation boundary
- THEN all keys consumed by `TriggerEvaluator` are byte-exact between throttled and unthrottled runs

#### Scenario: Diagnostics parity sustained across runs

- GIVEN the determinism gate (`test_smoke_determinism_x3`) running with `_throttle_registry_writes=True`
- WHEN the test runs three times
- THEN all three produce identical metrics (same as the existing unthrottled gate)

## MODIFIED Requirements

### Requirement: Performance Benchmark Gate

Performance benchmarks MUST be recorded for 1d, 4d, 30d, and projected 100d runs. No optimization that alters signals/trades is acceptable regardless of speed gain. Optimizations that reduce redundant computation while preserving decision-time snapshot values (e.g., registry throttling at bar boundaries) MUST pass the throttled parity gate before promotion.

(Previously: Performance benchmarks must be recorded for standard durations; no optimization that alters signals/trades is acceptable regardless of speed gain)

#### Scenario: Benchmark report produced

- GIVEN a standard hardware reference
- WHEN a benchmark run completes for each duration
- THEN a report lists wall-time, CPU-time, memory peak, trade count, and final PnL for each duration

#### Scenario: Optimization preserves fidelity

- GIVEN an optimization that changes actor plan or cache behavior
- WHEN benchmarked against canonical full plan
- THEN signals and trades MUST be identical; speedup alone does not justify promotion

#### Scenario: Throttled optimization passes parity before promotion

- GIVEN an optimization that throttles registry writes while preserving bar-boundary values
- WHEN throttled parity gate passes
- THEN the optimization MAY be promoted with documented speedup metrics