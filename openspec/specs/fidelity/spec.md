# Fidelity Gates Specification

## Purpose

Deterministic, reproducible, and parity-verified backtesting. Every optimization or mode change MUST prove it doesn't alter signals, trades, or PnL before becoming canonical.

## Requirements

### Requirement: Determinism Gate

Same config + same data MUST produce bit-exact identical trades, metrics, and PnL across repeated runs. No wall-clock dependency in any decision path. This requirement applies to BOTH compat and native execution modes.

The wall-clock leak detector MUST be a single unified gate covering signal decision paths, indicator computation paths, and backtest/replay paths. Per-module wall-clock tests are consolidated into this one authoritative gate.

#### Scenario: Triple-run determinism

- GIVEN a backtest config with fixed data and parameters
- WHEN the backtest runs three times sequentially
- THEN all three runs produce identical trade lists, PnL values, and aggregate metrics

#### Scenario: No wall-clock leak

- GIVEN indicator or signal code that uses timestamps
- WHEN backtest mode is active
- THEN all time references resolve to sim-time (`trade["timestamp"]`); `time.monotonic()` or `datetime.now()` MUST NOT appear in decision paths across signals/, indicators/, and backtest/

#### Scenario: Unified wall-clock runtime gate

- GIVEN a bounded backtest run with `time.time` and `datetime.now` monkeypatched to raise
- WHEN the backtest executes its full decision path (signal evaluation, indicator computation, order/fill lifecycle)
- THEN no exception is raised; all paths resolve via sim-time

#### Scenario: Native mode determinism x3

- GIVEN a `nautilus_trade_fill` config with fixed data and parameters
- WHEN the backtest runs three times sequentially
- THEN all three runs produce identical native event sequences, trade lists, equity curves, and fee totals

### Requirement: CI Fidelity Gate Enforcement

Active Phase 2 fidelity gates (`wall_clock`, `determinism`, and `signal_parity`) MUST be enforceable as local and CI blockers. Future gates (trade parity, cache parity, paper/replay parity, event sanity expansions) MUST be added to the same gate runner when their phases introduce them. A failing active gate MUST prevent promotion or merge. Gate tests that cannot find data MUST fail explicitly rather than skip silently; GATE_PASS MUST NOT be produced when any selected test is skipped or exits with no trades.

#### Scenario: Pre-push hook blocks on gate failure

- GIVEN a developer pushes code to a monitored branch
- WHEN any fidelity gate test (`wall_clock`, `determinism`, or `signal_parity`) fails locally
- THEN the pre-push hook MUST reject the push with a message listing the failed gate(s)

#### Scenario: CI workflow blocks PR on gate failure

- GIVEN a PR targeting the main branch
- WHEN CI runs fidelity gate tests and any gate fails
- THEN the PR MUST be blocked from merge and the CI report MUST list which gate(s) failed

#### Scenario: All gates pass allows merge

- GIVEN a PR targeting the main branch
- WHEN all fidelity gate tests pass in CI
- THEN CI reports green and the PR MAY proceed to merge

#### Scenario: Skipped test produces GATE_FAIL

- GIVEN a CI run where a fidelity gate test cannot locate its data directory (neither local `data/` nor fixture)
- WHEN the test skips or exits with zero trades
- THEN the gate runner MUST report `GATE_FAIL` for that gate, not `GATE_PASS`

### Requirement: CI Fixture Data Provisioning

Fidelity gate tests MUST have access to a deterministic, versioned fixture dataset so that all active gates execute without local `data/`. Tests MUST prefer local full data when available and fall back to the committed fixture only when local data is absent. Fixture size and schema MUST be bounded and documented.

#### Scenario: Fixture provides data when local absent

- GIVEN a CI environment where `PROJECT_ROOT / "data"` does not exist
- WHEN a fidelity gate test resolves its data directory
- THEN the test MUST use `backend_nautilus/tests/fixtures/data/` as fallback and proceed without skips

#### Scenario: Local data preferred over fixture

- GIVEN a local environment where `PROJECT_ROOT / "data"` contains the required parquet files
- WHEN a fidelity gate test resolves its data directory
- THEN the test MUST use the local `data/` directory, not the fixture directory

#### Scenario: Gate fails on skip, not false-green

- GIVEN a fidelity gate runner executing with fixture data
- WHEN any gate test is skipped or produces zero trades due to missing data
- THEN the runner MUST report `GATE_FAIL`; skips MUST NOT produce GATE_PASS

#### Scenario: Fixture regeneration is reproducible

- GIVEN local `data/btcusdt/` with 2026-03-10 data
- WHEN `scripts/regenerate_ci_fixtures.py` is executed
- THEN fixture files under `backend_nautilus/tests/fixtures/data/btcusdt/` are reproduced byte-exact (parquet content, not file metadata) from local data

#### Scenario: Fixture size bounded

- GIVEN the committed fixture directory
- WHEN total fixture size is measured
- THEN it MUST NOT exceed 1 MB

#### Scenario: Fixture schema documented

- GIVEN the fixture directory
- THEN a `README.md` MUST document origin date (2026-03-10), row counts per file, schema columns, and the regeneration command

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

#### Scenario: Fee reconciliation from commission events

- GIVEN a `nautilus_trade_fill` backtest that completes with N trades
- WHEN all Nautilus commission events are summed
- THEN the total fees from commission events MUST match the sum of per-trade fees in the metrics output within 0.01%