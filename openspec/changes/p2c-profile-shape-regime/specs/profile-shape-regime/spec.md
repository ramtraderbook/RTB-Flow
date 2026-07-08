# Profile Shape Regime Specification

## Purpose

Classify the SHAPE of the Volume Profile histogram (accumulation/distribution/balance/double
distribution) for trade timeframes, and derive a directional-context bias from that shape. This is
a screening-tier structural-context signal on top of the existing Volume Profile module (VPOC/VAH/
VAL, HVN/LVN) — not a standalone directional thesis trigger.

## Requirements

### Requirement: Trade-TF-only publication

The system MUST publish `profile_shape_{tf}` and `profile_bias_{tf}` ONLY for trade timeframes
`4h`, `1D`, `1W`. The system MUST NOT publish these keys for kline-only timeframes (`1M`, `6M`,
`1Y`).

#### Scenario: Trade TF publishes both keys

- GIVEN a warmed-up volume profile for `4h`
- WHEN `get_indicators()` is called
- THEN the result includes `profile_shape_4h` and `profile_bias_4h` with non-None values

#### Scenario: Kline-only TF has no shape keys

- GIVEN the indicator registry after a full evaluation cycle
- WHEN inspecting keys for timeframe `1M`
- THEN no `profile_shape_1M` or `profile_bias_1M` key is present

### Requirement: Shape taxonomy from vertical volume distribution

The system MUST classify `profile_shape_{tf}` as one of `P_SHAPE`, `B_SHAPE`, `D_SHAPE`,
`DOUBLE_DISTRIBUTION`, or `None`, based on where the VPOC sits within the profile's price range,
measured as `vpoc_position = (vpoc_price - min_price) / (max_price - min_price)` in `[0, 1]` with
documented upper/lower thresholds (default `0.65` / `0.35`).

- `P_SHAPE`: VPOC concentrated in the UPPER portion of the range (thin below, thick above — the
  "P" letter's bulge is at the top; short-covering rally).
- `B_SHAPE`: VPOC concentrated in the LOWER portion of the range (thick below, thin above — the
  "b" letter's bulge is at the bottom; long-liquidation).
- `D_SHAPE`: VPOC concentrated in the MIDDLE, roughly balanced around the center.
- `DOUBLE_DISTRIBUTION`: two separated high-volume clusters with a low-volume valley between them,
  overriding the single-mode classification above when detected.

#### Scenario: Upper-concentrated volume classifies as P_SHAPE

- GIVEN a $10-bucketed volume histogram where the VPOC sits in the UPPER portion of the profile's
  price range (`vpoc_position >= 0.65`)
- WHEN the shape classifier runs
- THEN `profile_shape_{tf}` is `P_SHAPE`

#### Scenario: Lower-concentrated volume classifies as B_SHAPE

- GIVEN a $10-bucketed volume histogram where the VPOC sits in the LOWER portion of the profile's
  price range (`vpoc_position <= 0.35`)
- WHEN the shape classifier runs
- THEN `profile_shape_{tf}` is `B_SHAPE`

#### Scenario: Centered VPOC classifies as D_SHAPE

- GIVEN a $10-bucketed volume histogram whose VPOC sits near the midpoint of the price range
  (`0.35 < vpoc_position < 0.65`) without a secondary high-volume cluster
- WHEN the shape classifier runs
- THEN `profile_shape_{tf}` is `D_SHAPE`

#### Scenario: Two separated peaks classify as DOUBLE_DISTRIBUTION

- GIVEN a $10-bucketed volume histogram with two high-volume clusters separated by a low-volume
  valley of at least the documented minimum bin separation
- WHEN the shape classifier runs
- THEN `profile_shape_{tf}` is `DOUBLE_DISTRIBUTION`, taking precedence over any single-mode result

### Requirement: Bias is a deterministic pure function of shape

The system MUST derive `profile_bias_{tf}` deterministically from `profile_shape_{tf}` using this
fixed mapping, with no independent inputs:

| `profile_shape_{tf}` | `profile_bias_{tf}` |
|---|---|
| `P_SHAPE` | `LONG` |
| `B_SHAPE` | `SHORT` |
| `D_SHAPE` | `NEUTRAL` |
| `DOUBLE_DISTRIBUTION` | `NEUTRAL` |
| `None` | `None` |

#### Scenario: Bias mirrors shape via the fixed mapping

- GIVEN `profile_shape_4h` resolves to `B_SHAPE`
- WHEN `profile_bias_4h` is computed
- THEN `profile_bias_4h` is `SHORT`

### Requirement: Warmup and thin-profile safety

The system MUST publish `None` for BOTH `profile_shape_{tf}` and `profile_bias_{tf}` when the
underlying volume profile is empty, still warming up, or has too few populated buckets to support a
shape classification. The system MUST NEVER default to a specific shape or a directional bias in
this case.

#### Scenario: Warmup profile yields None on both keys

- GIVEN a volume profile for `1D` that has not yet accumulated enough bars to populate its
  histogram
- WHEN `get_indicators()` is called
- THEN `profile_shape_1D` is `None` AND `profile_bias_1D` is `None`

#### Scenario: Too-few-buckets profile yields None, not a bogus shape

- GIVEN a volume profile histogram with fewer populated $10 buckets than the documented minimum
  required for classification
- WHEN the shape classifier runs
- THEN `profile_shape_{tf}` is `None` AND `profile_bias_{tf}` is `None`

### Requirement: Pure function over existing histogram, no new data source

The system MUST implement shape classification as a pure function over the already-computed $10
volume-bucketed profile and its VPOC (reusing the existing histogram-building scaffolding). The
system MUST NOT introduce any new data source, subscription, or aggregation path to support shape
classification.

#### Scenario: Classifier consumes existing histogram only

- GIVEN the existing `$10`-bucketed volume profile dict already computed for a trade TF
- WHEN `_classify_shape(profile, vpoc_price)` is invoked
- THEN it returns a shape using only that dict and VPOC, without querying trades, klines, or any
  other indicator state

### Requirement: Cross-engine parity

The system MUST publish byte-identical `profile_shape_{tf}` and `profile_bias_{tf}` values from
both the Legacy engine (`backend/indicators/general/volume_profile.py`) and the Nautilus engine
(`backend_nautilus/indicators/general/volume_profile.py`) given identical input trade streams.

#### Scenario: Same trade stream yields same classification in both engines

- GIVEN an identical sequence of trades replayed independently through both engines
- WHEN each engine computes `profile_shape_4h` / `profile_bias_4h`
- THEN both engines report the same values for every trade TF at every comparison point

### Requirement: Sim-time determinism

The system MUST compute shape classification using only sim-time-driven indicator state (the
existing volume profile accumulation), with no wall-clock reads, so that repeated backtest runs on
identical data produce bit-exact `profile_shape_{tf}` / `profile_bias_{tf}` sequences.

#### Scenario: Repeated backtest run is bit-exact

- GIVEN the same strategy, data range, and config run twice
- WHEN `profile_shape_{tf}` / `profile_bias_{tf}` are compared across both runs
- THEN every published value at every timestamp is identical
