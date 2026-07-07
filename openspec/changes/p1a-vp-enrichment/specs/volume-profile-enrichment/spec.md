# Volume Profile Enrichment Specification

## Purpose

Four derived indicator keys built purely from data the existing Volume
Profile calculator (`volume_profile.py`) already computes per timeframe:
distance-to-VPOC, distance-to-VAH, nearest High-Volume Node, and nearest
Low-Volume Node. Published for all 6 TFs Volume Profile already emits
(`4h`, `1D`, `1W` trade-based; `1M`, `6M`, `1Y` kline-based), identically in
both engines (Legacy `backend/` and Nautilus `backend_nautilus/`). This is a
NEW capability — full spec, no prior behavior to modify.

## Requirements

### Requirement: Price-vs-VPOC Distance

The system MUST publish `price_vs_vpoc_{tf}_pct` as
`(price - vpoc) / vpoc * 100` for each TF where the Volume Profile for that
TF is available (`if vp:` guard truthy), using the current close/last price
and the TF's computed VPOC.

#### Scenario: Price above VPOC

- GIVEN a valid Volume Profile for TF `4h` with `vpoc = 50000` and current
  price `50500`
- WHEN indicators are computed
- THEN `price_vs_vpoc_4h_pct` equals `+1.0`

#### Scenario: Price below VPOC

- GIVEN a valid Volume Profile for TF `4h` with `vpoc = 50000` and current
  price `49500`
- WHEN indicators are computed
- THEN `price_vs_vpoc_4h_pct` equals `-1.0`

#### Scenario: VPOC unavailable (warmup)

- GIVEN the Volume Profile for TF `1D` has not accumulated enough data to
  produce a profile (`vp` is falsy/absent)
- WHEN indicators are computed
- THEN `price_vs_vpoc_1D_pct` is `None` (or key absent)
- AND the key is never `0.0`

### Requirement: Price-vs-VAH Distance

The system MUST publish `price_vs_vah_{tf}_pct` as
`(price - vah) / vah * 100` for each TF where the Volume Profile for that TF
is available, mirroring the VPOC distance semantics.

#### Scenario: Price above VAH

- GIVEN a valid Volume Profile for TF `1W` with `vah = 52000` and current
  price `53040`
- WHEN indicators are computed
- THEN `price_vs_vah_1W_pct` equals `+2.0`

#### Scenario: Price below VAH

- GIVEN a valid Volume Profile for TF `1W` with `vah = 52000` and current
  price `50960`
- WHEN indicators are computed
- THEN `price_vs_vah_1W_pct` equals `-2.0`

#### Scenario: VAH unavailable (warmup)

- GIVEN the Volume Profile for TF `6M` has not accumulated enough data
  (`vp` falsy/absent)
- WHEN indicators are computed
- THEN `price_vs_vah_6M_pct` is `None` (or key absent), never `0.0`

### Requirement: Nearest High-Volume Node

The system MUST publish `hvn_nearest_{tf}` as the price level of the local
maximum in the TF's `$10`-bucketed volume-by-price histogram that is
nearest to the current price, restricted to local maxima whose volume
exceeds a minimum-relative-volume floor (a fraction of the histogram's peak
or total volume, fixed at design time) — a local maximum below that floor
MUST NOT qualify as an HVN.

#### Scenario: Clear volume peak

- GIVEN a bucketed histogram for TF `4h` with a distinct local maximum at
  price level `50200` exceeding the min-volume floor, nearer to current
  price than any other qualifying local maximum
- WHEN indicators are computed
- THEN `hvn_nearest_4h` equals `50200`

#### Scenario: Flat or empty profile

- GIVEN a bucketed histogram for TF `1M` that is flat (uniform volume
  across buckets) or has too few buckets to form a local maximum, or no
  local maximum clears the min-volume floor
- WHEN indicators are computed
- THEN `hvn_nearest_1M` is `None`, never a sentinel or arbitrary bucket price

#### Scenario: Profile unavailable (warmup)

- GIVEN the Volume Profile for TF `1Y` has not accumulated enough data
- WHEN indicators are computed
- THEN `hvn_nearest_1Y` is `None` (or key absent)

### Requirement: Nearest Low-Volume Node

The system MUST publish `lvn_nearest_{tf}` as the price level of the local
minimum (volume gap) in the TF's bucketed histogram nearest to the current
price, gated the same way as HVN: a candidate local minimum only qualifies
as an LVN if the volume drop is meaningful relative to its neighboring
bucket(s) (the exact gate is a design-time decision), so a flat profile
never yields spurious LVNs.

#### Scenario: Clear volume trough

- GIVEN a bucketed histogram for TF `1D` with a distinct local minimum
  (gap) at price level `49800` clearing the min-gap threshold, nearer to
  current price than any other qualifying local minimum
- WHEN indicators are computed
- THEN `lvn_nearest_1D` equals `49800`

#### Scenario: Flat or empty profile

- GIVEN a bucketed histogram for TF `6M` that is flat or has no bucket-pair
  drop clearing the min-gap threshold
- WHEN indicators are computed
- THEN `lvn_nearest_6M` is `None`, never a sentinel or arbitrary bucket price

#### Scenario: Profile unavailable (warmup)

- GIVEN the Volume Profile for TF `1W` has not accumulated enough data
- WHEN indicators are computed
- THEN `lvn_nearest_1W` is `None` (or key absent)

### Requirement: Warmup Contract — None, Never 0.0 or Sentinel

For all four keys, the system MUST return `None` (or omit the key) whenever
the underlying Volume Profile for that TF is unavailable or has produced no
qualifying value, and MUST NOT return `0.0` or any other numeric sentinel.
This is a hard prohibition of the pre-existing VWAP-band `0.0`-on-warmup
pattern.

#### Scenario: No profile yet during warmup

- GIVEN a fresh process/backtest start where no TF has accumulated a
  Volume Profile yet
- WHEN indicators are computed on the first cycle
- THEN all four keys for every TF are `None` (or absent)
- AND none of them are `0.0`

### Requirement: Sim-Time Only

Any logic added to compute or gate these four keys (including local-extrema
detection) MUST derive exclusively from sim-time (the same trade/kline
timestamp stream already driving `volume_profile.py`) and MUST NOT read
wall-clock time (`time.time()`, `datetime.now()`, `time.monotonic()`).

#### Scenario: Backtest determinism preserved

- GIVEN two identical backtest runs (same code, same data, same config)
- WHEN the new keys are computed across both runs
- THEN their values are bit-exact identical between runs

### Requirement: Cross-Engine Key Parity

Both `backend/indicators/general/volume_profile.py` (Legacy) and
`backend_nautilus/indicators/general/volume_profile.py` (Nautilus) MUST
publish the four keys with identical flat key names, identical semantics,
and identical warmup behavior for all 6 TFs, verified by the cross-engine
parity test.

#### Scenario: Parity test covers new keys

- GIVEN the same input data replayed through both engines
- WHEN the cross-engine parity test runs with the 4 new keys added to
  `_CORE_KEYS`
- THEN both engines produce matching values (or both `None`) for every
  new key across all 6 TFs
