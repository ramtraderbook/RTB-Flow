# Spec: Intrabar Footprint Publication

## Purpose

Make live footprint values available to Nautilus YAML evaluation before bar close while preserving deterministic backtest/live fidelity.

## Requirements

### Requirement: Intrabar Scalar Publication

`FootprintActor` SHALL publish `footprint_vpoc_live_{tf}` and `footprint_poc_delta_live_{tf}` for each canonical timeframe (`5m`, `15m`, `1h`, `4h`, `1D`) from `on_trade_tick()`.

#### Scenario: live VPOC updates before bar close

- **GIVEN** an active 5m footprint period with at least 5 price bins
- **WHEN** a trade tick arrives and the sim-time publish throttle allows publication
- **THEN** `RegistryAdapter` contains `footprint_vpoc_live_5m` and `footprint_poc_delta_live_5m` before any `on_bar()` call

### Requirement: Rich Live Profile Scope

`FootprintActor` SHOULD publish the existing `footprint_live_*_{tf}` profile family intrabar only for `1h`, `4h`, and `1D`. It SHALL NOT publish rich live profiles for `5m` or `15m` on every tick by default.

#### Scenario: rich live profile only for high timeframes

- **GIVEN** a throttled intrabar publish event
- **WHEN** live profile keys are published
- **THEN** `footprint_live_profile_1h`, `footprint_live_profile_4h`, and `footprint_live_profile_1D` may exist
- **AND** `footprint_live_profile_5m` and `footprint_live_profile_15m` are not published by this intrabar path

### Requirement: Sim-Time Throttle

Intrabar publication SHALL be throttled using tick sim-time (`tick.ts_event // 1_000_000`) only. The default throttle interval SHALL be `1000 ms`.

#### Scenario: throttle suppresses duplicate publishes

- **GIVEN** `FOOTPRINT_LIVE_PUBLISH_THROTTLE_MS = 1000`
- **WHEN** two ticks arrive 500 ms apart
- **THEN** only the first eligible tick publishes live footprint keys

#### Scenario: throttle allows later publish

- **GIVEN** a previous intrabar publish at timestamp T
- **WHEN** a later tick arrives at T + 1000 ms
- **THEN** live footprint keys publish again

### Requirement: Closed-Bar Contract Preservation

Existing closed-bar keys (`footprint_vpoc_{tf}`, `footprint_vah_{tf}`, `footprint_val_{tf}`, `footprint_single_prints_{tf}`, etc.) SHALL continue to publish only on `on_bar()` and SHALL retain current behavior. The intrabar value area path SHALL use distinct `*_live_{tf}` keys and SHALL NOT publish the closed-bar keys.

#### Scenario: closed value-area keys not published by intrabar tick

- **GIVEN** only `on_trade_tick()` has been called
- **WHEN** the registry is inspected
- **THEN** `footprint_vpoc_5m`, `footprint_vah_5m`, and `footprint_val_5m` are not created by the intrabar path

### Requirement: Fidelity / No Wall-Clock

The implementation SHALL NOT introduce `time.time()`, `time.monotonic()`, `datetime.now()`, or other wall-clock fallback in indicator/backtest decision paths.

#### Scenario: existing wall-clock gate passes

- **WHEN** `test_no_wall_clock_backtest_paths.py` runs
- **THEN** no new violation is reported for `footprint_actor.py` or `footprint.py`

### Requirement: Intrabar Value Area & Node Publication

`FootprintActor` SHALL publish the following live keys for each canonical timeframe (`5m`, `15m`, `1h`, `4h`, `1D`) from `on_trade_tick()`:

- `footprint_vah_live_{tf}`
- `footprint_val_live_{tf}`
- `footprint_single_prints_live_{tf}`
- `footprint_high_vol_nodes_live_{tf}`
- `footprint_low_vol_nodes_live_{tf}`

Values SHALL be computed by reusing `FootprintCalculator._build_profile()` on the active bar so the intrabar value equals the value `close_period()` would produce for the same footprint state.

All live scalar keys (`footprint_vpoc_live_{tf}`, `footprint_poc_delta_live_{tf}`, VAH/VAL, nodes) SHALL be derived from a **single** `_build_profile()` call per timeframe via `get_live_scalars(tf)`. This guarantees the invariant `val <= vpoc <= vah` on the published live keys and makes `footprint_vpoc_live_{tf}` byte-identical to the closed `footprint_vpoc_{tf}` (both from `_build_profile`), which a separate insertion-order VPOC computation could violate on volume ties.

#### Scenario: live VPOC stays inside the value area on a volume tie

- **GIVEN** two active price bins tied for maximum volume
- **WHEN** `get_live_scalars(tf)` is read
- **THEN** `footprint_val_live_{tf} <= footprint_vpoc_live_{tf} <= footprint_vah_live_{tf}`

#### Scenario: live value area updates before bar close

- **GIVEN** an active 5m footprint period with at least 5 price bins
- **WHEN** a trade tick arrives and the sim-time publish throttle allows publication
- **THEN** `RegistryAdapter` contains `footprint_vah_live_5m` and `footprint_val_live_5m` before any `on_bar()` call

#### Scenario: intrabar value equals close value

- **GIVEN** a footprint state produced by a fixed sequence of trades
- **WHEN** `get_live_scalars(tf)` is read intrabar
- **AND** `close_period(tf)` then `get_all_indicators(tf)` is read for the same state
- **THEN** `footprint_vah_live_{tf}` equals `footprint_vah_{tf}` and `footprint_val_live_{tf}` equals `footprint_val_{tf}`

### Requirement: Value Area Warmup Guard

When the active bar has fewer than 5 price bins, `get_live_scalars(tf)` SHALL return `0.0` for VAH/VAL and empty lists for node keys, matching the young-bar warmup contract.

#### Scenario: young bar publishes neutral value area

- **GIVEN** an active period with fewer than 5 price bins
- **WHEN** the intrabar publish path runs
- **THEN** `footprint_vah_live_5m` and `footprint_val_live_5m` are `0.0`
- **AND** `footprint_single_prints_live_5m` is an empty list

## Non-Goals

- No formula changes.
- No DOM/Depth interpretation.
- No strategy promotion or PnL validation.
