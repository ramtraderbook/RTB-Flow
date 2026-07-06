# Spec Delta: Intrabar Footprint Value Area Publication

## Purpose

Extend intrabar footprint publication to the value area and volume nodes while
preserving deterministic backtest/live fidelity and the existing closed-bar
contract.

## ADDED Requirements

### R6 — Intrabar Value Area & Node Publication

`FootprintActor` SHALL publish the following live keys for each canonical
timeframe (`5m`, `15m`, `1h`, `4h`, `1D`) from `on_trade_tick()`:

- `footprint_vah_live_{tf}`
- `footprint_val_live_{tf}`
- `footprint_single_prints_live_{tf}`
- `footprint_high_vol_nodes_live_{tf}`
- `footprint_low_vol_nodes_live_{tf}`

Values SHALL be computed by reusing `FootprintCalculator._build_profile()` on the
active bar so the intrabar value equals the value `close_period()` would produce
for the same footprint state.

All live scalar keys (`footprint_vpoc_live_{tf}`, `footprint_poc_delta_live_{tf}`,
VAH/VAL, nodes) SHALL be derived from a **single** `_build_profile()` call per
timeframe (`get_live_scalars`). This guarantees the invariant
`val <= vpoc <= vah` on the published live keys and makes `footprint_vpoc_live_{tf}`
byte-identical to the closed `footprint_vpoc_{tf}` (both from `_build_profile`),
which a separate insertion-order VPOC computation could violate on volume ties.

#### Scenario: live VPOC stays inside the value area on a volume tie

- **GIVEN** two active price bins tied for maximum volume
- **WHEN** `get_live_scalars(tf)` is read
- **THEN** `footprint_val_live_{tf} <= footprint_vpoc_live_{tf} <= footprint_vah_live_{tf}`

#### Scenario: live value area updates before bar close

- **GIVEN** an active 5m footprint period with at least 5 price bins
- **WHEN** a trade tick arrives and the sim-time publish throttle allows publication
- **THEN** `RegistryAdapter` contains `footprint_vah_live_5m` and
  `footprint_val_live_5m` before any `on_bar()` call

#### Scenario: intrabar value equals close value

- **GIVEN** a footprint state produced by a fixed sequence of trades
- **WHEN** `get_current_value_area(tf)` is read intrabar
- **AND** `close_period(tf)` then `get_all_indicators(tf)` is read for the same state
- **THEN** `footprint_vah_live_{tf}` equals `footprint_vah_{tf}` and
  `footprint_val_live_{tf}` equals `footprint_val_{tf}`

### R7 — Value Area Warmup Guard

When the active bar has fewer than 5 price bins, `get_current_value_area(tf)`
SHALL return `0.0` for VAH/VAL and empty lists for node keys, matching the
`get_current_vpoc()` warmup contract.

#### Scenario: young bar publishes neutral value area

- **GIVEN** an active period with fewer than 5 price bins
- **WHEN** the intrabar publish path runs
- **THEN** `footprint_vah_live_5m` and `footprint_val_live_5m` are `0.0`
- **AND** `footprint_single_prints_live_5m` is an empty list

## MODIFIED Requirements

### R4 — Closed-Bar Contract Preservation

Existing closed-bar keys (`footprint_vpoc_{tf}`, `footprint_vah_{tf}`,
`footprint_val_{tf}`, `footprint_single_prints_{tf}`, etc.) SHALL continue to
publish only on `on_bar()` and SHALL retain current behavior. The intrabar value
area path SHALL use distinct `*_live_{tf}` keys and SHALL NOT publish the
closed-bar keys.

#### Scenario: closed value-area keys not published by intrabar tick

- **GIVEN** only `on_trade_tick()` has been called
- **WHEN** the registry is inspected
- **THEN** `footprint_vah_5m` and `footprint_val_5m` are not created by the intrabar path
