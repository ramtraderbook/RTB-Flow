# Delta Spec — Depth data feed in the production backtest (PR1)

Scope: PR1 ONLY. The fidelity-critical slice. Data source is the $100-bucketed DOM
(`data/btcusdt/depth_snapshots/*.parquet`) surfaced as `BucketedDepthSnapshot`.
Keys that need a raw L2 book remain `None` + warning and are out of scope.

## ADDED Requirements

### Requirement: Depth snapshots are fed into the backtest engine when (and only when) a depth actor is planned

The production run path (`scripts/run_backtest_nautilus.py`) SHALL feed
`BucketedDepthSnapshot` data into the `BacktestEngine` for each replay day, using the
existing feeder `add_depth_data_to_engine()`, if and only if the resolved actor plan
contains at least one depth actor. The depth-actor predicate SHALL be derived from the
plan's trust-tier metadata (`plan.actor_trust_tiers` non-empty), which enumerates exactly
the SCREENING-tier depth actors (`DepthSnapshotActor`, `WallActor`, `StackingActor`,
`ExhaustionActor`), so the predicate stays in sync with the actor set automatically.

The feed SHALL occur in both the catalog run loop and the non-catalog run loop, per day,
before `engine.sort_data()`, so depth is interleaved by `ts_init` alongside ticks/bars.
The feed MUST use `data.ts_event` / `ts_init` sim-time only; it MUST NOT introduce any
wall-clock (`time.time`, `time.monotonic`, `datetime.now`) into the decision/feed path.

#### Scenario: Strategy uses a depth key — depth snapshots reach the engine
- **WHEN** a backtest runs a strategy whose plan includes a depth actor and depth
  snapshot parquet exists for the range
- **THEN** `BucketedDepthSnapshot` instances are added to the engine for each day before
  `sort_data()`
- **AND** at least one depth registry key published by the depth actor is non-None after
  the run

#### Scenario: Strategy uses no depth key — run is byte-identical to today
- **WHEN** a backtest runs a strategy whose plan contains no depth actor
- **THEN** the feeder is never called (predicate is false)
- **AND** the sequence of `engine.add_data(...)` calls, `sort_data()`, and `run()` is
  unchanged from current master, producing byte-identical trades/equity/metrics

#### Scenario: Depth actor planned but no depth parquet for the range
- **WHEN** a depth actor is planned but no `depth_snapshots` parquet exists for the range
- **THEN** the feeder loads an empty list and is a no-op (adds zero snapshots)
- **AND** trade replay completes normally (missing depth data does not break the run),
  matching the feeder's documented no-op contract

#### Scenario: Feed is per-day and consistent across both run loops
- **WHEN** the backtest uses the catalog loop OR the non-catalog loop
- **THEN** depth is fed once per replay day in whichever loop executes, before that day's
  `sort_data()`, with no double-feed and no cross-day leakage

### Requirement: An E2E integration test proves the feed path end-to-end and fails on current master

A new integration test SHALL build an actor plan from a depth-key strategy, execute the
real production feed path (not a direct unit call to `add_depth_data_to_engine()`), and
assert both that the engine received `BucketedDepthSnapshot` data AND that at least one
depth registry key is published non-None. The test MUST fail against current master
(proving it has teeth) and pass after PR1.

#### Scenario: E2E test fails before the fix, passes after
- **WHEN** the E2E test runs against current master (no feed call site)
- **THEN** it fails because no `BucketedDepthSnapshot` reaches the engine and the depth key
  is `None`
- **WHEN** the same test runs after PR1 wires the feed
- **THEN** it passes: depth data reaches the engine and the depth key is non-None

#### Scenario: Non-depth control asserts byte-identical behavior
- **WHEN** the test suite runs a non-depth strategy through the same path
- **THEN** it asserts the feeder was not invoked and the add_data call sequence is
  unchanged, protecting the byte-identical guarantee
