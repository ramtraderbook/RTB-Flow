# Delta for Cache Key Integrity

This change is A2-ONLY. The ACTIVE added requirement is the full-plan builder guard. The
`actor_planner.py`-into-`code_hash` coverage is DEFERRED (folded into the operator's next deliberate
rebuild) and is recorded here as a future requirement, NOT an active assertion of this change.

## ADDED Requirements

### Requirement: Cache Builder Must Use Full Actor Plan

The Nautilus cache build path MUST use `full_actor_plan()` (all 19 actors, in canonical
`FULL_ACTOR_ORDER`, no pruning) for every cache-building invocation. A shared guard
(`assert_full_canonical_plan(plan)` in `cache_build_core.py`) MUST be called by BOTH cache builders
(the in-process facade `nautilus_cache.py` and the CLI worker `scripts/build_cache_nautilus.py`)
immediately after `plan = full_actor_plan()` and before `build_raw_actors_and_strategy(...)`. The guard
MUST raise `CacheBuildPlanError` when the plan's `actors` are not exactly `list(FULL_ACTOR_ORDER)`,
using an ORDER-SENSITIVE list comparison (not a set comparison). The guard makes the silent-reuse
failure mode (a dependency-pruned plan writing or serving a stale full-canonical cache) impossible.
`CacheBuildPlanError` MUST be a local `RuntimeError` subclass declared in `cache_build_core.py` (it
MUST NOT introduce an import edge into `cache.py`). This guard does NOT change `code_hash` and MUST NOT
invalidate the existing cache.

#### Scenario: Canonical full-plan builder passes the guard

- GIVEN the standard cache build entry point (facade or CLI)
- WHEN it constructs the actor plan via `full_actor_plan()` and calls `assert_full_canonical_plan(plan)`
- THEN the guard does not raise and the build proceeds

#### Scenario: Dependency-pruned plan fails the guard

- GIVEN a cache builder that calls the cache with a dependency-filtered actor subset
  (e.g. `plan_for_strategies([...])` with fewer than 19 actors)
- WHEN `assert_full_canonical_plan(plan)` runs
- THEN it raises `CacheBuildPlanError`, surfacing the violation before any stale cache is written or served

#### Scenario: Reordered full plan fails the guard (order-sensitive)

- GIVEN a plan whose `actors` contain the same 19 actors as `FULL_ACTOR_ORDER` but in a different order
- WHEN `assert_full_canonical_plan(plan)` runs
- THEN it raises `CacheBuildPlanError` (list comparison is order-sensitive), reinforcing the
  `_engine_order_hash` order protection as belt-and-suspenders

#### Scenario: Read-only spot-check is deliberately not guarded

- GIVEN `cache_verify.py`, which also calls `full_actor_plan()` but writes no cache (read-only spot-check)
- WHEN it runs
- THEN `assert_full_canonical_plan` is deliberately NOT invoked there (the guard protects WRITE paths only)

#### Scenario: actor ORDER change is still independently covered

- GIVEN a cached day
- WHEN `FULL_ACTOR_ORDER` is reordered in the codebase
- THEN `_engine_order_hash()` changes (existing protection, untouched by this change)
- AND any builder driving the reordered plan additionally fails `assert_full_canonical_plan`

## DEFERRED Requirements (future — folded into the operator's next deliberate rebuild)

### Requirement: actor_planner.py Included in code_hash (DEFERRED)

> NOT active in this change. The latent `code_hash` gap is neutralized PRACTICALLY by the full-plan
> guard above (a pruned plan can never be wired without raising), so closing the hash gap now would
> invalidate the existing 26h cache for zero present benefit. This requirement becomes active at the
> operator's next deliberate 26h+ rebuild, when the `code_hash` bump is free.

When applied, `_compute_hash_for_backend_nautilus()` MUST include
`backend_nautilus/backtest/actor_planner.py` in the set of files contributing to `code_hash`, such that
a content change to `actor_planner.py` changes the computed `code_hash`. Files assessed as out of scope
for `code_hash` (orchestration/storage/serialization: `cache.py`, `nautilus_cache.py`,
`cache_build_core.py`, `simulator.py`, `metrics.py`) MUST NOT be added.

#### Scenario: Modifying actor_planner.py invalidates the cache (after deferred A1 lands)

- GIVEN a cached day whose `code_hash` was computed before a change to `actor_planner.py`
- WHEN `_compute_hash_for_backend_nautilus()` is called after the change
- THEN the returned `code_hash` differs from the previously cached value
- AND `dates_missing_in_cache()` treats that day as a MISS, triggering rebuild (auto full-replay fallback)

#### Scenario: Modifying an out-of-scope storage file does not invalidate the cache

- GIVEN a cached day with a current `code_hash`
- WHEN `cache.py` or `nautilus_cache.py` is modified (storage layer, no effect on published values)
- THEN `_compute_hash_for_backend_nautilus()` returns the same `code_hash`
- AND the cached day remains a HIT (no spurious invalidation)
