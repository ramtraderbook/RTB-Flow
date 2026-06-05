# Delta for Fidelity

## ADDED Requirements

### Requirement: CI Fidelity Gate Enforcement

Active Phase 2 fidelity gates (`wall_clock`, `determinism`, and `signal_parity`) MUST be enforceable as local and CI blockers. Future gates (trade parity, cache parity, paper/replay parity, event sanity expansions) MUST be added to the same gate runner when their phases introduce them. A failing active gate MUST prevent promotion or merge.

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

## MODIFIED Requirements

### Requirement: Determinism Gate

Same config + same data MUST produce bit-exact identical trades, metrics, and PnL across repeated runs. No wall-clock dependency in any decision path. This requirement applies to BOTH compat and native execution modes.

The wall-clock leak detector MUST be a single unified gate covering signal decision paths, indicator computation paths, and backtest/replay paths. Per-module wall-clock tests are consolidated into this one authoritative gate.

(Previously: Determinism gate had per-indicator wall-clock tests without specifying unified cross-path coverage)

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
