# Proposal — nautilus-cache-hash-wallclock-fidelity

## Status

Proposed

## Summary

Close an **active code_hash fidelity gap** in the Nautilus indicator-stream cache and add two
**structural fidelity guarantees** (wall-clock fail-loud, shared-seam canonical-plan guard) that
protect the inviolable invariant: *backtest output must equal live/paper/real output*. Without these
fixes the cache can silently serve stale values after a code change — a "lying backtester" at
screening scale.

## Why

RTB-Flow's most important rule (CLAUDE.md, "Fidelity Backtester ↔ Live/Paper/Real — CORE") is that
the backtester exists to find edge that will later trade with **real money**. If the backtester's
output diverges from live even subtly, the detected edge is illusory and the whole system loses
meaning. Two concrete mechanisms protect this invariant:

1. **Single source of time = exchange sim-time.** `time.monotonic()` / `time.time()` /
   `datetime.now()` are forbidden in any path that shapes published indicator values, signals,
   throttling, windows, or resets.
2. **The Indicator Stream Cache must invalidate via `code_hash`** whenever code that shapes published
   values changes. A cache that serves stale values after such a change is a lying backtester.

A Judgment Day dual review of the cache + replay slice surfaced findings that were then
**independently verified in code** (file:line confirmed):

- **The `code_hash` is incomplete (ACTIVE bug).** `backend_nautilus/backtest/cache.py:137-180`
  `_compute_hash_for_backend_nautilus()` hashes only the three indicator subdirs
  (`indicators/{general,orderflow,technical}`, via `rglob`) plus five named files
  (`bar_snapshot_actor.py`, `engine_runner.py`, `registry/adapter.py`, `data/catalog_helpers.py`,
  `actor_planner.py`). It **omits files that directly shape cached/seeded published values**, so a
  fix or behavior change in those files does **not** bump `code_hash`, and `CacheStorage.exists()` /
  `load()` keep serving the OLD cache forever.
- **Wall-clock fallbacks are latent fidelity traps.** Many calculators carry a silent
  `if sim-time present: use it else: wall-clock` fallback. Today these branches are dead in the
  actor/cache path (guarded + hard-gate tested), but the silent fallback means a *future* actor or
  code path that forgets to inject sim-time will leak wall-clock into cache snapshots **silently**.
- **The full-canonical-plan guard is not enforced at the shared builder seam.**
  `assert_full_canonical_plan()` (`cache_build_core.py:39`) is wired into both cache builders
  (`nautilus_cache.py:331`, `scripts/build_cache_nautilus.py:213`) but **not** into the shared
  builder `build_raw_actors_and_strategy()` (`engine_runner.py:793`). A reduced/arbitrary actor plan
  flowing through that seam under the same `code_hash` / `actor_plan_hash` could produce a poisoned
  cache artifact.

This is a focused, dedicated change. It is **separate from** the already-in-tree change
`nautilus-cache-hash-and-copy-hardening` (which covers snapshot-copy nested isolation and adding
`actor_planner.py` to the hash). That work is done/in-flight; this change addresses a different,
broader set of omitted hash inputs plus two structural guarantees.

## What Changes

### Tier 1 — Fix the active `code_hash` omission (the reason this change exists)

Extend the **named-file list** in `_compute_hash_for_backend_nautilus()`
(`backend_nautilus/backtest/cache.py:137-180`) to include the files that shape cached or
warmup-seeded published values, following the existing ADR-4 discipline (add **specific named
files**, not whole dirs):

- `backend_nautilus/indicators/base_accumulator_actor.py` — base class of 15 of 19 actors (OHLCV,
  BarStats, CVD, Delta, GeneralAccumulators, Trapped, Sweep, Aggressive, PriceLevels, Absorption,
  LevelRejection, OISignals, OITracker, Imbalance, VWAP). It sits at the **top level** of
  `indicators/`, a sibling of the three `rglob`'d subdirs, so it is currently never hashed.
- `backend_nautilus/data/klines.py`, `backend_nautilus/data/klines_1d.py`,
  `backend_nautilus/data/oi_lookup.py` — the OHLCV/OI aggregation that **seeds warmup state** for
  VWAP, vwap_multiperiod, volume_profile, price_levels, bar_stats, OI-tracker, OI-signals (the
  cross-day accumulators warmup exists for).
- `backend_nautilus/backtest/cache_build_core.py` — `replay_one_day()`
  (add_data → sort → clear → run sequencing) and `chunk_with_warmup()` (the warmup-window math
  CLAUDE.md calls *CRÍTICO*). Same bug family, cheap to add.

**Outcome:** any future fix or behavior change in these files bumps `code_hash`, forcing the correct
cache invalidation instead of silently serving stale values.

### Tier 2 — Structural fidelity hardening

- **Wall-clock fail-loud in backtest/cache context.** Convert the silent dead-code wall-clock
  fallbacks into an **enforced structural guarantee**: when sim-time is absent in a backtest/cache
  context, the calculator must **raise** (fail loud) instead of silently using wall-clock. Affected
  calculators include `indicators/general/vwap.py`, `vwap_multiperiod.py`, `orderflow/sweep.py`,
  `aggressive.py`, `trapped.py`, `general/volume_profile.py`, `orderflow/footprint.py`,
  `general/price_levels.py`, and `signals/market_mode.py`. **Live mode legitimately uses
  wall-clock**, so the guard must distinguish backtest/cache context from live — not blanket-remove
  the fallback.
- **Canonical-plan guard at the shared builder seam.** Call `assert_full_canonical_plan()` inside
  `build_raw_actors_and_strategy()` (`engine_runner.py:793`) so that **no path** — including the
  shared builder, not just the two cache builders — can produce a cache artifact with a
  non-canonical / reordered / pruned actor plan under a colliding key.

## Impact

- **One-time cache rebuild (intended consequence).** Adding inputs to `code_hash` changes the hash,
  which correctly invalidates the existing Nautilus cache. The full rebuild is a **major operation
  (~26h+)** that the operator runs himself, only when all bugs are fixed and he decides to run
  backtesting — never as part of this change's merge. The rebuild is the correct, expected outcome,
  not a regression.
- **Affected files:**
  - `backend_nautilus/backtest/cache.py` (the named-file list).
  - Tier 2 calculators (wall-clock guard): `indicators/general/vwap.py`, `vwap_multiperiod.py`,
    `orderflow/sweep.py`, `aggressive.py`, `trapped.py`, `general/volume_profile.py`,
    `orderflow/footprint.py`, `general/price_levels.py`, `signals/market_mode.py`.
  - `backend_nautilus/backtest/engine_runner.py` (`build_raw_actors_and_strategy` guard call).
- **Risk — regressing live wall-clock behavior.** Tier 2's fail-loud guard must NOT break live paper
  trading, where wall-clock is the correct time source. The guard must be context-aware
  (backtest/cache vs. live). Determinism + fidelity gates
  (`backend/tests/test_backtest_determinism.py` and the Nautilus actor/cache hard-gate tests) must
  stay green.
- **No behavioral change to cached values themselves.** Tier 1 only changes *when* the cache
  invalidates; it does not change how values are computed. Tier 2 only changes failure behavior when
  sim-time is missing (today a dead branch) and enforces an already-intended canonical plan.

## Non-Goals (explicitly out of scope)

- **Tier 3 defense-in-depth — deferred.** `build_cache_range_driver.py` `_marker_is_valid()`
  comparing only 3 of 6 cache-key fields (missing `symbol`, `execution_mode`); and adding a
  parquet/catalog **DATA** fingerprint to the cache key. Latent only until multi-symbol support or a
  data re-download. Defer.
- **`_feed_snapshot` shallow-copy** (`nautilus_cache_evaluator.py:263-285`) — a documented,
  benchmark-gated design decision (deep copy added ~20h to screening; evaluation is read-only over
  the registry). **Not a bug. Do not touch.**
- **Synthetic context init at t=0 in the evaluator** — documented behavior. Defer.
- **The separate change `nautilus-cache-hash-and-copy-hardening`** (snapshot-copy nested isolation +
  `actor_planner.py` in the hash, already in the working tree). Related but distinct; do NOT merge
  this change into it.

## Open Questions

- **Tier 2 context detection mechanism.** What is the canonical, already-available signal a
  calculator can read to know it is in a backtest/cache context (e.g. a backtest-mode flag the actor
  receives, or absence-of-`now_ts_ms` being itself the backtest signal)? The design phase must pick
  the existing seam rather than introduce a new `if backtest` branch in indicator logic (CLAUDE.md
  anti-pattern). If no clean context signal exists, Tier 2's canonical-plan guard still lands; the
  wall-clock fail-loud may need a narrower formulation.
