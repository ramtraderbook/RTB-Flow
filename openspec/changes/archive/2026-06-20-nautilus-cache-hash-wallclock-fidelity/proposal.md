# Proposal: nautilus-cache-hash-wallclock-fidelity

## Context

Judgment Day dual review of Nautilus cache+replay identified three distinct fidelity protection opportunities:

**TIER 1 (active code_hash bug)**: The `_compute_hash_for_backend_nautilus()` function in `backend_nautilus/backtest/cache.py:137-180` hashes only indicators/{general,orderflow,technical} rglob + 5 named files (bar_snapshot_actor, engine_runner, registry/adapter, data/catalog_helpers, actor_planner). It OMITS:
- `indicators/base_accumulator_actor.py` (base of 15/19 actors, top-level sibling of the rglob'd subdirs)
- `data/{klines.py, klines_1d.py, oi_lookup.py}` (warmup seeds)
- `backtest/cache_build_core.py` (replay_one_day + chunk_with_warmup)

This means code changes to these critical files do NOT invalidate the cache, leaving stale cache artifacts uncaught. Fix: add these to the named-file list (ADR-4 discipline).

**TIER 2a (silent wall-clock fallbacks)**: Nine calculators have silent dead-code wall-clock fallbacks: vwap, vwap_multiperiod, sweep, aggressive, trapped, volume_profile, footprint, price_levels, market_mode. These should be converted to context-aware FAIL-LOUD (raise in backtest/cache, keep wall-clock in live).

**TIER 2b (shared builder seam uncovered)**: The function `assert_full_canonical_plan()` is wired into the two cache builders (nautilus_cache.py, scripts/build_cache_nautilus.py) but NOT into the shared builder seam `build_raw_actors_and_strategy()` (engine_runner.py:793). This means paper-trading and backtest-with-reduced-plan bypass the canonical actor plan check.

## Scope

- TIER 1: Extend code_hash to 5 named files
- TIER 2a: Convert silent fallbacks to explicit raises with proper context detection
- TIER 2b: Extend canonical plan guard to shared builder

## Non-Goals

- Tier 3 items (_marker_is_valid 3/6 fields, data fingerprint)
- _feed_snapshot shallow-copy (documented/benchmark-gated, NOT a bug)
- Synthetic context init at t=0
- The separate nautilus-cache-hash-and-copy-hardening change

## Learned

- `assert_full_canonical_plan` already exists and is wired into the two cache builders; Tier 2b is only about extending it to the shared builder seam.
- Cache rebuild is ~26h+ — operator runs it himself, never on merge. The rebuild is the intended consequence of bumping code_hash.
- Open question for design: what existing context signal tells a calculator it's in backtest/cache vs live, to avoid a forbidden `if backtest` branch in indicator logic.
