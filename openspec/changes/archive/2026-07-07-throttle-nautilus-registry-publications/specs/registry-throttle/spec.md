# Registry Throttle Specification

## Purpose

Reduce redundant per-tick registry publications from Nautilus actors while guaranteeing identical strategy decisions. Actors update internal state tick-by-tick (fidelity-critical) but publish to the registry only at bar boundaries, first tick, or explicit flush points.

## Requirements

### Requirement: Bar-Boundary Throttling

Actors that publish >20 flat keys per tick (`BarStatsActor`, `OHLCVActor`, and future high-volume actors) MUST support configurable `_throttle_registry_writes: bool`. When `True` (production default), `on_trade_tick` updates internal calculator state but skips registry publication except on force-flush events. When `False`, actors publish every tick (test/debug mode).

#### Scenario: Throttled actor skips mid-bar publications

- GIVEN `BarStatsActor` with `_throttle_registry_writes=True`
- WHEN `on_trade_tick` processes a trade that does not trigger a force-flush event
- THEN the internal calculator state is updated; no registry keys are published

#### Scenario: Unthrottled actor publishes every tick

- GIVEN `BarStatsActor` with `_throttle_registry_writes=False`
- WHEN `on_trade_tick` processes any trade
- THEN all 46 registry keys are published (same as current behavior)

#### Scenario: Engine runner default is throttled

- GIVEN `engine_runner.py` creates BarStatsActor and OHLCVActor
- WHEN no explicit throttle parameter is passed
- THEN `_throttle_registry_writes` defaults to `True`

### Requirement: Force-Flush Events

Throttled actors MUST publish all registry keys at force-flush events: (1) first tick of the replay, (2) any bar close boundary where evaluation occurs, (3) end of replay (optional, for data completeness).

#### Scenario: First-tick force flush

- GIVEN a throttled actor before any tick has been processed
- WHEN the first `on_trade_tick` arrives
- THEN all calculator state is published to the registry immediately (seeds initial values for early readers and tests)

#### Scenario: Bar-close force flush

- GIVEN a throttled actor processing ticks within a bar period
- WHEN `on_bar` fires for a bar boundary (5m, 15m, 1h, 4h, 1D)
- THEN all registry keys for that timeframe (plus cross-TF aggregate keys) are published before strategy reads them

#### Scenario: BarStats on_bar publishes all keys

- GIVEN `BarStatsActor` with `_throttle_registry_writes=True`
- WHEN `on_bar(5m)` fires
- THEN all 46 keys (9 per TF × 5 TFs + `bar_stats_4h_history`) are published to the registry

#### Scenario: OHLCV on_bar publishes all keys plus close

- GIVEN `OHLCVActor` with `_throttle_registry_writes=True`
- WHEN `on_bar(5m)` fires
- THEN all 30 keys (6 per TF × 5 TFs) plus `ohlcv_close` are published to the registry

### Requirement: Internal State Unchanged

Throttling affects only registry publication cadence. Internal calculator state (`BarStatsCalculator`, `OHLCVCalculator`) MUST continue receiving every trade tick unchanged. Throttling MUST NOT alter calculator accumulation logic, order of operations, or OI injection ordering.

#### Scenario: Calculator fidelity under throttle

- GIVEN identical input ticks
- WHEN comparing calculator internal state in throttled vs unthrottled mode
- THEN all accumulator values (running sums, histories, period trackers) are bit-exact identical

#### Scenario: OI injection ordering preserved

- GIVEN `BarStatsActor` with `_throttle_registry_writes=True`
- WHEN a tick crosses a bar boundary
- THEN OI injection happens before `update_trade()` — identical to unthrottled behavior

### Requirement: Future Mid-Bar Consumer Opt-Out

Any future consumer that reads registry values between bar boundaries (e.g., live freshness checks, mid-bar signal evaluation) MUST explicitly opt out of throttling or trigger a force flush. Throttled actors MUST document this contract in their docstring.

#### Scenario: Mid-bar read returns stale value

- GIVEN a throttled actor and a mid-bar registry read
- WHEN a new consumer reads `bar_stats_5m_avg_volume` between 5m boundaries
- THEN the value is from the last force-flush, not from the current tick

#### Scenario: Consumer forces flush

- GIVEN a consumer that needs up-to-date mid-bar values
- WHEN the consumer calls `actor.force_flush()` or passes `_throttle_registry_writes=False`
- THEN all registry keys are published immediately

### Requirement: Test Adaptation

Existing parity tests that assert registry values after every tick MUST either pass `_throttle_registry_writes=False` to actors or assert only at bar boundaries.

#### Scenario: Parity test with unthrottled actors

- GIVEN `test_ohlcv_parity.py::test_synthetic_byte_exact`
- WHEN actors are instantiated with `_throttle_registry_writes=False`
- THEN all 30 keys are published per tick and tick-by-tick assertions pass unchanged

#### Scenario: Parity test at bar boundaries

- GIVEN a parity test that asserts registry values
- WHEN actors are instantiated with `_throttle_registry_writes=True`
- THEN assertions MUST be evaluated only at bar boundaries (not mid-bar)