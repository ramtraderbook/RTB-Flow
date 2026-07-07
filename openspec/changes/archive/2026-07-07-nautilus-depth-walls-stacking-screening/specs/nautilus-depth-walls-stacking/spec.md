# Nautilus Depth WALLS + STACKING Screening Specification

## Purpose

Define what MUST be true after porting the legacy WALLS (`backend/indicators/depth/walls.py`) and
STACKING (`backend/indicators/depth/stacking.py`) Módulo 3.2 detectors onto the canonical Nautilus
`BucketedDepthSnapshot` pipeline established by the DOM slice (`nautilus-depth-indicators-screening`).
Delivery is ONE change split into TWO chained PRs by architectural shape: PR1 = WALLS (stateless
extension of the existing `DepthSnapshotActor` pattern), PR2 = STACKING (new stateful
`BucketDeltaTracker`). This spec is scoped to bucket-granular data already available in the
canonical Nautilus pipeline — no new subscriptions, no new recorder, no promotion path.

## ADDED Requirements

### Requirement: Walls Detector Port (PR1)

The system MUST extend the `DepthSnapshotActor` pattern (persistent-instance-attrs, no
previous-snapshot comparison required) to compute and publish all 13 legacy WALLS registry keys
from `BucketedDepthSnapshot` data: `bid_walls`, `ask_walls`, `bid_wall_count`, `ask_wall_count`,
`bid_wall_near_price`, `ask_wall_near_price`, `nearest_bid_wall`, `nearest_ask_wall`,
`wall_dominant`, `thick_wall_bid`, `thick_wall_ask`, `wall_total_bid_qty`, `wall_total_ask_qty`.
Wall price fields resolve to bucket-floor price, not exact raw-price, and wall membership/threshold
are derived from the current snapshot alone — no new subscription and no cross-snapshot state are
required for this detector.

#### Scenario: Strategy YAML references a walls key in Cribado

- GIVEN a strategy YAML condition referencing `bid_wall_count` or `nearest_ask_wall`
- WHEN the strategy is evaluated in Cribado (Nautilus cache mode) over a window with bucketed depth data
- THEN the walls actor publishes a real (non-None) value for every one of the 13 walls keys
- AND wall price fields resolve to the bucket-floor price of their containing $100 bucket

#### Scenario: Thick wall detection uses bucket-consecutive semantics

- GIVEN a run of 3+ consecutive $100 buckets each above the adaptive wall threshold
- WHEN `thick_wall_bid` or `thick_wall_ask` is evaluated
- THEN the actor flags the thick-wall condition based on consecutive BUCKETS, not consecutive raw
  price ticks
- AND this bucket-granularity caveat is documented alongside the key (see Docs requirement)

#### Scenario: No new subscription introduced for walls

- GIVEN the walls actor implementation
- WHEN its Nautilus subscriptions are inspected
- THEN it subscribes ONLY to `BucketedDepthSnapshot` via `subscribe_data`/`on_data`
- AND it does NOT subscribe to `TradeTick` or any other data type

### Requirement: Stacking Detector Port (PR2)

The system MUST introduce a lightweight, stateful `BucketDeltaTracker` (prev/curr per-bucket qty
dict, `qty_delta > 0` classification, no trade buffer, no `BookChange` dataclass, no
EXECUTION/PULLING classification) that computes and publishes 11 of the 14 legacy STACKING
registry keys with real (non-None) values from consecutive `BucketedDepthSnapshot`s:
`stacking_bid_volume_5m`, `stacking_ask_volume_5m`, `stacking_bid_count_5m`,
`stacking_ask_count_5m`, `stacking_dominant`, `stacking_significant_last`, `stacking_near_price`,
`stacking_zones`, `stacking_direction_signal`, `sat_on_bid`, `sat_on_offer`. The remaining 3 keys
(`refreshing_levels`, `refreshing_active`, `refreshing_side`) MUST publish `None` and MUST NOT be
degraded silently.

#### Scenario: Strategy YAML references a recoverable stacking key

- GIVEN a strategy YAML condition referencing `stacking_dominant` or `stacking_zones`
- WHEN the strategy is evaluated in Cribado over a window with bucketed depth data
- THEN the stacking actor publishes a real (non-None) value for each of the 11 recoverable keys

#### Scenario: refreshing_* keys degrade to None with a coverage warning

- GIVEN a strategy YAML condition referencing `refreshing_levels`, `refreshing_active`, or
  `refreshing_side`
- WHEN the strategy is evaluated in Cribado
- THEN the actor publishes `None` for that key, not a phantom or interpolated value
- AND a one-time coverage warning is logged the first time any of the 3 keys is read as None,
  matching the DOM slice's `_UNRECOVERABLE_KEYS` idiom

#### Scenario: No TradeTick subscription added for refreshing_* keys

- GIVEN the temptation to recover `refreshing_*` via EXECUTION-event correlation
- WHEN the stacking actor's Nautilus subscriptions are inspected
- THEN it subscribes ONLY to `BucketedDepthSnapshot`
- AND it does NOT subscribe to `TradeTick` — recovering these 3 keys is explicitly out of scope for
  this change and is not silently smuggled in via a new subscription

### Requirement: Adaptive Z-Score-MAD Threshold Model

Both walls (wall membership) and stacking (`stacking_significant_last`) MUST derive their
thresholds from the adaptive z-score-MAD model
(`sigma_eq = 1.4826 × MAD`, computed per distance-band) already validated by the live Passive
Levels panel (`docs/DOM_PANEL.md`). Neither detector MAY use the legacy static constants
(`WALL_THRESHOLD_ABS=5.0`, avg+2σ over raw levels; `STACKING_SIGNIFICANT_BTC=0.5`) verbatim against
bucket-aggregated populations.

#### Scenario: Threshold adapts to bucket population instead of raw-level constants

- GIVEN a bucketed snapshot where per-bucket qty sums have a materially different mean/std shape
  than the legacy raw per-price population
- WHEN the walls or stacking threshold is computed for that snapshot
- THEN the threshold is derived from the per-band z-score-MAD model over the CURRENT bucket
  population
- AND the threshold does NOT collapse to a value that trivially flags all buckets, or none, as a
  degenerate result of reusing the legacy static constant against a bucket-scale population

#### Scenario: Threshold model is not a verbatim legacy port

- GIVEN the walls or stacking threshold implementation
- WHEN its source is inspected
- THEN it does not reference `WALL_THRESHOLD_ABS` or `STACKING_SIGNIFICANT_BTC` as the active
  threshold constant
- AND it references the per-band MAD-derived `sigma_eq` calculation

### Requirement: Structural Parity on Real Data (Hard-Blocking)

Walls and stacking outputs MUST be validated against the legacy `WallDetector`/`StackingDetector`
on the SAME real bucketed parquet window, using real-data fixtures only. Synthetic-only fixtures
MUST be rejected as insufficient evidence. A structural mismatch on any recoverable key, or a
non-None value on any of the 3 stacking `refreshing_*` keys, MUST hard-fail the gate.

#### Scenario: Walls parity on real fixture window

- GIVEN a real bucketed depth parquet fixture covering a known window
- WHEN the Nautilus walls actor output is compared to the legacy `WallDetector` output over the same
  window
- THEN all 13 recoverable walls keys match structurally (accounting for bucket-floor vs exact-price
  granularity)
- AND any structural mismatch fails the parity test

#### Scenario: Stacking parity on real fixture window

- GIVEN the same real bucketed depth parquet fixture
- WHEN the Nautilus stacking actor output is compared to the legacy `StackingDetector` output over
  the same window
- THEN all 11 recoverable stacking keys match structurally
- AND all 3 `refreshing_*` keys are asserted `None` with the coverage warning fired
- AND any non-None value on a `refreshing_*` key fails the parity test

#### Scenario: Synthetic-only fixture is rejected

- GIVEN a proposed parity test that uses only synthetic/generated depth data (no real recorded
  parquet source)
- WHEN the test suite is reviewed
- THEN it is rejected as insufficient — the parity gate requires real recorded bucketed depth data,
  mirroring the DOM slice's real-data-fixtures-only precedent

### Requirement: Determinism

The walls actor and the stacking actor MUST produce byte-identical registry publications when
run twice with identical inputs (same strategy, same date range, same cache/replay artifacts),
including `None` values on the 3 unrecoverable stacking keys. The stateful `BucketDeltaTracker`
MUST key all cross-snapshot windowing and eviction on sim-time (`data.ts_event`), never wall-clock
(`time.monotonic()`/`datetime.now()`).

#### Scenario: Repeated walls run is byte-identical

- GIVEN the same date range and unmodified bucketed depth data
- WHEN the walls actor is run twice consecutively over that range
- THEN every published walls key value is byte-identical between run 1 and run 2

#### Scenario: Repeated stacking run is byte-identical including tracker state

- GIVEN the same date range and unmodified bucketed depth data
- WHEN the stacking actor (with its `BucketDeltaTracker`) is run twice consecutively over that range
- THEN every published stacking key value, including the 3 `None` keys, is byte-identical between
  run 1 and run 2
- AND the 5-minute zone window's eviction boundaries are identical between both runs

#### Scenario: BucketDeltaTracker windowing uses sim-time only

- GIVEN the `BucketDeltaTracker` implementation
- WHEN its windowing/eviction logic is inspected
- THEN all time comparisons use `data.ts_event` (sim-time)
- AND no call to `time.monotonic()` or `datetime.now()` exists in the tracker's decision path

### Requirement: Additive/Gated Actor Planning, SCREENING-Only Trust Tier

The walls and stacking actors MUST be additive and gated on their keys being referenced by a
strategy YAML — the canonical actor plan for non-depth-referencing strategies MUST remain
unaffected. Both actors MUST carry SCREENING trust-tier metadata. Neither actor establishes or
implies a promotion path to VALIDATED/paper/testnet/real; that remains blocked on the same P1.3
book-aware-fills gap inherited from the DOM slice.

#### Scenario: Non-depth strategy plan is unaffected

- GIVEN a strategy YAML that references no walls or stacking keys
- WHEN the canonical actor plan is built for that strategy
- THEN neither the walls actor nor the stacking actor is added to the plan
- AND the plan's actor set and evaluation cost are unchanged from before this change

#### Scenario: Depth-referencing strategy gates in the relevant actor(s)

- GIVEN a strategy YAML that references at least one walls key and a separate strategy YAML that
  references at least one stacking key
- WHEN each strategy's canonical actor plan is built
- THEN the walls actor is present only for the walls-referencing strategy
- AND the stacking actor is present only for the stacking-referencing strategy

#### Scenario: SCREENING trust tier is asserted, no promotion path

- GIVEN a completed screening run referencing walls or stacking keys
- WHEN the run's metadata is inspected
- THEN `result_class` is `SCREENING` and `cache_source` reflects the Nautilus cache path
- AND no code path in this change emits or implies `VALIDATED`-grade conclusions for walls or
  stacking keys

### Requirement: Documentation Reflects SCREENING-Only Coverage

`docs/BACKTEST_INDICATOR_TIERS.md` MUST be updated to mark walls and stacking keys SCREENING-only,
explicitly list the 3 stacking keys that resolve to `None` (`refreshing_levels`, `refreshing_active`,
`refreshing_side`), and note the bucket-granular (not exact-price) caveat for wall/stacking price
fields.

#### Scenario: Docs enumerate the None-degraded stacking keys

- GIVEN `docs/BACKTEST_INDICATOR_TIERS.md` after this change
- WHEN the stacking section is read
- THEN `refreshing_levels`, `refreshing_active`, and `refreshing_side` are explicitly listed as
  resolving to `None` in backtest/Cribado, with the reason (no trade-volume correlation / EXECUTION
  detection)

#### Scenario: Docs note bucket-granular price caveat

- GIVEN `docs/BACKTEST_INDICATOR_TIERS.md` after this change
- WHEN the walls and stacking sections are read
- THEN both sections note that price-bearing fields resolve to the $100 bucket-floor price, not the
  exact raw price level, and reference the raw-L2 recorder as the future upgrade path for
  exact-price detection (out of scope for this change)

## Non-Goals

- No `TradeTick` subscription is added by either actor.
- No exact-price walls or stacking (bucket-granular only in this change).
- No promotion path to VALIDATED/paper/testnet/real for walls or stacking keys.
- The existing DOM actor, recorders, and catalog schema are not retired, altered, or extended by
  this change — purely additive.
