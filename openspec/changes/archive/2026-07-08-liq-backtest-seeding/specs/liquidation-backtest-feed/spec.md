# Liquidation Backtest Feed Specification

## Purpose

Define how recorded forceOrder liquidation events are fed into `LiquidationActor` during
a Nautilus backtest, and the contract for un-gating `liq_*` indicators so they become usable
by the generator/catalog. Scope: Nautilus backtest only.

## Requirements

### Requirement: As-Of Ordered Feed (No Lookahead)

The backtest MUST feed liquidation events to the `LiquidationCalculator` ordered by event
timestamp. At any given sim-time, ONLY events with `timestamp <= current sim-time` MUST
influence any published `liq_*` value. No event with a future timestamp (relative to current
sim-time) may affect the current output.

#### Scenario: Only past-and-present events influence output

- GIVEN recorded liquidation events at `t1 < t2 < t3`
- WHEN the backtest advances sim-time to `t2`
- THEN `liq_*` values published at `t2` reflect `t1` and `t2` only
- AND the event at `t3` does NOT influence the value published at `t2`

#### Scenario: Future event later becomes visible

- GIVEN the same events at `t1 < t2 < t3`
- WHEN the backtest advances sim-time to `t3` or later
- THEN `liq_*` values published from that point on MAY reflect `t3`

### Requirement: Incremental Cursor Draining

Events MUST be drained incrementally via a monotonic cursor as sim-time advances (on each
`on_trade_tick`), NOT bulk-loaded up front into the calculator. The cursor MUST never
re-process an already-drained event and MUST never skip an event whose timestamp has been
reached.

#### Scenario: Cursor advances monotonically

- GIVEN a loaded, timestamp-ordered sequence of liquidation events
- WHEN sim-time advances across multiple ticks
- THEN each event is drained into the calculator exactly once, in timestamp order
- AND no event is drained more than once
- AND no event whose timestamp has been reached is left undrained

### Requirement: Graceful Behavior With No Data

When no liquidation data exists for the backtest date range, all `liq_*` keys MUST publish
`None` (unchanged from current behavior). The backtest MUST NOT error or halt due to missing
liquidation data.

#### Scenario: Empty liquidation data

- GIVEN a backtest date range with no recorded liquidation events
- WHEN the backtest runs to completion
- THEN every `liq_*` key publishes `None` for the entire run

### Requirement: Non-None Emission Once Events Accumulate

When liquidation data exists for the range, `liq_*` keys MUST emit non-`None` values once
enough events have accumulated within the replay window via the cursor feed. No pre-replay
warmup mechanism exists; early bars in the replay MAY have thin history until sufficient
events accumulate — this is an accepted, deferred limitation, not a defect.

#### Scenario: Values become available as events accumulate

- GIVEN recorded liquidation events distributed across the backtest range
- WHEN sim-time has advanced far enough for the calculator to accumulate a computable window
- THEN the relevant `liq_*` keys publish non-`None` values
- AND bars before that point MAY still publish `None` or thin-history values

### Requirement: Deterministic Output

Given the same liquidation data and the same backtest date range, `liq_*` outputs MUST be
bit-identical across repeated runs. No wall-clock-derived state may influence the feed or
the published values.

#### Scenario: Repeat run produces identical output

- GIVEN a fixed liquidation dataset and a fixed backtest date range
- WHEN the backtest is run twice with identical configuration
- THEN all published `liq_*` values are bit-identical across both runs

### Requirement: Generator Un-Gating Consistency

The `liq_` indicator prefix MUST be removed from the generator's unsupported-indicator gate,
and this change MUST be reflected consistently across `nautilus_indicator_gate.py`, the
coverage matrix, and their associated tests. No file may retain a stale gated/unsupported
state for `liq_*` once this change lands.

#### Scenario: liq_ indicators pass the gate

- GIVEN a strategy YAML referencing a `liq_*` indicator
- WHEN the generator validates the strategy against `nautilus_indicator_gate.py`
- THEN the `liq_*` reference is accepted, not flagged as unsupported

#### Scenario: Coverage matrix reflects wired status

- GIVEN the coverage matrix documentation/tests for `liq_*` keys
- WHEN the matrix is generated or its tests run
- THEN `liq_*` keys are marked as supported/wired/as-of, not gated

## Non-Goals

- `net_*` / `funding_*` actor feeds — separate future change.
- Pre-replay-window liquidation warmup — no such mechanism exists; deferred.
- Historical backfill of liquidation data — Binance forceOrder data is forward-only;
  not solved by this change.
