# Delta for Nautilus Cache Contract

This change is TIER-1-ONLY for this capability: it closes the active `code_hash` omission. It
does not change how cached values are computed, only when the cache invalidates.

## ADDED Requirements

### Requirement: code_hash Covers Every File That Shapes Cached or Warmup-Seeded Published Values

`_compute_hash_for_backend_nautilus()` (`backend_nautilus/backtest/cache.py`) MUST include, as
named-file inputs (per ADR-4: specific named files, not whole directories), every file that
directly shapes cached or warmup-seeded published indicator values. In addition to the existing
named files (`bar_snapshot_actor.py`, `engine_runner.py`, `registry/adapter.py`,
`data/catalog_helpers.py`, `actor_planner.py`) and the three `rglob`'d indicator subdirs
(`indicators/{general,orderflow,technical}`), the hash MUST also include:

- `backend_nautilus/indicators/base_accumulator_actor.py` — the base class for 15 of 19 actors
  (OHLCV, BarStats, CVD, Delta, GeneralAccumulators, Trapped, Sweep, Aggressive, PriceLevels,
  Absorption, LevelRejection, OISignals, OITracker, Imbalance, VWAP). It is a top-level sibling of
  the `rglob`'d subdirs and is therefore never hashed today.
- `backend_nautilus/data/klines.py`, `backend_nautilus/data/klines_1d.py`,
  `backend_nautilus/data/oi_lookup.py` — OHLCV/OI aggregation that seeds warmup state for VWAP,
  vwap_multiperiod, volume_profile, price_levels, bar_stats, OI-tracker, and OI-signals.
- `backend_nautilus/backtest/cache_build_core.py` — `replay_one_day()` (add_data → sort → clear →
  run sequencing) and `chunk_with_warmup()` (the cross-day warmup-window math).

A content change to any of these files MUST change the returned `code_hash`, so
`CacheStorage.exists()` / `load()` treat previously-cached days as a MISS and trigger rebuild
instead of silently serving stale values.

#### Scenario: Modifying base_accumulator_actor.py invalidates the cache

- GIVEN a cached day whose `code_hash` was computed before a change to
  `backend_nautilus/indicators/base_accumulator_actor.py`
- WHEN `_compute_hash_for_backend_nautilus()` is called after the change
- THEN the returned `code_hash` differs from the previously cached value
- AND `dates_missing_in_cache()` treats that day as a MISS, triggering rebuild

#### Scenario: Modifying data/klines.py invalidates the cache

- GIVEN a cached day whose `code_hash` was computed before a change to
  `backend_nautilus/data/klines.py`
- WHEN `_compute_hash_for_backend_nautilus()` is called after the change
- THEN the returned `code_hash` differs from the previously cached value
- AND the cached day is treated as a MISS, triggering rebuild

#### Scenario: Modifying data/klines_1d.py invalidates the cache

- GIVEN a cached day whose `code_hash` was computed before a change to
  `backend_nautilus/data/klines_1d.py`
- WHEN `_compute_hash_for_backend_nautilus()` is called after the change
- THEN the returned `code_hash` differs from the previously cached value
- AND the cached day is treated as a MISS, triggering rebuild

#### Scenario: Modifying data/oi_lookup.py invalidates the cache

- GIVEN a cached day whose `code_hash` was computed before a change to
  `backend_nautilus/data/oi_lookup.py`
- WHEN `_compute_hash_for_backend_nautilus()` is called after the change
- THEN the returned `code_hash` differs from the previously cached value
- AND the cached day is treated as a MISS, triggering rebuild

#### Scenario: Modifying cache_build_core.py invalidates the cache

- GIVEN a cached day whose `code_hash` was computed before a change to
  `backend_nautilus/backtest/cache_build_core.py` (`replay_one_day()` or `chunk_with_warmup()`)
- WHEN `_compute_hash_for_backend_nautilus()` is called after the change
- THEN the returned `code_hash` differs from the previously cached value
- AND the cached day is treated as a MISS, triggering rebuild

#### Scenario: Modifying an already-covered indicator subdir still invalidates the cache (regression guard)

- GIVEN a cached day with a current `code_hash`
- WHEN a file inside `indicators/general/`, `indicators/orderflow/`, or `indicators/technical/` is
  modified
- THEN the returned `code_hash` still differs from the previously cached value, exactly as before
  this change (the existing `rglob` coverage is preserved, not weakened)

#### Scenario: Modifying an out-of-scope storage/orchestration file does not invalidate the cache

- GIVEN a cached day with a current `code_hash`
- WHEN a file outside the hash's named-file/dir set is modified (e.g. `nautilus_cache.py`,
  `simulator.py`, `metrics.py` — orchestration/storage layers with no effect on published values)
- THEN `_compute_hash_for_backend_nautilus()` returns the same `code_hash`
- AND the cached day remains a HIT (no spurious invalidation)

#### Scenario: One-time rebuild is the correct outcome, not a regression

- GIVEN the existing Nautilus cache was built before this change landed
- WHEN this change's hash extension is applied
- THEN every previously cached day becomes a MISS under the new `code_hash`
- AND this is the intended, correct outcome (the operator runs the full rebuild himself, on his
  own schedule, never automatically as part of merging this change)
