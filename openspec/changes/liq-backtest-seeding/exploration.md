# Exploration: liq-backtest-seeding

## Current State

`LiquidationActor` (backend_nautilus/indicators/orderflow/liquidations_actor.py) and `LiquidationCalculator` (backend_nautilus/indicators/orderflow/liquidations.py, 145 flat `liq_*` keys) are fully ported and parity-tested (test_liquidation_parity.py, synthetic 2000-event byte-exact vs legacy). `LiquidationActor` is registered in `FULL_ACTOR_ORDER` (actor_planner.py:64) and wired into both actor-build paths of engine_runner.py (build_registry_and_actors:1154, build_raw_actors_and_strategy:1484) — **no new actor needed**, this is a pure data-feed wiring gap.

`LiquidationActor.seed_events(events: list[dict])` (liquidations_actor.py:135) is a BULK loader — it iterates the whole list and calls `self._calc.add_liquidation(ev)` for every event immediately, then publishes. It has **zero production callers** (engine_runner.py:1158 comment: "When liquidation Parquet is available, seed_events() is called externally" — nobody calls it). Confirmed by `test_liq_regated_in_nautilus.py` (RED→GREEN test asserting the generator gate rejects `liq_*`) and `nautilus_indicator_gate.py:35` (`_UNSUPPORTED_INDICATOR_PREFIXES = ("liq_",)`).

`DataLoader.load_liquidations()` / `iter_liquidations_by_day()` (data_loader.py:221-262) read `data/{symbol}/liquidations/YYYY-MM-DD.parquet` (written by `backend/recorder/liquidation_recorder.py`), day-chunked, **sorted ascending by timestamp within each day** (stable `mergesort`, matching the convention used for aggTrades/depth/OI in the same file). `has_liquidations()` (data_loader.py:264) checks file existence. All three have **zero callers** anywhere in the codebase outside their own tests (`test_data_loader_sort_stability_and_gaps.py`).

`LiquidationCalculator.add_liquidation(data: dict)` (liquidations.py:262) is **inherently streamable**: it accepts ONE event dict at a time (`timestamp`, `price`, `quantity`, `side`), updates `deque`s keyed by *event* timestamp (`ts_s`), recomputes rolling windows (`_windows[tf]`, maxlen 5000, pruned by `_prune_window` against `now_ts_s`), and a 60s cascade buffer (`_cascade_buffer`, pruned by `_prune_cascade_buffer`). There is no bulk-only assumption in the calculator itself — the bulk-ness lives entirely in `seed_events()`'s calling pattern (a `for` loop with no timing gate).

## The central fidelity risk — confirmed

`seed_events()` calling `add_liquidation()` for ALL events up front (regardless of when the actor is invoked relative to sim-time) means every window/percentile/cascade calculation inside the calculator would see events **from the entire backtest range at t=0** — a hard lookahead/future-data leak. This is explicitly called out in `coverage_matrix.py:56` ("NOT usable until feed wired w/ sim-time as-of ordering") and is why the generator gate re-blocks `liq_*` (`nautilus_indicator_gate.py:9-13`).

## Precedent found: OITrackerActor is the exact template to copy

`OITrackerActor` (backend_nautilus/indicators/general/oi_tracker_actor.py) solves the IDENTICAL problem for OI history (a recorded, REST-polled, parquet-backed external time series) and is the strongest precedent in the codebase:

1. **`OILookup`** (backend_nautilus/data/oi_lookup.py) loads the ENTIRE OI parquet range into an in-memory `dict[ts_ms, float]` at construction (`OILookup.__init__`, oi_lookup.py:78). Loading the full range into memory is fine — the fidelity boundary is not about what's resident in RAM, it's about what's fed into the *calculator's internal rolling state*.
2. `OITrackerActor.on_start()` calls `_seed_from_oi_lookup()` which pre-fills the tracker's deques **only up to `date_from_ms`** (warmup window, 7 days back) — never touching data past the replay start.
3. During replay, `on_trade_tick()` (oi_tracker_actor.py:242) computes the current 5m period from `tick.ts_event`, then does a **point lookup** `self._oi_lookup.get(period_ms)` for THAT period only, pushes it into the tracker deques, and republishes. It never looks ahead of `tick.ts_event`.
4. Live mode has a parallel `inject_oi_live()` entry point (oi_tracker_actor.py:312) that live REST polling calls directly — same downstream `_compute_indicators()`, proving the "one calculator, two feed paths (backtest parquet vs live REST/WS)" pattern already exists and is accepted in this codebase.

This pattern is directly transferable to liquidations, with one adaptation: OI is a single value per 5-minute period (point lookup suffices); liquidations are **irregular, potentially-multiple-per-tick events** (forceOrder can fire several times between two aggTrade ticks), so the correct analog is a **sorted-array cursor**, not a dict point-lookup:

- Build a `LiquidationCursor`-style structure at actor construction: load `DataLoader.load_liquidations()` (already sorted ascending, day-concatenated) once into memory as a list/array of event dicts (or a pre-sorted DataFrame), keep an integer index `_next_idx = 0`.
- In `on_trade_tick(tick)`: compute `sim_ts_ms = tick.ts_event // 1_000_000`; while `_next_idx < len(events) and events[_next_idx]["timestamp"] <= sim_ts_ms`: call `self._calc.add_liquidation(events[_next_idx])`; `_next_idx += 1`. Then proceed with the existing throttled publish.
- This guarantees **monotonic, sim-time-gated consumption** — no event is ever fed to the calculator before sim-time reaches its timestamp — with O(1) amortized cost per tick (single forward-moving pointer, never re-scanned), matching the "cursor over a day-sorted parquet iterator" shape the task description anticipated.
- A day-chunked warmup window (analogous to OI's 7-day pre-seed) is NOT applicable here in the same way: liquidations have no meaningful "seed before start" concept (the calculator's own deques are event-count-bounded, not time-bounded pre-fill) — the cursor naturally starts at `_next_idx=0` for the replay's own date range. If a backtest ever needs pre-replay-window liquidation warmup (matching the `load_agg_trades_before` pattern, data_loader.py:49), that would be a separate follow-up, not required for `liq_*` to stop publishing `None`.

## Alternative considered: CustomData + engine.add_data() (depth-style)

`add_depth_data_to_engine()` (engine_runner.py:1582) shows the OTHER existing precedent: wrap each `BucketedDepthSnapshot` in `CustomData(data_type=DataType(BucketedDepthSnapshot), data=d)` and call `engine.add_data(wrapped, client_id=ClientId("BINANCE"), sort=False)` — the native `BacktestEngine`/`DataEngine` then interleaves and dispatches these sim-time-ordered against ticks/bars automatically, and the actor would receive them via `subscribe_data()`/`on_data()` (the `FlowEmaActor` message-bus pattern, engine_runner.py:1024-1031, is the actor-side precedent for `on_data`).

This is architecturally "more native" (delegates ordering entirely to the Nautilus engine) but is materially more machinery for this problem: it requires defining a `LiquidationEvent` custom `Data` type, wiring `engine.add_data()` calls per day (mirroring `feed_depth_for_day_if_active`), and switching `LiquidationActor` from tick-driven point consumption to `on_data()` dispatch — while `LiquidationActor` already subscribes to `TradeTick` for its own throttled publish cadence, so a manual cursor keyed off the SAME already-subscribed tick stream is strictly less code and touches zero `engine_runner.py`/data-feed plumbing.

**Recommendation: OITrackerActor-style in-actor cursor (Option A).** Effort: Low-Medium. No new actor, no engine_runner wiring changes, no CustomData type, no cache/actor_plan structural change (LiquidationActor already in FULL_ACTOR_ORDER) — only:
1. `LiquidationActor.__init__`: accept a data_dir-driven pre-loaded, sorted event list (or lazy-load in `on_start()`, mirroring `OILookup` construction timing) + cursor index.
2. `LiquidationActor.on_trade_tick`: drain the cursor before the existing throttle logic.
3. Delete/repurpose `seed_events()` bulk API (or keep it ONLY for tests/live-injection semantics, analogous to `inject_oi_live`) — a live equivalent (`inject_liquidation_live(event)`) would be the WS-forceOrder-driven counterpart, calling `self._calc.add_liquidation(ev)` directly, no cursor needed (live has no lookahead risk by construction).

## Un-gating

Once wired: remove `"liq_"` from `_UNSUPPORTED_INDICATOR_PREFIXES` in `backend/generator/nautilus_indicator_gate.py:35`, update its module docstring (lines 9-13) which currently documents the exact bug this change fixes. Invert `backend_nautilus/tests/test_liq_regated_in_nautilus.py` (currently asserts `liq_cascade_active` IS flagged unsupported — after the fix it should assert it is NOT flagged, mirroring `test_supported_indicator_is_not_flagged`). Update `coverage_matrix.py:56` notes string (currently: "the forceOrder feed is NOT wired... publishes None ALWAYS... Re-gated OFF") to reflect the new wired/as-of status; `test_coverage_matrix.py` and `test_coverage_matrix_doc.py` will need corresponding updates if they assert on that notes text.

**Do NOT also un-gate `net_*`/`funding_*`** in the same change — those have the IDENTICAL "actor ported, feed seam never wired" pattern (coverage_matrix.py:41-42, `NetPositionsActor`/`FundingActor`) and are explicitly noted in scope-comparison, but they depend on different data sources (topLongShortPositionRatio REST history, markPrice) that aren't part of this change's confirmed facts. Flag them as a natural, structurally-identical follow-up using the same cursor pattern, but out of scope here.

## Cache / actor-plan impact

`code_hash` (backend_nautilus/backtest/cache.py:272, `_code_hash`) is computed from the indicator source directory tree (`_compute_hash_for_backend_nautilus`). Modifying `LiquidationActor`'s source (adding cursor logic) WILL change `code_hash`, correctly invalidating any stale Cribado cache entries that were built against the old (always-None) actor behavior — this is expected, desired cache-invalidation behavior, not a risk. No `actor_plan_hash` impact since `LiquidationActor` is already in `FULL_ACTOR_ORDER` (actor_planner.py:64) and already selected by the planner whenever `liq_*` keys are referenced (test_actor_planner.py:358-369) — the planner's actor-selection mapping doesn't change, only the actor's internal data behavior does.

## Test strategy

`test_liquidation_parity.py` already has a synthetic forceOrder event generator (`_gen_synthetic_liq_events`, lines 43-60, seeded RNG, byte-exact vs legacy `LiquidationTracker`) reusable as fixture data for a new backtest-level test. Since `data/` is gitignored (no real parquet in the worktree), the new test must synthesize its own `liquidations/YYYY-MM-DD.parquet` fixture in a `tmp_path` (mirroring `test_data_loader_sort_stability_and_gaps.py`'s pattern of writing throwaway parquet files under `tmp_path` and pointing `DataLoader(data_dir=tmp_path)` at them) rather than relying on real recorded data. Two required test classes:

1. **Non-None assertion**: with a synthetic liquidations parquet + a synthetic aggTrades replay window covering it, run a short Nautilus backtest (or drive `LiquidationActor.on_trade_tick` directly with synthetic `TradeTick`s) and assert `liq_cascade_active`/`liq_total_count_5m`/etc. are non-None once events have occurred.
2. **As-of / no-lookahead assertion**: place synthetic liquidation events with timestamps AFTER a checkpoint tick; assert the registry snapshot taken via a tick BEFORE that timestamp does NOT reflect those future events (i.e. `liq_total_count_5m` at tick N excludes events dated > tick N's `ts_event`). This is the fidelity-critical regression test — it should fail against the naive `seed_events()` bulk-load and pass against the cursor design.

## Scope judgment

This is **one cohesive change** — a single actor's data-feed wiring plus its generator-gate flip plus the fidelity-proving test. No new actor, no schema change, no cross-cutting engine_runner refactor (assuming Option A). Estimated size: **Medium** (one actor file rewrite, one gate file + one test file flip, one new fidelity test file, coverage_matrix.py notes update) — well within a single PR, likely under the 400-line review budget.

## Risks

- **Central risk (must get right)**: any implementation that re-introduces bulk/eager consumption (e.g. loading all events in `on_start()` and calling `add_liquidation()` for all of them immediately instead of gating by `on_trade_tick`'s `sim_ts_ms`) silently reintroduces the exact lookahead bug this change exists to fix — the as-of no-lookahead test (test strategy #2 above) is the load-bearing regression guard and must not be skipped or weakened.
- Only ~2 days of real liquidation data currently recorded — real end-to-end validation against production data is thin; synthetic fixtures carry the test burden until more forceOrder history accumulates.
- Coupling risk: `coverage_matrix.py`, `test_coverage_matrix.py`, `test_coverage_matrix_doc.py`, `nautilus_indicator_gate.py`, and `test_liq_regated_in_nautilus.py` all encode the CURRENT "liq_* is gated" fact in prose/assertions — all five must be updated consistently or CI will show a contradictory state (gate says supported, doc/matrix says not, or vice versa).
- No mechanism yet exists for pre-replay-window liquidation warmup (unlike `load_agg_trades_before` for aggTrades) — if a strategy needs `liq_*` history available at t=0 of a backtest window (not just accumulating from empty), that's an explicit non-goal here and should be called out as deferred, not silently assumed solved.

## Ready for Proposal

Yes. The design decision (in-actor cursor over pre-loaded sorted events, OITrackerActor-style) is well-precedented in this exact codebase, the blast radius is contained to one actor + gate + tests, and the fidelity-critical acceptance criterion (no-lookahead test) is concretely specifiable. Recommend proceeding straight to `sdd-propose` with the OITrackerActor-cursor design as the chosen approach (not the CustomData/engine.add_data route), and to explicitly scope out `net_*`/`funding_*` re-wiring as a separate future change despite being structurally identical.

> Source: materialized from Engram observation #2801 (`sdd/liq-backtest-seeding/explore`) — the explore agent could not write this file directly.
