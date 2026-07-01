# Spec: OrderFlow AggTrade-Only Indicators (VPIN, Toxicity Gate, POI, Unfinished Auctions)

## Purpose

Define RFC 2119 requirements and Given/When/Then scenarios for four new aggTrades-only OrderFlow
indicator families in the canonical Nautilus engine. Extends the `orderflow-indicator-contracts`
capability with new public key contracts.

All requirements are scoped to `backend_nautilus/` (canonical engine). No legacy `backend/`
indicator implementation is in scope.

---

## §1 — VPIN Base Calculator

### Requirement: Volume-Synchronized Bucket Formation [MUST]

The VPIN calculator SHALL partition the aggTrade stream into sequential fixed-volume buckets
of exactly `V` BTC each. Each bucket's buy volume and sell volume SHALL be determined by
aggressor side: `is_buyer_maker == False` → buyer-aggressive; `is_buyer_maker == True` →
seller-aggressive. When a single trade crosses a bucket boundary, the trade's quantity SHALL
be split proportionally between the closing bucket and the opening bucket.

#### Constants

| Constant | Value | Rationale |
|----------|-------|-----------|
| `VPIN_BUCKET_VOLUME` (`V`) | `50.0` BTC | ≈ daily volume / 50 for BTCUSDT perpetuals; literature standard |
| `VPIN_ROLLING_WINDOW` (`N`) | `50` buckets | Standard VPIN literature rolling window |

#### Scenario: Bucket closes on exact volume boundary

- **GIVEN** `VPIN_BUCKET_VOLUME = 50.0`
- **WHEN** cumulative trade volume reaches exactly 50.0 BTC
- **THEN** the current bucket closes; its `buy_vol + sell_vol == 50.0`; a new bucket opens at 0.0

#### Scenario: Trade spans bucket boundary

- **GIVEN** an open bucket with 45.0 BTC accumulated and a new trade of 10.0 BTC arrives
- **WHEN** the trade is processed
- **THEN** 5.0 BTC fills the current bucket (closes it at exactly 50.0 BTC); the remaining
  5.0 BTC opens the next bucket; both partial quantities inherit the same aggressor side

#### Scenario: Cross-bar bucket carryover

- **GIVEN** an open bucket at 30.0 BTC when a 5m bar closes
- **WHEN** the bar close event fires
- **THEN** the bucket remains open with its 30.0 BTC preserved; bucket boundaries are
  independent of bar boundaries; the bucket closes only when volume reaches `V`

### Requirement: VPIN Value Computation [MUST]

The VPIN value SHALL be computed as the rolling mean of absolute imbalance over the last `N`
completed buckets:

```
VPIN = mean(|V_buy[i] − V_sell[i]| / V, for i in [−N, −1])
```

The result is a float in `[0.0, 1.0]` where 0.0 means perfectly balanced flow and 1.0 means
all flow is one-sided.

#### Scenario: Perfectly balanced flow

- **GIVEN** `N = 50` completed buckets each with `buy_vol == sell_vol == 25.0`
- **WHEN** VPIN is computed
- **THEN** `vpin_value == 0.0`

#### Scenario: Completely one-sided flow

- **GIVEN** `N = 50` completed buckets each with `buy_vol == 50.0, sell_vol == 0.0`
- **WHEN** VPIN is computed
- **THEN** `vpin_value == 1.0`

#### Scenario: Mixed realistic flow

- **GIVEN** 50 completed buckets with varying buy/sell ratios
- **WHEN** VPIN is computed
- **THEN** `0.0 < vpin_value < 1.0`; value equals the arithmetic mean of
  `|buy_vol - sell_vol| / V` across the window

### Requirement: VPIN Warmup — None Until Sufficient History [MUST]

The VPIN calculator SHALL publish `None` (NOT zero) for all `vpin_*` keys until at least `N`
completed buckets exist. This is the warmup period. YAML strategies treat `None` as
non-triggering per the existing trigger evaluator contract.

#### Scenario: Fewer than N buckets completed

- **GIVEN** only 30 buckets have completed (less than `N = 50`)
- **WHEN** `vpin_value` is queried
- **THEN** the value is `None`

#### Scenario: Exactly N buckets completed

- **GIVEN** exactly 50 buckets have completed
- **WHEN** `vpin_value` is queried
- **THEN** the value is a `float` in `[0.0, 1.0]`, NOT `None`

### Requirement: VPIN Public Key Contracts [MUST]

The VPIN calculator SHALL publish the following flat registry keys:

| Key | Type | TF suffix | Description |
| ----- | ------ | ----------- | ------------- |
| `vpin_value` | `float \| None` | No | Rolling VPIN over last N buckets |
| `vpin_bucket_count` | `int` | No | Total completed buckets since session start |
| `vpin_current_bucket_fill` | `float` | No | Fill ratio of the current open bucket (0.0–1.0) |
| `vpin_imbalance` | `float \| None` | No | Absolute imbalance of the most recent completed bucket: `\|buy − sell\| / V` |
| `vpin_percentile` | `float \| None` | No | Percentile rank of current VPIN within rolling history (0–100) |

All keys are global (not per-timeframe) because VPIN is volume-synchronized, not
time-synchronized. No `_{tf}` suffix.

#### Scenario: vpin_current_bucket_fill during accumulation

- **GIVEN** `VPIN_BUCKET_VOLUME = 50.0` and the current open bucket has 15.0 BTC
- **WHEN** `vpin_current_bucket_fill` is queried
- **THEN** the value is `0.3` (15.0 / 50.0)

#### Scenario: vpin_percentile warmup

- **GIVEN** fewer than `2 × N = 100` completed buckets
- **WHEN** `vpin_percentile` is queried
- **THEN** the value is `None` (insufficient history for meaningful percentile)

#### Scenario: vpin_percentile with sufficient history

- **GIVEN** 150 completed buckets; current VPIN is higher than 90% of historical values
- **WHEN** `vpin_percentile` is queried
- **THEN** the value is approximately `90.0`

---

## §2 — VPIN Toxicity Gate

### Requirement: Toxicity Level Classification [MUST]

The toxicity gate SHALL classify the current VPIN value into one of four levels based on its
percentile rank within the rolling history:

| Level | Percentile Condition |
| ------- | --------------------- |
| `LOW` | percentile < 50 |
| `NORMAL` | 50 ≤ percentile < 90 |
| `HIGH` | 90 ≤ percentile < 99 |
| `EXTREME` | percentile ≥ 99 |

### Requirement: Toxicity Active Boolean [MUST]

`vpin_toxicity_active` SHALL be `True` when the toxicity level is `HIGH` or `EXTREME`
(percentile ≥ 90). It SHALL be `False` when the level is `LOW` or `NORMAL`. It SHALL be
`None` during warmup (before `2 × N` buckets).

#### Scenario: Toxicity active at HIGH level

- **GIVEN** current VPIN percentile is 95.0
- **WHEN** `vpin_toxicity_active` is queried
- **THEN** the value is `True`

#### Scenario: Toxicity inactive at NORMAL level

- **GIVEN** current VPIN percentile is 70.0
- **WHEN** `vpin_toxicity_active` is queried
- **THEN** the value is `False`

#### Scenario: Toxicity gate warmup

- **GIVEN** fewer than `2 × N = 100` completed buckets
- **WHEN** `vpin_toxicity_active` is queried
- **THEN** the value is `None`; YAML condition evaluation treats this as non-triggering

#### Scenario: Toxicity gate transitions

- **GIVEN** toxicity was `EXTREME` (percentile 99.5) on bucket 200
- **WHEN** bucket 201 arrives with balanced flow, dropping percentile to 85.0
- **THEN** `vpin_toxicity_active` transitions from `True` to `False`;
  `vpin_toxicity_level` transitions from `"EXTREME"` to `"NORMAL"`

### Requirement: Toxicity Gate Public Key Contracts [MUST]

| Key | Type | TF suffix | Description |
|-----|------|-----------|-------------|
| `vpin_toxicity_active` | `bool \| None` | No | `True` iff percentile ≥ 90 |
| `vpin_toxicity_level` | `str \| None` | No | `"LOW"`, `"NORMAL"`, `"HIGH"`, `"EXTREME"` |

Both keys are global (volume-synchronized, no TF suffix).

---

## §3 — Point of Imbalance (POI)

### Requirement: Trade-Footprint POI Zone Detection [MUST]

The POI calculator SHALL analyze each closed bar's per-`$10` price-level aggressive buy/sell
volume (reusing the same `TICK_SIZE = 10.0` bucket scheme as `ImbalanceCalculator` and
`FootprintCalculator`). A price level is a POI zone when its dominant-side volume exceeds
`k × median(dominant_volumes)` across all active price levels in that bar.

#### Constants

| Constant | Value | Rationale |
| ---------- | ------- | ----------- |
| `POI_K_MULTIPLIER` (`k`) | `2.0` | 2× median dominant volume = significant concentration |
| `POI_MAX_ZONES` | `20` | Bounded list per side per TF, matches imbalance pattern |
| `POI_MIN_VOL_THRESHOLD` | `0.001` BTC | Minimum volume at a level to consider, matches imbalance |

#### Scenario: Single dominant buy level

- **GIVEN** a closed 5m bar with 10 price levels; one level has 5.0 BTC buy volume while the
  median dominant volume across levels is 0.5 BTC
- **WHEN** POI zones are computed with `k = 2.0`
- **THEN** the level with 5.0 BTC buy volume is flagged as a buy POI zone
  (5.0 > 2.0 × 0.5 = 1.0); levels with dominant volume below 1.0 BTC are not flagged

#### Scenario: No levels exceed threshold

- **GIVEN** a closed bar where all price levels have roughly equal buy/sell volume
- **WHEN** POI zones are computed
- **THEN** `poi_buy_zones_{tf}` and `poi_sell_zones_{tf}` are empty lists `[]`

#### Scenario: POI zones are bounded

- **GIVEN** a bar with 30 levels exceeding the POI threshold on the buy side
- **WHEN** POI zones are computed
- **THEN** `poi_buy_zones_{tf}` contains at most 20 entries, sorted by volume descending

### Requirement: POI Own Per-Level State (No Cross-Actor Dependency) [MUST]

The POI calculator SHALL maintain its own per-`$10` price-level buy/sell volume accumulators
per timeframe, identical in structure to `ImbalanceCalculator._footprint`. It SHALL NOT read
from `FootprintActor`'s published registry keys. This eliminates actor-ordering coupling.

#### Scenario: POI operates independently of FootprintActor

- **GIVEN** the actor system with both `FootprintActor` and the new actor registered
- **WHEN** the new actor processes a `TradeTick`
- **THEN** POI per-level state is updated from the tick directly; no registry read of
  `footprint_profile_*` keys occurs

### Requirement: POI Warmup — None Until First Bar Close [MUST]

All `poi_*` keys SHALL publish `None` until at least one bar has closed for the given timeframe.
After the first bar close, keys publish their computed values (which MAY be empty lists for
zone keys).

#### Scenario: POI before first 5m bar close

- **GIVEN** the system just started; no 5m bar has closed yet
- **WHEN** `poi_buy_zones_5m` is queried
- **THEN** the value is `None`

#### Scenario: POI after first 5m bar close with no zones

- **GIVEN** the first 5m bar has closed and no levels exceeded the POI threshold
- **WHEN** `poi_buy_zones_5m` is queried
- **THEN** the value is `[]` (empty list, NOT `None`)

### Requirement: POI Public Key Contracts [MUST]

| Key | Type | TF suffix | Description |
| ----- | ------ | ----------- | ------------- |
| `poi_buy_count_{tf}` | `int` | Yes | Number of buy POI zones in the last closed bar |
| `poi_sell_count_{tf}` | `int` | Yes | Number of sell POI zones in the last closed bar |
| `poi_buy_zones_{tf}` | `list[dict]` | Yes | Top-K buy POI zones, each with `price`, `buy_vol`, `sell_vol`, `ratio` |
| `poi_sell_zones_{tf}` | `list[dict]` | Yes | Top-K sell POI zones, each with `price`, `buy_vol`, `sell_vol`, `ratio` |
| `poi_nearest_buy_{tf}` | `float \| None` | Yes | Price of the buy POI zone nearest to last trade price |
| `poi_nearest_sell_{tf}` | `float \| None` | Yes | Price of the sell POI zone nearest to last trade price |

TF suffix is one of `5m`, `15m`, `1h`, `4h`, `1D`.

#### Scenario: YAML resolves POI key with timeframe

- **GIVEN** a YAML condition `indicator: "poi_buy_count"`, `timeframe: "5m"`, `operator: ">="`,
  `value: 3`
- **WHEN** the trigger evaluator resolves the key
- **THEN** it reads registry key `poi_buy_count_5m`; if the value is `5` the condition is `True`

---

## §4 — Unfinished Auctions

### Requirement: Trade-Footprint Unfinished Auction Detection [MUST]

The Unfinished Auctions calculator SHALL examine the `$10` price bin at the bar high and the
bar low of each closed bar. A bar extreme is an "unfinished auction" when the `$10` bin at that
price has BOTH `buy_vol > 0` AND `sell_vol > 0` — indicating two-sided activity without clean
exhaustion.

This is a **trade-footprint** definition: it measures executed aggressive volume on both sides
at the extreme, NOT resting-liquidity or DOM-level auction semantics.

#### Scenario: Unfinished auction at bar high

- **GIVEN** a closed 5m bar where the high was $87,450; the `$10` bin at $87,450 has
  `buy_vol = 2.5 BTC` and `sell_vol = 1.8 BTC`
- **WHEN** unfinished auction detection runs
- **THEN** `unfinished_auction_high_5m == True`;
  `unfinished_auction_high_price_5m == 87450.0`

#### Scenario: Clean exhaustion at bar high (no unfinished auction)

- **GIVEN** a closed 5m bar where the high was $87,450; the `$10` bin at $87,450 has
  `buy_vol = 3.0 BTC` and `sell_vol = 0.0 BTC`
- **WHEN** unfinished auction detection runs
- **THEN** `unfinished_auction_high_5m == False`; `unfinished_auction_high_price_5m == None`

#### Scenario: Unfinished auction at bar low

- **GIVEN** a closed 5m bar where the low was $86,900; the `$10` bin at $86,900 has
  `buy_vol = 0.5 BTC` and `sell_vol = 4.2 BTC`
- **WHEN** unfinished auction detection runs
- **THEN** `unfinished_auction_low_5m == True`;
  `unfinished_auction_low_price_5m == 86900.0`

#### Scenario: Both high and low unfinished

- **GIVEN** a closed bar where both extremes have two-sided volume
- **WHEN** unfinished auction detection runs
- **THEN** `unfinished_auction_high_{tf} == True` AND `unfinished_auction_low_{tf} == True`

#### Scenario: Empty bar (no trades)

- **GIVEN** a closed bar with zero trades (no footprint data)
- **WHEN** unfinished auction detection runs
- **THEN** `unfinished_auction_high_{tf} == None` and `unfinished_auction_low_{tf} == None`
  (NOT `False`)

### Requirement: Unfinished Auctions Warmup — None Until First Bar Close [MUST]

All `unfinished_auction_*` keys SHALL publish `None` until at least one bar has closed for the
given timeframe. This matches the POI warmup contract.

### Requirement: Unfinished Auctions Public Key Contracts [MUST]

| Key | Type | TF suffix | Description |
| ----- | ------ | ----------- | ------------- |
| `unfinished_auction_high_{tf}` | `bool \| None` | Yes | `True` iff bar-high bin has two-sided volume |
| `unfinished_auction_low_{tf}` | `bool \| None` | Yes | `True` iff bar-low bin has two-sided volume |
| `unfinished_auction_high_price_{tf}` | `float \| None` | Yes | Price level of bar-high unfinished auction |
| `unfinished_auction_low_price_{tf}` | `float \| None` | Yes | Price level of bar-low unfinished auction |

TF suffix is one of `5m`, `15m`, `1h`, `4h`, `1D`.

---

## §5 — Actor/Planner Integration

### Requirement: Single Consolidated Actor [MUST]

All four indicator families (VPIN base, VPIN toxicity gate, POI, Unfinished Auctions) SHALL be
hosted in a single calculator + actor pair named `AggTradeOrderFlowExtrasActor`. The canonical
actor count SHALL increase from 22 to 23.

**Rationale:** VPIN is tick-driven (volume-bucket); POI/UA are bar-close driven. A single actor
handles both cadences internally: tick handler updates VPIN accumulators and POI per-level
state; bar handler closes POI periods and computes UA. This minimizes actor-count growth and
replay overhead for tightly related aggTrade-only families.

#### Scenario: Actor count increases to 23

- **GIVEN** the canonical `FULL_ACTOR_ORDER` list in `actor_planner.py`
- **WHEN** the new actor is added
- **THEN** `len(FULL_ACTOR_ORDER) == 23`; the new entry is `"AggTradeOrderFlowExtrasActor"`

#### Scenario: Actor appears in both builder paths

- **GIVEN** `engine_runner.py` with `build_registry_and_actors()` and
  `build_raw_actors_and_strategy()`
- **WHEN** either builder constructs the actor list
- **THEN** `AggTradeOrderFlowExtrasActor` is instantiated and registered

### Requirement: Actor Prefix Mapping [MUST]

`actor_planner.py`'s `_actors_for_ref()` SHALL map the following new prefixes to
`"AggTradeOrderFlowExtrasActor"`:

- `vpin_`
- `poi_`
- `unfinished_auction_`

#### Scenario: Dependency planner resolves new prefixes

- **GIVEN** a YAML strategy referencing `indicator: "vpin_toxicity_active"`
- **WHEN** the actor planner builds the dependency plan
- **THEN** `vpin_` prefix resolves to `"AggTradeOrderFlowExtrasActor"`; the actor is included
  in the planned actor set

#### Scenario: All three prefixes resolve

- **GIVEN** YAML conditions referencing `vpin_value`, `poi_buy_count`, `unfinished_auction_high`
- **WHEN** the planner resolves each prefix
- **THEN** all three resolve to `"AggTradeOrderFlowExtrasActor"`

### Requirement: Actor Tick and Bar Subscription [MUST]

`AggTradeOrderFlowExtrasActor` SHALL subscribe to:

- `TradeTick` events (for VPIN bucket accumulation and POI per-level accumulation)
- `Bar` events for all 5 canonical TFs: `5m`, `15m`, `1h`, `4h`, `1D` (for POI period close
  and Unfinished Auctions)

#### Scenario: Tick updates VPIN and POI state

- **GIVEN** the actor is running
- **WHEN** a `TradeTick` arrives
- **THEN** the VPIN calculator's bucket accumulator is updated; the POI per-level footprint
  for all 5 TFs is updated; no registry publish occurs on tick (bar-close publish only for
  POI/UA; VPIN publishes on bucket close)

#### Scenario: Bar close publishes POI and UA keys

- **GIVEN** a 5m bar closes
- **WHEN** the actor's `on_bar` handler fires for the `5m` BarType
- **THEN** `poi_buy_zones_5m`, `poi_sell_zones_5m`, `poi_buy_count_5m`, `poi_sell_count_5m`,
  `poi_nearest_buy_5m`, `poi_nearest_sell_5m`, `unfinished_auction_high_5m`,
  `unfinished_auction_low_5m`, `unfinished_auction_high_price_5m`,
  `unfinished_auction_low_price_5m` are all published to the registry

### Requirement: VPIN Publish on Bucket Close [MUST]

VPIN keys SHALL be published to the registry whenever a VPIN volume bucket closes (independent
of bar boundaries). If multiple buckets close within a single trade, all are processed
sequentially and the final VPIN state is published once.

#### Scenario: VPIN publishes on bucket close mid-bar

- **GIVEN** a trade that fills the 50th bucket to exactly `V = 50.0` BTC
- **WHEN** the bucket closes
- **THEN** `vpin_value`, `vpin_bucket_count`, `vpin_current_bucket_fill`, `vpin_imbalance`,
  `vpin_percentile`, `vpin_toxicity_active`, `vpin_toxicity_level` are published to the registry

### Requirement: Actor Order Placement [MUST]

`AggTradeOrderFlowExtrasActor` SHALL be placed after `FootprintActor` and before
`YAMLSignalStrategy` in the canonical actor order. It has no dependency on `LevelRejectionActor`
and no other actor depends on it.

#### Scenario: Actor order constraint

- **GIVEN** the canonical `FULL_ACTOR_ORDER`
- **WHEN** the position of `AggTradeOrderFlowExtrasActor` is inspected
- **THEN** it appears after `"FootprintActor"` and before `"YAMLSignalStrategy"`

---

## §6 — Public Indicator Contract Integration

### Requirement: Coverage Matrix Entries [MUST]

`docs/ORDERFLOW_COVERAGE_MATRIX.md` and `backend_nautilus/backtest/coverage_matrix.py` SHALL
include entries for all new `vpin_*`, `poi_*`, and `unfinished_auction_*` keys with: key name,
module (3.1), actor (`AggTradeOrderFlowExtrasActor`), value type, semantic definition,
warmup behavior, and canonical status.

#### Scenario: Coverage matrix documents new families

- **GIVEN** the completed coverage matrix
- **WHEN** queried for `vpin_value`, `poi_buy_count_5m`, or `unfinished_auction_high_5m`
- **THEN** each has a documented entry with all required fields

### Requirement: Backtest Indicator Tiers Update [MUST]

`docs/BACKTEST_INDICATOR_TIERS.md` SHALL list the new aggTrades-only indicators under Tier 1
(fully ported to Nautilus). The entry SHALL explicitly note they require only aggTrades data
(no Depth 3.2, no forceOrder).

### Requirement: Manual Documentation [MUST]

`manual/INDICATOR_MODULES_3X.md` SHALL include a new section documenting the four indicator
families with: mathematical definition, interpretation for trading, threshold values, and
limitations of the aggTrades-only approach.

### Requirement: YAML Condition Resolution [MUST]

All new keys SHALL be consumable by YAML strategies through the existing `TriggerEvaluator`
resolution path: `indicator` base name + optional `timeframe` suffix → flat registry key lookup.
`None` values evaluate as non-triggering.

#### Scenario: YAML condition with global VPIN key

- **GIVEN** a YAML condition `indicator: "vpin_toxicity_active"`, `operator: "=="`, `value: true`
  (no `timeframe` field)
- **WHEN** the trigger evaluator resolves the condition
- **THEN** it reads registry key `vpin_toxicity_active` directly (no TF suffix appended)

#### Scenario: YAML condition with TF-suffixed POI key

- **GIVEN** a YAML condition `indicator: "poi_buy_count"`, `timeframe: "15m"`, `operator: ">="`,
  `value: 2`
- **WHEN** the trigger evaluator resolves the condition
- **THEN** it reads registry key `poi_buy_count_15m`

---

## §7 — Warmup None Behavior

### Requirement: Warmup Publishes None, Never Zero [MUST]

During warmup (insufficient history for meaningful computation), ALL new indicator keys SHALL
publish `None`. Zero SHALL NOT be used as a warmup sentinel. This is critical for fidelity:
zero VPIN means "perfectly balanced flow" (a valid signal), while `None` means "not enough
data to know."

#### Scenario: VPIN warmup is None not zero

- **GIVEN** only 10 VPIN buckets completed (less than `N = 50`)
- **WHEN** `vpin_value` is queried
- **THEN** the value is `None`, NOT `0.0`

#### Scenario: POI warmup is None not empty list

- **GIVEN** no bars have closed for the `1h` timeframe
- **WHEN** `poi_buy_zones_1h` is queried
- **THEN** the value is `None`, NOT `[]`

#### Scenario: Unfinished auction warmup is None not False

- **GIVEN** no bars have closed for the `4h` timeframe
- **WHEN** `unfinished_auction_high_4h` is queried
- **THEN** the value is `None`, NOT `False`

### Requirement: Warmup Boundary Transitions [MUST]

When the warmup threshold is crossed (enough history accumulated), keys SHALL transition from
`None` to their computed value on the very next publish event. There SHALL be no intermediate
state.

#### Scenario: VPIN transitions from None to float

- **GIVEN** 49 buckets completed; `vpin_value` is `None`
- **WHEN** the 50th bucket completes
- **THEN** `vpin_value` transitions from `None` to a `float` in `[0.0, 1.0]`

#### Scenario: POI transitions from None to list

- **GIVEN** no 5m bars have closed; `poi_buy_zones_5m` is `None`
- **WHEN** the first 5m bar closes
- **THEN** `poi_buy_zones_5m` transitions from `None` to `list` (possibly empty)

### Requirement: VPIN Percentile Extended Warmup [MUST]

`vpin_percentile` and `vpin_toxicity_active`/`vpin_toxicity_level` SHALL require `2 × N = 100`
completed buckets before publishing non-None values. This is because percentile rank requires
a meaningful distribution to be statistically useful.

#### Scenario: Toxicity gate at exactly 100 buckets

- **GIVEN** exactly 100 buckets completed
- **WHEN** `vpin_toxicity_active` is queried
- **THEN** the value is `bool` (True or False), NOT `None`

#### Scenario: Toxicity gate at 99 buckets

- **GIVEN** 99 buckets completed
- **WHEN** `vpin_toxicity_active` is queried
- **THEN** the value is `None`

---

## §8 — Deterministic Sim-Time Fidelity

### Requirement: No Wall-Clock in Decision Paths [MUST]

The new calculator and actor files SHALL NOT import or call `time.time()`, `time.monotonic()`,
`datetime.now()`, or any wall-clock API in any path that affects indicator output values.
All temporal logic SHALL use `tick.ts_event` (nanoseconds, converted to ms) or `bar.ts_event`.

This is enforced by the existing `test_no_wall_clock_backtest_paths.py` AST scanner and runtime
monkeypatch gate.

#### Scenario: AST scanner finds no wall-clock calls

- **GIVEN** the new files `vpin.py`, `poi.py`, `aggtrade_extras_actor.py` (or consolidated file)
- **WHEN** `test_no_wall_clock_backtest_paths.py` scans them
- **THEN** no `time.time`, `time.monotonic`, `datetime.now`, `_time.time`, or `_time.monotonic`
  calls are found (the `time` module MAY be imported for `noqa: F401` test monkeypatching,
  matching the `sweep.py` pattern)

#### Scenario: Runtime monkeypatch gate passes

- **GIVEN** wall-clock APIs are monkeypatched to raise `RuntimeError`
- **WHEN** 50,000 synthetic ticks are processed through the new calculator
- **THEN** no `RuntimeError` is raised; all indicator values are computed from sim-time only

### Requirement: MissingSimTimeError on Missing Sim-Time [MUST]

Any calculator method that requires current sim-time (e.g., `get_all_indicators(now_ts_ms=...)`)
SHALL raise `MissingSimTimeError` if `now_ts_ms` is `None`. This follows the existing pattern
in `SweepDetector`.

#### Scenario: get_all_indicators without sim-time raises

- **GIVEN** the VPIN calculator has processed trades
- **WHEN** `get_all_indicators(now_ts_ms=None)` is called on any path that requires current time
- **THEN** `MissingSimTimeError` is raised; the test in `test_missing_sim_time_fail_loud.py`
  catches this

### Requirement: Deterministic Replay [MUST]

Given identical input trade sequences (same `timestamp`, `price`, `quantity`, `is_buyer_maker`),
the new calculators SHALL produce bit-identical output values across runs. No randomness, no
hash-dependent ordering, no floating-point non-determinism from parallel reduction.

#### Scenario: Two identical replay runs produce identical VPIN

- **GIVEN** a fixed sequence of 10,000 synthetic trades
- **WHEN** the VPIN calculator processes the sequence in run A and run B
- **THEN** `vpin_value` from run A equals `vpin_value` from run B (bit-exact float equality)

#### Scenario: Two identical replay runs produce identical POI zones

- **GIVEN** a fixed sequence of trades forming 3 complete 5m bars
- **WHEN** POI zones are computed in run A and run B
- **THEN** `poi_buy_zones_5m` from run A equals `poi_buy_zones_5m` from run B element-by-element

### Requirement: Sim-Time-Only Publication Cadence [MUST]

All publication throttling, decay windows, and active-period logic SHALL use sim-time
(`tick.ts_event // 1_000_000` for ms). The actor SHALL NOT use wall-clock for publish
rate-limiting. VPIN publishes on bucket-close events (inherently volume-driven, not
time-throttled). POI/UA publish on bar-close events (inherently bar-boundary driven).

#### Scenario: VPIN publish cadence is volume-driven

- **GIVEN** a stream of ticks that closes 3 VPIN buckets
- **WHEN** the ticks are processed
- **THEN** exactly 3 VPIN publish events occur, one per bucket close; timing is irrelevant

#### Scenario: POI/UA publish cadence is bar-boundary driven

- **GIVEN** 5m bars closing
- **WHEN** each bar closes
- **THEN** POI and UA keys for `5m` are published; no additional time-based throttling is needed

---

## §9 — Open Decision Resolutions (Locked)

The following decisions were open in the proposal and are hereby locked by this spec:

| # | Decision | Resolution | Rationale |
| --- | ---------- | ----------- | ----------- |
| 1 | VPIN bucket volume `V` | **Fixed `V = 50.0` BTC** | Simple, deterministic, ≈ daily/50 for BTCUSDT perps |
| 2 | VPIN rolling window `N` | **`N = 50` buckets** | Literature standard |
| 3 | Toxicity gate thresholds | **Percentile-based: `LOW < 50`, `NORMAL 50–89`, `HIGH 90–98`, `EXTREME ≥ 99`; active at `HIGH`/`EXTREME` (≥ 90)** | Percentile adapts to regime changes; absolute thresholds would need re-calibration per era |
| 4 | POI `k` multiplier and cross-actor read | **`k = 2.0`; own per-level state (NO cross-actor read)** | Eliminates actor-ordering coupling; per-level state is cheap O(1)/tick |
| 5 | Unfinished Auctions semantics | **Two-sided: bar-high/low `$10` bin has BOTH `buy_vol > 0` AND `sell_vol > 0`** | Trade-footprint definition compatible with aggTrades-only; no DOM dependency |
| 6 | One actor vs. multiple | **Single consolidated `AggTradeOrderFlowExtrasActor`** | Minimal actor-count growth (22→23); tight volume/footprint reuse |
| 7 | Catalog generation path | **Defer to Slice 6; investigate at implementation time** | `_gen_catalog.py` not found; spec does not block on this — catalog/YAML is the last slice |

> **Note:** Decision 7 is NOT locked to a specific resolution — it is locked to a deferral
> strategy. The implementation slices place catalog/YAML work last (Slice 6) behind all
> calculator/actor/wiring work, giving time to resolve the generation path without blocking
> core development.
