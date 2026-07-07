# Tasks — Nautilus Depth WALLS + STACKING for Screening (Módulo 3.2, Slice 2)

**Change ID:** `nautilus-depth-walls-stacking-screening`
**Delivery:** TWO CHAINED PRs (`auto-chain`, `stacked-to-main`) — PR1 = WALLS, PR2 = STACKING (chained on PR1)
**Test runner:** `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/<file> -v`
**Inputs:** spec (Engram `sdd/nautilus-depth-walls-stacking-screening/spec`, obs #2361) + design (Engram
`sdd/nautilus-depth-walls-stacking-screening/design`, obs #2363)

---

## PR1 — WALLS (stateless membership + sim-time age layer)

Target size: ~250-380 changed lines. Ships and merges to main before PR2 opens (stacked-to-main).

### T1.1 — WallActor + WallInfo + z-MAD threshold module

- **Files:** `backend_nautilus/indicators/depth/wall_actor.py` (new)
- **Satisfies:** spec "Walls Detector Port (PR1)", "Adaptive Z-Score-MAD Threshold Model", "Determinism"
  (walls scenarios); design §3, §5, ADR-1, ADR-3, ADR-6
- **Sequential** (blocks T1.2, T1.3)
- **Work:**
  - `WallInfo` dataclass: `bucket_price, qty, side, first_seen_ns, last_seen_ns, peak_qty`.
  - `WallActor(Actor)`: `_registry`, `_last_publish_s = float("-inf")`, `_bid_walls: dict[float, WallInfo]`,
    `_ask_walls: dict[float, WallInfo]`. `on_start` subscribes ONLY to `DataType(BucketedDepthSnapshot)`
    via `subscribe_data`. No `TradeTick` subscription.
  - Module-level constants: `WALL_MAD_EPSILON=0.01`, `Z_WALL=2.0`, `Z_THICK=1.5`, `MIN_POPULATION=2`
    (design §5 table). Must NOT reference `WALL_THRESHOLD_ABS` anywhere.
  - `on_data`: sim-time throttle on `data.ts_event / 1e9` vs `_last_publish_s`
    (`DEPTH_INDICATOR_THROTTLE_S = 0.5`, same constant as `depth_actor.py`) — no `time.time()`/
    `monotonic()`/`datetime.now()` anywhere in the decision path. State (age dicts, `_last_publish_s`)
    advances ONLY on post-throttle snapshots (ADR-6).
  - Per-side z-MAD: `median = statistics.median(qtys)`, `mad = median(|q-median|)`,
    `sigma_eq = max(1.4826*mad, WALL_MAD_EPSILON)`, `z = (qty-median)/sigma_eq`; wall if `z >= Z_WALL`;
    if side population `< MIN_POPULATION` → no walls that side.
  - Update `_bid_walls`/`_ask_walls` with sim-time `data.ts_event` stamps: update-or-create per current
    wall bucket (`last_seen_ns`, `peak_qty = max`, `first_seen_ns` preserved), drop buckets no longer
    above threshold. No reappear-grace/stale-clean heuristics (documented deviation, ADR-1).
  - `thick_wall_bid`/`thick_wall_ask`: 3+ **consecutive $100 buckets** with `z >= Z_THICK`.
  - Publish all 13 keys via `registry.set()`: `bid_walls`, `ask_walls`, `bid_wall_count`,
    `ask_wall_count`, `bid_wall_near_price`, `ask_wall_near_price`, `nearest_bid_wall`,
    `nearest_ask_wall`, `wall_dominant`, `thick_wall_bid`, `thick_wall_ask`, `wall_total_bid_qty`,
    `wall_total_ask_qty`. Lists sorted by bucket price (bids desc, asks asc).
- **Done when:** module imports clean; manual smoke instantiation publishes all 13 keys on a synthetic
  snapshot with no exceptions. (Full validation deferred to T1.2/T1.3 tests.)

### T1.2 — Planner + engine_runner wiring for WallActor

- **Files:** `backend_nautilus/backtest/actor_planner.py`, `backend_nautilus/backtest/engine_runner.py`
- **Satisfies:** spec "Additive/Gated Actor Planning, SCREENING-Only Trust Tier" (walls scenarios);
  design §7 (planner collision fix), ADR-1
- **Sequential** (depends on T1.1; blocks T1.3 parity test)
- **Work:**
  - `actor_planner.py`: add `_WALL_ACTOR_KEYS: frozenset[str]` with all 13 wall keys.
  - In `_actors_for_ref` (around line 300-310), add an explicit check for `key in _WALL_ACTOR_KEYS` →
    `{"WallActor"}`, positioned **at the same place as the `_DOM_ACTOR_KEYS` check (line 307), i.e.
    BEFORE** the `ref.module == DEPTH_MODULE or _has_any_prefix(key, _DEPTH_PREFIXES)` carve-out at
    line 310. This is load-bearing: `_DEPTH_PREFIXES` (line 370) contains `nearest_`, which would
    otherwise wrongly intercept `nearest_bid_wall`/`nearest_ask_wall` before the explicit wall-key
    check runs.
  - Extend `actor_trust_tiers` (or equivalent map): `WallActor` → `"SCREENING"`.
  - Append `WallActor` to the canonical plan only when pulled in by `_actors_for_ref` — mirror the
    existing block around lines 282-284 that appends `DepthSnapshotActor`. Do NOT add `WallActor` to
    `FULL_ACTOR_ORDER`.
  - `engine_runner.py`: add one conditional append mirroring line ~1020:
    `if actor_plan is not None and "WallActor" in set(actor_plan.actors): actors.append(WallActor(registry=registry))`.
  - Add planner unit test(s) in the existing planner test file (or new
    `backend_nautilus/tests/test_actor_planner_walls.py`):
    1. non-depth strategy plan unchanged (no `WallActor`).
    2. a strategy referencing only `nearest_bid_wall` pulls in `WallActor` (regression guard for the
       `_DEPTH_PREFIXES` collision — this is the test the design explicitly calls out).
    3. canonical 22-actor plan byte-identical for a non-depth build.
- **Done when:** `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_actor_planner_walls.py -v`
  (or wherever the new tests land) passes, including the `nearest_bid_wall` collision-guard case.

### T1.3 — Walls parity + determinism tests + docs

- **Files:** `backend_nautilus/tests/test_walls_parity.py` (new), `backend_nautilus/tests/test_walls_determinism.py`
  (new), `docs/BACKTEST_INDICATOR_TIERS.md`
- **Satisfies:** spec "Structural Parity on Real Data (Hard-Blocking)" (walls scenarios), "Determinism"
  (walls scenarios), "Documentation Reflects SCREENING-Only Coverage" (walls); design §6, §9 ADR-5
- **Sequential** (depends on T1.1, T1.2)
- **Work:**
  - `test_walls_parity.py` against the real fixture `fixtures/data/btcusdt/depth_snapshots/2026-03-19.parquet`
    (reuse the DOM slice's loader path via `bucketed_depth_from_df`/`make_instrument`):
    1. **Port-preservation:** actor output == a fresh in-test z-MAD reference (section-5 formula
       re-implemented independently in the test, not imported from `wall_actor.py`), per key,
       `math.isclose(rel_tol=1e-9)` on qtys, exact match on bucket-floor prices. Assert the actor
       WRITES the 13 registry keys via `on_data` (producer check, not just consumer read-back).
    2. **Non-degeneracy:** on the real window, `0 < bid_wall_count < n_buckets_bid_side` and
       `0 < ask_wall_count < n_buckets_ask_side` on typical rows (not all-flagged, not zero-flagged);
       `wall_dominant`/`wall_total_*_qty` internally consistent with the wall set.
    3. **Legacy cross-check (loose):** drive legacy `WallDetector` (`backend/indicators/depth/walls.py`)
       on the same bucketed dicts with `time.time()` monkeypatched to return `ts_event`-derived
       seconds; assert only same-order-of-magnitude wall counts (documented tolerance) — NOT exact
       equality (ADR-5).
    4. **Mutation test:** monkeypatch `_bucket` to use a `$250` bucket size → assert the parity test
       hard-fails (teeth check, DOM idiom).
  - `test_walls_determinism.py`: run the walls actor pipeline twice over the same fixed window, assert
    every published wall key is byte-identical between run 1 and run 2 (mirror `test_dom_determinism.py`
    shape).
  - `docs/BACKTEST_INDICATOR_TIERS.md`: add a SCREENING-only entry for the 13 wall keys noting
    bucket-floor (not exact-price) granularity and pointing to the raw-L2 recorder as the future
    exact-price upgrade path.
- **Done when:**
  `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_walls_parity.py backend_nautilus/tests/test_walls_determinism.py -v`
  passes, including the mutation-test hard-fail assertion, and the docs entry is present.

**PR1 review workload:** ~250-380 changed lines across `wall_actor.py`, `actor_planner.py` diff,
`engine_runner.py` diff, two new test files, one docs diff. No auth/security/payments path touched.

---

## PR2 — STACKING (stateful BucketDeltaTracker) — chained on PR1

**Status: DONE.** All four tasks (T2.1-T2.4) implemented on branch
`feat/nautilus-depth-stacking-screening` (off `origin/master`, PR1 already
merged). Sequential work-unit commits: `a1d4830` (T2.1), `4bd6699` (T2.2),
`8195b10` (T2.3), `e3e8b7f` (T2.4). Not pushed / no PR opened yet.

Target size: ~300-420 changed lines. Opens against PR1's branch (stacked-to-main): PR1 must be merged
to main (or PR2 rebased onto PR1's merge) before PR2 review completes.

### T2.1 — BucketDeltaTracker (standalone stateful component) — [x] DONE

- **Files:** `backend_nautilus/indicators/depth/bucket_delta_tracker.py` (new)
- **Satisfies:** spec "Stacking Detector Port (PR2)" (tracker shape), "Determinism" (BucketDeltaTracker
  sim-time scenario); design §4.1, ADR-2
- **Sequential** (blocks T2.2)
- **Work:**
  - `BucketDelta` frozen dataclass: `bucket_price: float, side: str, qty_delta: float, curr_qty: float`.
  - `BucketDeltaTracker`: `_prev_bid: dict[float, float]`, `_prev_ask: dict[float, float]`,
    `_initialized: bool = False`.
  - `update(bid: dict[float, float], ask: dict[float, float]) -> list[BucketDelta]`:
    - first call: seed `_prev_bid`/`_prev_ask` from the input, set `_initialized = True`, return `[]`
      (mirror legacy `BookTracker._initialized` idiom).
    - subsequent calls: `qty_delta = curr - prev` per bucket per side (missing-in-prev treated as
      `prev=0.0`); emit ONLY `qty_delta > 0` entries; emit in **sorted bucket-price order** (stable);
      then `prev = curr` (full replace, not merge).
  - NO trade buffer, NO `BookChange` dataclass, NO EXECUTION/PULLING classification — explicitly scoped
    out (ADR-2). Tracker holds NO timestamps of its own — pure function of `(prev_state, current_snapshot)`.
  - Unit tests in `backend_nautilus/tests/test_bucket_delta_tracker.py`:
    1. first call seeds and returns `[]`.
    2. positive deltas emitted, negative/zero deltas NOT emitted.
    3. emission order is sorted by bucket price regardless of input dict iteration order.
    4. delta baseline is always the previously-forwarded snapshot (i.e. calling `update` with the same
       input twice in a row after the first call yields all-zero deltas → empty list on the second call).
- **Done when:**
  `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_bucket_delta_tracker.py -v`
  passes all 4 cases.

### T2.2 — StackingActor + None-degradation for refreshing_* keys — [x] DONE

- **Files:** `backend_nautilus/indicators/depth/stacking_actor.py` (new)
- **Satisfies:** spec "Stacking Detector Port (PR2)" (all scenarios), "Adaptive Z-Score-MAD Threshold
  Model" (stacking scenarios), "Determinism" (stacking scenarios); design §4.2-§4.4, ADR-4, ADR-6
- **Sequential** (depends on T2.1; blocks T2.3)
- **Work:**
  - `StackingEvent` dataclass: `bucket_price, side, qty_added, ts_event_ns, significant`.
  - `StackingActor(Actor)`: `_registry`, `_last_publish_s = float("-inf")`, `_tracker = BucketDeltaTracker()`,
    `_events: deque[StackingEvent] = deque(maxlen=2000)`, `_warned = False`. `on_start` subscribes ONLY
    to `DataType(BucketedDepthSnapshot)`. No `TradeTick` subscription anywhere in the class.
  - Module-level constants: `Z_SIG=2.0`, `SIG_FLOOR_BTC=0.5`, `WINDOW_SECONDS=300` (5-min window).
  - `on_data` (post-throttle only, same `DEPTH_INDICATOR_THROTTLE_S=0.5` sim-time throttle idiom as
    walls/DOM — state advances only on post-throttle snapshots, ADR-6):
    1. `deltas = self._tracker.update(bid, ask)` from the current snapshot's bucket dicts.
    2. Significance: per delta, `z = (qty_added - median)/sigma_eq` over the current snapshot's
       positive-delta population per side; `significant = z >= Z_SIG`, with absolute floor
       `SIG_FLOOR_BTC` fallback when the positive-delta population `< MIN_POPULATION` (reuse the same
       constant from `wall_actor.py` or redefine locally per design — do not silently diverge).
       Append `StackingEvent` per delta with `ts_event_ns = data.ts_event`.
    3. Window eviction on **sim-time only**: `cutoff_ns = data.ts_event - WINDOW_SECONDS * 1e9`; view =
       `[e for e in self._events if e.ts_event_ns >= cutoff_ns]`. NEVER `time.monotonic()`/`time.time()`/
       `datetime.now()`.
    4. Compute + publish the 11 recoverable keys over the window view: `stacking_bid_volume_5m`,
       `stacking_ask_volume_5m`, `stacking_bid_count_5m`, `stacking_ask_count_5m`, `stacking_dominant`,
       `stacking_significant_last`, `stacking_near_price`, `stacking_zones`, `stacking_direction_signal`,
       `sat_on_bid`, `sat_on_offer`. Zones keyed by `_bucket(price)`; lists sorted by price.
       `stacking_near_price`/`sat_on_*` derived from `data.mark_price` (no legacy `set_price()` wiring).
    5. Publish the 3 `refreshing_*` keys (`refreshing_levels`, `refreshing_active`, `refreshing_side`) as
       `None` via the `_UNRECOVERABLE_KEYS` idiom copied from `depth_actor.py`, firing the one-time
       coverage warning on first read:
       `_UNRECOVERABLE_KEYS = ("refreshing_levels", "refreshing_active", "refreshing_side")` +
       `_COVERAGE_WARNING` string per design §4.3.
- **Done when:** module imports clean; manual smoke instantiation publishes all 14 keys (11 real + 3
  `None`) across two consecutive synthetic snapshots with no exceptions. (Full validation in T2.3.)

### T2.3 — Planner + engine_runner wiring for StackingActor — [x] DONE

- **Files:** `backend_nautilus/backtest/actor_planner.py`, `backend_nautilus/backtest/engine_runner.py`
- **Satisfies:** spec "Additive/Gated Actor Planning, SCREENING-Only Trust Tier" (stacking scenarios);
  design §7
- **Sequential** (depends on T2.2; blocks T2.4)
- **Work:**
  - Add `_STACKING_ACTOR_KEYS: frozenset[str]` with **all 14** stacking keys (11 recoverable + the 3
    `refreshing_*` keys — all 14 must route to `StackingActor`, per design, so a strategy referencing
    `refreshing_active` gets an honest `None` rather than falling into "unsupported").
  - In `_actors_for_ref`, add the explicit `key in _STACKING_ACTOR_KEYS` check at the **same position**
    as the `_WALL_ACTOR_KEYS`/`_DOM_ACTOR_KEYS` checks — BEFORE the `_DEPTH_PREFIXES` carve-out. Load-
    bearing: `_DEPTH_PREFIXES` contains `sat_` and `stacking_`, which would otherwise intercept
    `sat_on_bid`/`sat_on_offer`/`stacking_*` before the explicit stacking-key check runs.
  - Extend `actor_trust_tiers`: `StackingActor` → `"SCREENING"`.
  - Append `StackingActor` to the plan only when pulled in — same conditional-append pattern as
    `DepthSnapshotActor`/`WallActor`. Not in `FULL_ACTOR_ORDER`.
  - `engine_runner.py`: add the second conditional append:
    `if actor_plan is not None and "StackingActor" in set(actor_plan.actors): actors.append(StackingActor(registry=registry))`.
  - Extend the planner test file from T1.2 (or the equivalent stacking test file) with:
    1. non-depth strategy plan still unchanged.
    2. a strategy referencing only `sat_on_bid` pulls in `StackingActor` (collision-guard regression
       test for the `sat_` prefix).
    3. a strategy referencing only `refreshing_active` pulls in `StackingActor`, NOT `set()`
       (unsupported) — this is the specific "honest None, not unsupported" behavior the design calls
       out.
    4. canonical 22-actor plan byte-identical for a non-depth build (repeat/extend T1.2's case 3 to
       cover both new actors together).
- **Done when:**
  `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_actor_planner_walls.py -v`
  (or wherever these tests land, extended with the stacking cases) passes, including the `sat_on_bid`
  and `refreshing_active` collision-guard cases.

### T2.4 — Stacking parity + determinism tests + docs — [x] DONE

- **Files:** `backend_nautilus/tests/test_stacking_parity.py` (new),
  `backend_nautilus/tests/test_stacking_determinism.py` (new), `docs/BACKTEST_INDICATOR_TIERS.md`
- **Satisfies:** spec "Structural Parity on Real Data (Hard-Blocking)" (stacking scenarios),
  "Determinism" (stacking scenarios), "Documentation Reflects SCREENING-Only Coverage" (stacking);
  design §6, §9 ADR-5
- **Sequential** (depends on T2.1, T2.2, T2.3)
- **Work:**
  - `test_stacking_parity.py` against the same real fixture
    (`fixtures/data/btcusdt/depth_snapshots/2026-03-19.parquet`):
    1. **Port-preservation:** the 11 recoverable keys == a fresh in-test bucket-delta + z-MAD reference
       (re-implemented independently in the test) over the same window, same tolerances as walls.
       Producer check on all 11 keys (assert `on_data` writes them via `registry.set()`, not just a
       read-back).
    2. **`None`-degradation:** the 3 `refreshing_*` keys == `None` at every timestamp across the window,
       AND the coverage warning fires at least once (mirror DOM's `test_three_unrecoverable_keys`).
    3. **Legacy cross-check (loose):** drive legacy `StackingDetector`
       (`backend/indicators/depth/stacking.py`) with `time.time()` monkeypatched to `ts_event`-derived
       seconds, fed a minimal `BookChange` list synthesized from `BucketDeltaTracker` deltas
       (`delta > 0` → a `STACKING`-classified change; no `EXECUTION` changes are synthesized, so legacy's
       `refreshing_*` naturally stays empty). Compare only the delta-derived keys; explicitly document
       the `refreshing_*` divergence as by-design, not a failure.
    4. **`BucketDeltaTracker` integration check:** confirm the actor's per-snapshot delta stream matches
       calling `BucketDeltaTracker.update()` directly on the same two consecutive snapshots (cross-check
       against T2.1's unit tests, not a duplicate of them).
  - `test_stacking_determinism.py`: run the full stacking actor pipeline (actor + tracker + window) twice
    over the same fixed window/date range, assert every published stacking key — including the 3 `None`
    keys and the window/zone boundaries — is byte-identical between run 1 and run 2. This test exercises
    the STATEFUL path (accumulated tracker state + 5-min window), stronger than PR1's stateless-per-
    snapshot determinism test.
  - `docs/BACKTEST_INDICATOR_TIERS.md`: add a SCREENING-only entry for the 11 recoverable stacking keys
    (bucket-floor price caveat) AND explicitly list `refreshing_levels`, `refreshing_active`,
    `refreshing_side` as resolving to `None` in backtest/Cribado with the reason (no trade-volume
    correlation / EXECUTION detection, no `TradeTick` subscription).
- **Done when:**
  `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_stacking_parity.py backend_nautilus/tests/test_stacking_determinism.py -v`
  passes, including the `None`-degradation + coverage-warning assertions, and the docs entry lists all
  3 `refreshing_*` keys explicitly.

**PR2 review workload:** ~300-420 changed lines across `bucket_delta_tracker.py`, `stacking_actor.py`,
`actor_planner.py` diff, `engine_runner.py` diff, three new test files, one docs diff. Chained on PR1
(`stacked-to-main`) — do not open until PR1 is merged to main.

---

## Cross-cutting guardrails (apply to both PRs)

- **Fidelity (CLAUDE.md CORE):** no `if backtest_mode:` branch inside `WallActor`/`StackingActor`/
  `BucketDeltaTracker` logic; sim-time (`data.ts_event`) is the only time source in the decision path of
  both actors and the tracker.
- **Do NOT touch:** `DepthSnapshotActor` (`depth_actor.py`), the DOM recorder(s), `FULL_ACTOR_ORDER`, or
  any DOM key/test. This slice is purely additive.
- **No exact-price walls/stacking, no promotion path** — both actors stay `SCREENING`-tier only; no code
  path in either PR may emit or imply `VALIDATED`.
- **No new subscriptions beyond `BucketedDepthSnapshot`** in either actor — a `TradeTick` subscription
  anywhere in `wall_actor.py`, `stacking_actor.py`, or `bucket_delta_tracker.py` is a spec violation.

---

## Sequencing summary

```
PR1: T1.1 -> T1.2 -> T1.3            (sequential; merges to main)
PR2 (after PR1 merged): T2.1 -> T2.2 -> T2.3 -> T2.4   (sequential; chained on PR1)
```

No task within either PR can run in parallel with another task in the same PR — each depends on the
previous (actor code before planner wiring before parity/determinism tests). PR2's T2.1
(`BucketDeltaTracker`) has no dependency on PR1's walls code and could theoretically start once PR1 is
merged without waiting on nothing else, but per `stacked-to-main` the PR2 branch itself is sequenced
after PR1 merges.
