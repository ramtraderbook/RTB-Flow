# Exploration: net-positions-backtest-feed

## Current State

`NetPositionsActor` (backend_nautilus/indicators/general/net_positions_actor.py) and
`NetPositionsCalculator` (backend_nautilus/indicators/general/net_positions.py) are fully ported and
parity-tested (test_net_positions_parity.py). The actor is constructed in engine_runner.py:996
(`build_registry_and_actors`) with the comment "When net position REST history is available,
seed_events() is called externally" — **nobody calls it**. `on_start()` (net_positions_actor.py:122)
subscribes to trade ticks/bars and, because `_has_data` is False, calls `_publish_none()`
(net_positions_actor.py:132-133). Result: the 8 `net_*` keys (net_ls_ratio, net_long_pct,
net_short_pct, net_trend_1h, net_trend_4h, net_percentile_7d, net_divergence, timestamp) publish
`None` **always** in Nautilus backtest.

`NetPositionsActor.seed_events(events)` (net_positions_actor.py:139) is a BULK loader: it iterates
the whole list calling `self._calc.feed(ev)` for every event immediately, then publishes. It has
**zero production callers** — same structural feed-seam gap that `liq_*` just had (shipped in
`liq-backtest-seeding`).

Because the keys are silent-dead, they were REMOVED from the generator catalog: combinator.py:715-717
(commented-out `# Net Positions … REMOVED`) and semantic_catalog.yaml (~9946-9947), locked by
tests/test_funding_net_removed_from_catalog.py (asserts `funding_`, `next_funding_`, `net_` prefixes
absent from the semantic catalog). coverage_matrix.py:42 marks the row "ready" but the note says the
feed is unwired → "publishes None always. NOT usable until feed wired w/ sim-time as-of lookup".

## Data source — downloadable, windowed (like OI)

Binance top-trader endpoint `/futures/data/topLongShortPositionRatio`. The REST method ALREADY
EXISTS: `rest_client.py:152 get_top_position_ratio_history(period, limit)` — same endpoint family as
OI's `openInterestHist` (rest_client.py:139). Same ~30-day retention: historically DOWNLOADABLE but
windowed (NOT forward-only like liquidations). It is NOT recorded live; DataDownloader has
`download_oi_history` (data_downloader.py:244) but **no net downloader yet**.

## Precedent — OI as-of lookup is the exact template

`net_positions.py` builds 5m-aligned point-in-time poll series (net_positions.py:60,123);
`net_percentile_7d` / `net_trend_*` are rolling-history — the SAME shape as OI. `OITrackerActor` /
`OILookup` solve the identical problem: load the full recorded parquet range at construction, then
during replay do a sim-time-gated point lookup for the current 5m period only (never ahead of
`tick.ts_event`), with a live parallel entry point (`inject_oi_live`). This maps ~1:1: either a
`NetPositionsLookup` (clone `OILookup`) OR a liq-style `_load_recorded_events()` + `_drain_up_to()`
as-of cursor inside `NetPositionsActor`. LOAD (in `__init__`) ≠ FEED (drain only rows with
`timestamp <= sim_ts_ms`).

## The fidelity boundary — the exact liq_ CRITICAL to avoid

The liq_ change's load-bearing lesson: **scope the load to the replay window**. Sibling actors
already receive `replay_start_ms` at the same construction site (e.g. CVDActor at
engine_runner.py:1007 `_seed_all_from_parquet(replay_start_ms)`). Thread `replay_start_ms` into the
net feed and DROP pre-replay-start rows so `net_*` starts cold like live, and never feed any row with
`timestamp > sim-time`. Bulk `seed_events()` up front would replay the whole range at t=0 — hard
lookahead. That is precisely the CRITICAL the liq_ no-lookahead test guards against.

## Downloader

Add `download_top_position_ratio` to backend/backtest/data_downloader.py by cloning
`download_oi_history` (data_downloader.py:244): swap the endpoint call to
`get_top_position_ratio_history`, write `data/btcusdt/net_positions/YYYY-MM-DD.parquet`
(idempotent, `_validate_parquet` skip). Wire into scripts/download_history.py alongside the OI
download.

## Un-gating

Un-remove `net_` from the generator catalog: restore the entries at combinator.py:715-717 and
semantic_catalog.yaml, and SPLIT tests/test_funding_net_removed_from_catalog.py so `net_` is now
REQUIRED present while `funding_`/`next_funding_` stay absent (funding is out of scope — blocked on a
separate data-source decision). Update coverage_matrix.py:42 note to the wired/as-of status.

## Cache / actor-plan impact

Modifying `NetPositionsActor` source changes `code_hash` → correctly invalidates stale Cribado cache
built against the always-None behavior (expected, idempotent). NO `actor_plan_hash` change:
`NetPositionsActor` is already selected by the planner when `net_*` keys are referenced — no NEW
actor, only internal data behavior changes.

## Test strategy

`data/` is gitignored → the load-bearing no-lookahead test must synthesize its own
`net_positions/YYYY-MM-DD.parquet` fixture in `tmp_path` (mirror test_liq_backtest_feed_asof.py and
test_data_loader_sort_stability_and_gaps.py) and point the loader at it. Two assertions: (1) `net_*`
non-`None` once recorded rows reach sim-time; (2) NO row with `timestamp > sim-time` influences the
published value (fails on bulk seed, passes on as-of cursor). This is non-negotiable.

## Scope judgment

One cohesive change: a downloader + one actor's feed wiring + generator-gate flip + fidelity test.
No new actor, no schema change, no engine_runner data-feed refactor. Estimated size: **Medium**,
within a single ~400-line PR.

## Ready for Proposal

Yes. Design LOCKED: OI-style sim-time as-of lookup (clone `OILookup`/liq cursor), replay-window
scoped via `replay_start_ms`, downloadable-windowed data (~30-day cap stated honestly). `funding_*`
and live net-recording explicitly out of scope.
