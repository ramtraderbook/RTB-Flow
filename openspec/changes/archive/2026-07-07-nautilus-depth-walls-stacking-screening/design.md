# Design — Nautilus Depth WALLS + STACKING for Screening (Módulo 3.2, Slice 2)

**Change ID:** `nautilus-depth-walls-stacking-screening`
**Engine:** `backend_nautilus/` (canonical)
**Trust tier:** SCREENING-only (Cribado) — not VALIDATED-promotable until P1.3
**Delivery:** TWO CHAINED PRs (`auto-chain`, `stacked-to-main`) — PR1 = walls, PR2 = stacking
**Inputs read:** proposal.md (Engram #2355), exploration (#2345), and the codebase cited inline.

---

## 1. Architecture summary (the load-bearing decisions)

Slice 1 (DOM) proved the pattern: a `BucketedDepthSnapshot` custom data type, a stateless
`DepthSnapshotActor` that consumes it and publishes to the Indicator Registry with a sim-time
throttle, a `_UNRECOVERABLE_KEYS` + one-time-warning coverage discipline, additive/gated planner
wiring, and a real-data structural parity + determinism test pair. This slice repeats that machinery
for two new actors with two distinct shapes.

**Three decisions drive everything below:**

1. **WallActor is STATELESS in the DOM sense (membership + threshold are a pure function of the
   current snapshot), with a thin sim-time age-tracking layer** — it keeps `_bid_walls`/`_ask_walls`
   dicts (bucket-floor-price → `WallInfo`) across snapshots ONLY to stamp `first_seen`/`last_seen`/
   `peak_qty` on wall list entries, exactly the "persistent instance attrs" category DOM already uses
   (`_last_publish_s`, `_warned`). No previous-snapshot comparison feeds membership. No new
   cross-snapshot abstraction. This is why walls is PR1: it is a near-verbatim extension of the DOM
   actor pattern.

2. **StackingActor is genuinely stateful and needs a new `BucketDeltaTracker`** — the recoverable
   stacking keys require `qty_delta > 0` per `$100` bucket across consecutive snapshots, which DOM
   never needed. `BucketDeltaTracker` is a scoped-down analogue of legacy `BookTracker.prev_bids/
   prev_asks` (prev/curr bucket-qty dicts, emit positive deltas) with NO trade buffer, NO `BookChange`
   dataclass, NO `EXECUTION`/`PULLING` classification. It stays deterministic because it holds no
   timestamps of its own (pure function of `prev_state × current_snapshot`) and emits deltas in
   sorted bucket-price order. The actor wrapping it does all windowing on `data.ts_event` sim-time.
   This is why stacking is PR2: new stateful component + `None`-degradation for 3 keys.

3. **The threshold model is adaptive z-score-MAD, NOT the legacy static constants** — grounded in the
   live `PassiveLevelTracker` (`backend/indicators/depth/passive_level_tracker.py`): `sigma_eq =
   max(1.4826 × MAD, MAD_EPSILON)`, `z = (qty − median) / sigma_eq`, wall/significant if `z ≥ Z`. This
   changes the parity contract: unlike DOM (verbatim port → exact equality vs legacy), walls/stacking
   use a DIFFERENT algorithm than legacy by design, so parity is against a **fresh in-test reference
   of the new algorithm** plus **non-degeneracy bounds**, not exact equality to legacy's raw-population
   walls.

---

## 2. Reuse surface (unchanged, imported as-is)

| Component | Path | Reuse |
|---|---|---|
| `BucketedDepthSnapshot` | `backend_nautilus/data/depth_data.py` | 100% as-is, same subscription, no schema change |
| Converter/loader (`bucketed_depth_from_df`, `make_instrument`) | `backend_nautilus/data/catalog_helpers.py` | 100% as-is (test + prod path) |
| `RegistryAdapter.set()` + `_UNRECOVERABLE_KEYS`/`_warned` idiom | `backend_nautilus/registry/adapter.py`, `depth_actor.py` | copy the idiom |
| Sim-time throttle `DEPTH_INDICATOR_THROTTLE_S = 0.5` on `data.ts_event` | `depth_actor.py` | same constant, same pattern |
| Parity/determinism harness SHAPE | `test_dom_parity.py`, `test_dom_determinism.py` | shape reused, CONTENT authored fresh |
| Planner additive/gated wiring | `actor_planner.py`, `engine_runner.py:1014` | mirror the `DepthSnapshotActor` conditional append |

**`_bucket(price)`** (`math.floor(price/100)*100`) is reused for zone keying. The bucketed snapshot's
prices are already exact `$100` multiples (rebucketing is idempotent — proven in slice 1), so both
actors read `data.bid_prices`/`data.bid_qtys`/`data.ask_prices`/`data.ask_qtys` as the bucket
population directly.

**`mark_price`** is read from `data.mark_price` (the snapshot carries it). This removes the legacy
`set_price()` wiring — no separate price feed needed; `data.mark_price` is the current price for
`near_price`/`sat_on_*` computations.

---

## 3. PR1 — WallActor (stateless membership + sim-time age layer)

### 3.1 Component: `backend_nautilus/indicators/depth/wall_actor.py`

```
class WallActor(Actor):
    def __init__(self, registry):
        self._registry = registry
        self._last_publish_s = float("-inf")     # sim-time throttle ref (DOM idiom)
        self._bid_walls: dict[float, WallInfo] = {}   # bucket_price -> age state
        self._ask_walls: dict[float, WallInfo] = {}
    def on_start(self): self.subscribe_data(DataType(BucketedDepthSnapshot))
    def on_data(self, data): ...   # throttle -> compute -> update age -> publish 13 keys
```

`WallInfo` (dataclass): `bucket_price, qty, side, first_seen_ns, last_seen_ns, peak_qty` — same shape
as legacy `WallInfo` but timestamps are **sim-time ns from `data.ts_event`**, never `time.time()`.

### 3.2 Per-snapshot algorithm (all state advances only on post-throttle snapshots)

1. **Throttle** (DOM idiom): `now_s = data.ts_event / 1e9`; skip if `now_s − _last_publish_s <
   DEPTH_INDICATOR_THROTTLE_S`. All state below advances ONLY on post-throttle snapshots (the
   delta/age baseline is the last PUBLISHED snapshot — throttle-consistent, deterministic).
2. **Build side populations**: `bid = dict(zip(data.bid_prices, data.bid_qtys))`, same for ask
   (already `$100` buckets).
3. **Adaptive threshold per side** (section 5): `z_side(qty) = (qty − median) / sigma_eq`; a bucket is
   a wall if `z ≥ Z_WALL`. Min-population guard: if a side has `< MIN_POPULATION` (2) buckets → no
   walls that side (z undefined).
4. **Update age dicts** (sim-time): for each current wall bucket, update-or-create `WallInfo`
   (`last_seen_ns = ts_event`, `peak_qty = max(...)`, `first_seen_ns` preserved if bucket already
   tracked); DROP tracked buckets no longer above threshold. **No reappear-grace / stale-clean-after-5s
   heuristics** — those were 100ms-live-tuned; on 1s throttled screening data they add nondeterminism
   with no screening value. Documented deviation, not a degradation.
5. **Publish 13 keys** via `registry.set()`, lists sorted by bucket price (bids desc, asks asc — legacy
   order) for reproducibility.

### 3.3 The 13 wall keys (all recoverable, bucket-floor-price granularity)

`bid_walls`, `ask_walls` (lists of `{price, qty, first_seen, last_seen, peak_qty}` — price is bucket
floor), `bid_wall_count`, `ask_wall_count`, `bid_wall_near_price`, `ask_wall_near_price`,
`nearest_bid_wall`, `nearest_ask_wall`, `wall_dominant` (BID/ASK/NEUTRAL by total wall qty),
`thick_wall_bid`, `thick_wall_ask` (3+ **consecutive $100 buckets** with `z ≥ Z_THICK` — coarser than
legacy consecutive raw ticks, documented), `wall_total_bid_qty`, `wall_total_ask_qty`.

Same real-qty / bucket-floor-price asymmetry as DOM's `dom_best_ask`: qty is a real aggregate, price is
the bucket floor (NOT an exact price). No `_UNRECOVERABLE_KEYS` for walls — all 13 land.

### 3.4 Determinism guarantees (PR1)

- Only `data.ts_event` for time (throttle + age stamps); no `time.time()`/`datetime.now()`/`monotonic`.
- `statistics.median`/`mean` + sorted list construction → order-stable.
- Age dicts advance only on post-throttle publishes → baseline is deterministic.

---

## 4. PR2 — StackingActor + BucketDeltaTracker

### 4.1 Component: `backend_nautilus/indicators/depth/bucket_delta_tracker.py` (standalone module)

Standalone (not an inline actor helper) so it has its own unit + determinism test, mirroring how
`depth_data`/converter are separate testable modules. Resolves the open question: **standalone module,
held as a `StackingActor` attr (`self._tracker`).**

```
@dataclass(frozen=True)
class BucketDelta:
    bucket_price: float
    side: str            # "bid" | "ask"
    qty_delta: float     # > 0 only (stacking)
    curr_qty: float

class BucketDeltaTracker:
    def __init__(self):
        self._prev_bid: dict[float, float] = {}
        self._prev_ask: dict[float, float] = {}
        self._initialized = False
    def update(self, bid: dict[float,float], ask: dict[float,float]) -> list[BucketDelta]:
        # first call: seed prev, return [] (mirror BookTracker._initialized)
        # else: qty_delta = curr - prev per bucket per side; emit only delta > 0,
        #       in SORTED bucket-price order (stable); then prev = curr.
```

**Scoped-down vs legacy `BookTracker`:** no `trade_buffer`, no `_aggregate_trades_by_price`, no
`BookChange`, no `_classify` EXECUTION/PULLING branch — all of which exist in legacy ONLY to serve the
3 out-of-scope `refreshing_*` keys. `BucketDeltaTracker` yields only the `delta > 0` signal the 11
recoverable keys need.

**Determinism (tracker):** holds NO timestamps — pure function of `(prev_state, current_snapshot)`.
Emits in sorted bucket-price order so the downstream event list is reproducible. Prev advances only on
snapshots the actor forwards (post-throttle) → baseline is throttle-consistent, same rule as walls.

### 4.2 Component: `backend_nautilus/indicators/depth/stacking_actor.py`

```
class StackingActor(Actor):
    def __init__(self, registry):
        self._registry = registry
        self._last_publish_s = float("-inf")
        self._tracker = BucketDeltaTracker()
        self._events: deque[StackingEvent] = deque()  # unbounded; time-evicted below
        self._warned = False
```

`StackingEvent`: `bucket_price, side, qty_added, ts_event_ns, significant`.

**Per-snapshot (post-throttle only):**
1. Throttle on `data.ts_event` (same as walls/DOM).
2. `deltas = self._tracker.update(bid, ask)` (bucket dicts from the snapshot).
3. **Significance (adaptive, section 5):** for each delta append `StackingEvent(ts = data.ts_event,
   significant = qty_added ≥ sig_threshold_side)`, where `sig_threshold_side` is the z-MAD threshold
   over the current snapshot's positive-delta population per side (`z ≥ Z_SIG`), with an absolute
   floor `SIG_FLOOR_BTC` when the positive-delta population is `< MIN_POPULATION`.
4. **Window eviction (SIM-TIME):** `cutoff_ns = data.ts_event − WINDOW_SECONDS × 1e9`; events are
   appended in non-decreasing `ts_event_ns` order (single throttled stream), so eviction is a
   `while self._events and self._events[0].ts_event_ns < cutoff_ns: self._events.popleft()` loop
   (O(1) amortized) — the deque itself is unbounded and holds exactly the real 5-min event volume,
   never count-capped. NEVER wall-clock.
5. **Compute + publish 11 recoverable keys** over the window view; zones keyed by `_bucket(price)`,
   lists sorted by price. `near_price`/`sat_on_*` use `data.mark_price`.
6. **Publish 3 `refreshing_*` keys as `None`** + one-time coverage warning (`_UNRECOVERABLE_KEYS`
   idiom).

### 4.3 The 14 stacking keys (11 recoverable + 3 None)

**Recoverable via bucket-delta + mark_price (11):** `stacking_bid_volume_5m`, `stacking_ask_volume_5m`,
`stacking_bid_count_5m`, `stacking_ask_count_5m`, `stacking_dominant`, `stacking_significant_last`,
`stacking_near_price`, `stacking_zones`, `stacking_direction_signal`, `sat_on_bid`, `sat_on_offer`.

**Degraded to `None` + one-time warning (3):** `refreshing_levels`, `refreshing_active`,
`refreshing_side`. These need EXECUTION detection via trade-volume correlation at a bucket (legacy
`BookTracker._classify`: `trade_vol ≥ abs(delta) × 0.8`), which needs a `TradeTick` subscription the
depth actors deliberately exclude (design D3/D4). Adding that subscription is explicitly rejected this
slice (a new capability, not a bucket-granularity degradation) — belongs to the raw-L2 future slice.

```
_UNRECOVERABLE_KEYS = ("refreshing_levels", "refreshing_active", "refreshing_side")
_COVERAGE_WARNING = ("depth(backtest): refreshing_levels/refreshing_active/refreshing_side "
                     "unavailable without trade correlation -> None (no TradeTick subscription)")
```

### 4.4 Determinism guarantees (PR2)

- All time = `data.ts_event` sim-time (event stamps, 5-min window cutoff, sat/near recency).
- Tracker holds no time, emits sorted → stable event insertion order.
- `deque()` unbounded, time-evicted via `popleft()` while stale (deterministic sim-time cutoff, never
  a count cap) — bounded in practice by the real 5-min event volume.
- Published lists (zones, events) sorted by price; no dict-iteration nondeterminism.
- Determinism test runs the full pipeline twice → bit-identical published sequence INCLUDING
  accumulated tracker/window state (stronger than DOM's stateless-per-snapshot test).

---

## 5. Adaptive z-score-MAD parameters (resolved)

**Grounded in `PassiveLevelTracker._stats`/`_compute_side_zscores`:**
`median = statistics.median(qtys)`, `mad = median(|q − median|)`, `sigma_eq = max(1.4826 × mad,
MAD_EPSILON)`, `z = (qty − median) / sigma_eq`.

**Resolved: single robust z-MAD population per side, NO distance-banding.** Rationale grounded in code
+ data reality: `PassiveLevelTracker` uses distance-bands because the LIVE raw book spans hundreds of
levels across ±10% (WIDE preset), so near-price market-making mass would bury deep walls under a global
threshold. The `BucketedDepthSnapshot` is a DIFFERENT population: the recorder already delivers a
near-mid **truncated window of ≤20 buckets/side** (`depth_data.py`: "hasta 20/lado" ≈ ±$2000 ≈ the
TIGHT/MEDIUM inner band). Distance-banding a ≤20-element population reduces to exactly the sparse-band
global fallback `PassiveLevelTracker._compute_side_zscores` already applies (`MIN_BAND_POPULATION = 2`).
So a single per-side population IS the correct model for THIS input; banding would be dead code. If the
recorder later widens the window, banding becomes a documented future option.

**Parameters (module-level constants, configurable):**

| Constant | Default | Meaning | Source |
|---|---|---|---|
| `WALL_MAD_EPSILON` | `0.01` | BTC floor on `sigma_eq` (homogeneous book div/0 guard) | `PassiveLevelTracker.MAD_EPSILON` |
| `Z_WALL` | `2.0` | z threshold for wall membership | `PassiveLevelTracker.Z_THRESHOLD` |
| `Z_THICK` | `1.5` | z threshold for thick-wall consecutive buckets | legacy `avg + 1.5σ` intent, on z-MAD |
| `MIN_POPULATION` | `2` | min active buckets/side to compute z (else no walls) | `PassiveLevelTracker.MIN_BAND_POPULATION` |
| `Z_SIG` | `2.0` | z threshold for a stacking delta being "significant" | mirrors `Z_WALL` |
| `SIG_FLOOR_BTC` | `0.5` | absolute floor when positive-delta population `< MIN_POPULATION` | legacy `STACKING_SIGNIFICANT_BTC` |

**What the parity test CAN assert:** that each actor reproduces the fresh in-test z-MAD reference
EXACTLY (port-preservation of the new algorithm) and that flagging is NON-DEGENERATE on real data
(not every bucket flagged, not always zero).
**What it CANNOT assert:** equality to legacy's raw `avg + 2σ` / `STACKING_SIGNIFICANT_BTC = 0.5`
walls (different model by design), NOR that the `Z_*` defaults are "trading-correct" — those are
SCREENING defaults subject to live tuning. Parity guards STRUCTURE + non-degeneracy, not calibration
truth. This is the central design risk mitigation.

---

## 6. Parity harness (fresh per detector — shape reused, content new)

DOM parity = exact equality vs legacy `DOMProcessor` (verbatim port). Walls/stacking parity CANNOT be
exact vs legacy (threshold model changed). Each detector's harness has THREE layers, driven on the same
real bucketed window used for DOM (`fixtures/data/btcusdt/depth_snapshots/2026-03-19.parquet`):

**PR1 walls — `test_walls_parity.py`:**
1. **Port-preservation:** actor output == a fresh in-test z-MAD reference (the section-5 formula
   re-implemented independently in the test) over the same window, per key, `math.isclose(1e-9)` on
   qtys, exact on bucket-floor prices. Asserts the actor WRITES the 13 registry keys via `on_data`
   (producer check, `feedback_verify_producer_not_just_consumer`).
2. **Non-degeneracy:** over the real window, `bid_wall_count`/`ask_wall_count` are bounded (`0 < count <
   n_buckets_side` on typical rows), `wall_dominant`/totals internally consistent with the wall set.
3. **Legacy cross-check (loose):** legacy `WallDetector` driven on the same bucketed dicts with
   `time.time()` monkeypatched to `ts_event` — asserted only as same-order-of-magnitude wall counts
   (documented tolerance), NOT exact equality.
4. **Mutation test:** patch `_bucket` to `$250` → assert parity hard-fails (teeth check, DOM idiom).

**PR2 stacking — `test_stacking_parity.py`:**
1. **Port-preservation:** the 11 recoverable keys == a fresh in-test bucket-delta reference over the
   same window (same tolerances). Producer check on all 11 keys.
2. **`None`-degradation:** the 3 `refreshing_*` keys == `None` at every timestamp + coverage warning
   fires ≥ 1 (mirrors DOM `test_three_unrecoverable_keys`).
3. **Legacy cross-check (loose):** legacy `StackingDetector` driven with `time.time()` → `ts_event` and
   fed a minimal `BookChange` list synthesized from `BucketDeltaTracker` deltas (`delta > 0` → a
   `STACKING` change; no `EXECUTION` changes → `refreshing_*` naturally stays empty). Compares the
   delta-only keys; documents the `refreshing_*` divergence as by-design.
4. **`BucketDeltaTracker` unit test:** first-call seeds + returns `[]`; `delta > 0` emitted in sorted
   order; delta baseline is the prev forwarded snapshot.

**Determinism tests (both PRs):** mirror `test_dom_determinism` — run the pipeline twice over the fixed
window, assert bit-identical published sequence (PR2 includes tracker/window state, exercising the
stateful path).

---

## 7. Planner / plan integrity (additive-gated, mirror DepthSnapshotActor)

Two NEW actors wired EXACTLY like `DepthSnapshotActor` — additive/gated, never in `FULL_ACTOR_ORDER`,
canonical 22-actor plan byte-identical for non-depth builds.

**`actor_planner.py`:**
- Add `_WALL_ACTOR_KEYS` (13) and `_STACKING_ACTOR_KEYS` (14: 11 + 3 `None`) frozensets.
- In `_actors_for_ref`, map wall keys → `{"WallActor"}` and stacking keys → `{"StackingActor"}`
  **BEFORE** the `_DEPTH_PREFIXES` carve-out (same position as the `_DOM_ACTOR_KEYS` check at line
  307). Critical: some keys collide with existing depth prefixes (`nearest_bid_wall` → `nearest_`,
  `sat_on_bid` → `sat_`, `stacking_*` → `stacking_`); the explicit key sets must be checked first or
  they fall through to `set()` (unsupported). All 14 stacking keys (incl. the 3 `None` ones) route to
  `StackingActor` so a strategy referencing `refreshing_active` gets the honest `None`, not
  "unsupported".
- Extend `actor_trust_tiers`: add `WallActor` and `StackingActor` → `"SCREENING"` when present.
- Append after the 22 canonical actors (and after `DepthSnapshotActor`) when pulled in — same block as
  lines 282-284.

**`engine_runner.py`:** add two conditional appends mirroring line 1020-1023:
`if actor_plan is not None and "WallActor" in set(actor_plan.actors): actors.append(WallActor(registry))`
and the same for `StackingActor`. Constructor signature `(registry=registry)` matches
`DepthSnapshotActor`.

**Planner test additions:** canonical plan unchanged for non-depth; wall/stacking keys pull in only
their actor; trust tier surfaced; `refreshing_*` routes to `StackingActor` (not unsupported).

---

## 8. Fidelity contract (inviolable, per CLAUDE.md CORE)

- **Same code path live + backtest** — both actors consume `BucketedDepthSnapshot`; only the source
  differs (live WS book vs replayed parquet). No `if backtest` branch in detector logic.
- **Sim-time, not wall-clock** — every timestamp (throttle, wall age, stacking event, 5-min window,
  sat/near recency) is `data.ts_event`. This is the determinism-critical rule for the stateful
  `BucketDeltaTracker` + window (proposal risk #3).
- **No silent degradation** — the 3 `refreshing_*` keys are `None` + a visible one-time warning, never
  a phantom zero/stub.
- **Determinism** — bit-identical across runs (both PRs), tested.
- **Trust tier** — WallActor + StackingActor are SCREENING-only until P1.3 book-aware fills; no design
  element implies promotion readiness.

---

## 9. ADR-style decisions

**ADR-1 — WallActor is stateless-membership + sim-time age layer (not a diffing tracker).**
Rationale: wall membership/threshold derive from the current snapshot alone (legacy does too); only
`first_seen`/`peak_qty` need persistence, which is the DOM "persistent instance attrs" category, not a
new abstraction. Rejected: (a) a full `BucketDeltaTracker` for walls — walls never compares to the
previous snapshot, so a diff tracker is dead weight; (b) purely stateless with per-snapshot
`first_seen` — would make wall-age fields meaningless. Consequence: walls fits PR1 as a clean DOM
extension.

**ADR-2 — New standalone `BucketDeltaTracker`, not a ported `BookTracker`.**
Rationale: the 11 recoverable stacking keys need only `qty_delta > 0`; `BookTracker`'s trade buffer /
`BookChange` / `_classify` exist solely for the out-of-scope `refreshing_*` keys. Rejected: porting
`BookTracker` — imports trade-correlation machinery this slice explicitly excludes and a `TradeTick`
subscription the depth actors forbid. Consequence: a ~90-line pure component with its own determinism
test.

**ADR-3 — Adaptive z-score-MAD default, single per-side population, no distance-banding.**
Rationale: legacy static constants (`WALL_THRESHOLD_ABS = 5.0`, `avg + 2σ`,
`STACKING_SIGNIFICANT_BTC = 0.5`) were tuned on the raw per-price population; on `$100`-bucket sums the
population shape changes and the same formula degenerates — the live Passive Levels panel already
abandoned the flat threshold for this exact reason. Distance-banding (Passive Levels' answer to the
±10% raw book) is unnecessary here because the bucketed snapshot is a ≤20-bucket/side near-mid window
that reduces banding to its own sparse-global fallback. Rejected: (a) verbatim legacy constants —
statistically unsound on bucket sums; (b) full multi-band z-MAD — dead code on a ≤20-element
population. Consequence: parity asserts port-preservation + non-degeneracy, NOT equality to legacy;
`Z_*` defaults are configurable and live-tunable.

**ADR-4 — `refreshing_*` stays `None` + warning; no `TradeTick` subscription.**
Rationale: EXECUTION detection needs trade-volume correlation → a `TradeTick` subscription that breaks
the DOM actor's no-trade precedent (D3/D4). It is a new capability, not a bucket degradation. Rejected:
adding the subscription "just for 3 keys". Consequence: 11/14 stacking keys land honestly; the 3 belong
to the raw-L2 future slice.

**ADR-5 — Parity is against a fresh in-test reference + non-degeneracy, not legacy equality.**
Rationale: the threshold model changed by design, so exact equality to legacy is impossible and the
DOM-style verbatim parity does not apply. Rejected: forcing legacy-equality (would require reverting to
the unsound static constants). Consequence: fresh fixtures/assertions per detector; legacy is a loose
order-of-magnitude cross-check only.

**ADR-6 — State advances only on post-throttle snapshots (delta/age baseline = last published).**
Rationale: keeps the tracker prev and wall-age baseline aligned with the published cadence and fully
deterministic; snapshots (~1s) mostly clear the 0.5s throttle anyway. Rejected: updating state on every
`on_data` including throttled ones — would make the delta baseline depend on throttle skips
inconsistently. Consequence: one clean rule for both actors.

**Accepted deviation (G10, JD Round 3):** the throttle `return` in `WallActor.on_data()`/
`StackingActor.on_data()` fires BEFORE any state update — a snapshot inside the 0.5s throttle window is
skipped in full, not partially applied. For `StackingActor` this means `BucketDeltaTracker.update()`
never sees the skipped snapshot, so any deltas that happened between two skipped snapshots get
COLLAPSED into a single lump delta at the next publish (rather than resolved snapshot-by-snapshot). For
`WallActor` the age dicts (`first_seen`/`last_seen`/`peak_qty`) get the same coarser resolution. Legacy
live WALLS/STACKING detection runs per-tick (~100ms cadence, off the raw trade stream, no 0.5s gate) —
so whenever the backtest input feed arrives faster than 0.5s, this actor's screening-tier delta/age
resolution is coarser than legacy live. This is a DELIBERATE SCREENING-tier tradeoff (Cribado only, not
VALIDATED/paper/testnet/real) consistent with ADR-6's "one clean rule" — not a silent gap, documented
here and in each actor's module docstring so it is a recorded decision rather than an implicit one.

---

## 10. Slice boundaries for sdd-tasks

**PR1 (WallActor, ~250-380 lines):** `wall_actor.py` + `WallInfo` + z-MAD threshold; planner keys +
trust tier + engine_runner append; `test_walls_parity.py` (port-preservation + non-degeneracy + legacy
cross-check + mutation) + `test_walls_determinism.py`; `docs/BACKTEST_INDICATOR_TIERS.md` SCREENING
entry.

**PR2 (StackingActor + BucketDeltaTracker, ~300-420 lines):** `bucket_delta_tracker.py` +
`stacking_actor.py` + `_UNRECOVERABLE_KEYS`/warning; planner keys (all 14) + trust tier +
engine_runner append; `test_bucket_delta_tracker.py` + `test_stacking_parity.py` (11 keys +
`None`-degradation + legacy cross-check) + `test_stacking_determinism.py`;
`docs/BACKTEST_INDICATOR_TIERS.md` SCREENING entry. Chained on PR1 (`stacked-to-main`).

Both PRs are additive-gated; the canonical 22-actor plan and the DOM actor/recorders are untouched.
