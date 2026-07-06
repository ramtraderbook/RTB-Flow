# Spec: Intrabar Footprint Publication

## Purpose

Make live footprint values available to Nautilus YAML evaluation before bar close while preserving deterministic backtest/live fidelity.

## Requirements

### R1 — Intrabar Scalar Publication

`FootprintActor` SHALL publish `footprint_vpoc_live_{tf}` and `footprint_poc_delta_live_{tf}` for each canonical timeframe (`5m`, `15m`, `1h`, `4h`, `1D`) from `on_trade_tick()`.

#### Scenario: live VPOC updates before bar close

- **GIVEN** an active 5m footprint period with at least 5 price bins
- **WHEN** a trade tick arrives and the sim-time publish throttle allows publication
- **THEN** `RegistryAdapter` contains `footprint_vpoc_live_5m` and `footprint_poc_delta_live_5m` before any `on_bar()` call

### R2 — Rich Live Profile Scope

`FootprintActor` SHOULD publish the existing `footprint_live_*_{tf}` profile family intrabar only for `1h`, `4h`, and `1D`. It SHALL NOT publish rich live profiles for `5m` or `15m` on every tick by default.

#### Scenario: rich live profile only for high timeframes

- **GIVEN** a throttled intrabar publish event
- **WHEN** live profile keys are published
- **THEN** `footprint_live_profile_1h`, `footprint_live_profile_4h`, and `footprint_live_profile_1D` may exist
- **AND** `footprint_live_profile_5m` and `footprint_live_profile_15m` are not published by this intrabar path

### R3 — Sim-Time Throttle

Intrabar publication SHALL be throttled using tick sim-time (`tick.ts_event // 1_000_000`) only. The default throttle interval SHALL be `1000 ms`.

#### Scenario: throttle suppresses duplicate publishes

- **GIVEN** `FOOTPRINT_LIVE_PUBLISH_THROTTLE_MS = 1000`
- **WHEN** two ticks arrive 500 ms apart
- **THEN** only the first eligible tick publishes live footprint keys

#### Scenario: throttle allows later publish

- **GIVEN** a previous intrabar publish at timestamp T
- **WHEN** a later tick arrives at T + 1000 ms
- **THEN** live footprint keys publish again

### R4 — Closed-Bar Contract Preservation

Existing closed-bar keys (`footprint_vpoc_{tf}`, `footprint_profile_{tf}`, etc.) SHALL continue to publish only on `on_bar()` and SHALL retain current behavior.

#### Scenario: closed keys not published by intrabar tick

- **GIVEN** only `on_trade_tick()` has been called
- **WHEN** the registry is inspected
- **THEN** `footprint_vpoc_5m` is not created by the intrabar path

### R5 — Fidelity / No Wall-Clock

The implementation SHALL NOT introduce `time.time()`, `time.monotonic()`, `datetime.now()`, or other wall-clock fallback in indicator/backtest decision paths.

#### Scenario: existing wall-clock gate passes

- **WHEN** `test_no_wall_clock_backtest_paths.py` runs
- **THEN** no new violation is reported for `footprint_actor.py` or `footprint.py`

## Non-Goals

- No formula changes.
- No DOM/Depth interpretation.
- No strategy promotion or PnL validation.
