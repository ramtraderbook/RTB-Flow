# Cache-Key-Integrity Specification

## Purpose

Enforce canonical actor plan validation at all cache boundaries, including the shared builder seam. Prevent cache building with reduced or incomplete actor plans, and ensure consistent enforcement across cache builders and paper-trading paths.

## Requirements

### Requirement: Cache Build Flag on Shared Builder

The function `build_raw_actors_and_strategy()` in `backend_nautilus/backtest/engine_runner.py` MUST accept a `cache_build: bool = False` parameter:

```python
def build_raw_actors_and_strategy(
    ...,
    cache_build: bool = False,
    ...
) -> ActorPlan:
    if cache_build:
        assert_full_canonical_plan(actor_plan)
    # ... rest of function
```

**Behavior**:
- When `cache_build=True`: Call `assert_full_canonical_plan(actor_plan)` before returning. This ensures the full canonical actor set is present (no dependency plan reduction).
- When `cache_build=False` (default): Skip the assertion. This allows legitimate callers (run_backtest_nautilus.py, run_live_nautilus.py, cache_verify.py) to use reduced or full plans as appropriate.

**Rationale**: The cache builders must always use the full canonical actor plan. Other callers may legitimately use reduced plans (for paper-trading, backtest with specific actors, etc.). The flag allows the shared builder to enforce this distinction without branches in actor-selection logic.

#### Scenario: Cache builder passes cache_build=True

- GIVEN a cache builder function calls `build_raw_actors_and_strategy()`
- WHEN it passes `cache_build=True`
- THEN `assert_full_canonical_plan()` is invoked before actor construction
- AND the function raises if the actor plan is not the full canonical set

#### Scenario: Non-cache caller uses default cache_build=False

- GIVEN `run_backtest_nautilus.py` or `run_live_nautilus.py` calls `build_raw_actors_and_strategy()`
- WHEN it does not specify `cache_build` (using the default)
- THEN the function accepts reduced or full plans without assertion
- AND actor construction proceeds with the provided plan

### Requirement: Cache Builders Pass cache_build=True

Update all cache builder call sites to pass `cache_build=True`:

1. `scripts/build_cache_nautilus.py:284-289` — incremental cache building
2. `backend_nautilus/backtest/nautilus_cache.py:365-375` — cache load with validation

**Rationale**: Only these two functions are responsible for building and validating persistent cache artifacts. They MUST use the full canonical plan.

#### Scenario: build_cache_nautilus.py enforces full plan

- GIVEN `build_cache_nautilus.py` calls `build_raw_actors_and_strategy()`
- WHEN it passes `cache_build=True`
- THEN the full canonical actor plan is required
- AND incremental cache building fails if the plan is incomplete

#### Scenario: nautilus_cache.py enforces full plan

- GIVEN `nautilus_cache.py` calls `build_raw_actors_and_strategy()`
- WHEN it passes `cache_build=True`
- THEN the full canonical actor plan is required
- AND cache loading fails if a prior cache was built with a reduced plan

### Requirement: Other Callers Use Default cache_build=False

Ensure these callers use the default `cache_build=False`:

1. `run_backtest_nautilus.py:1356` — May use reduced dependency plan for specific experiment runs
2. `run_live_nautilus.py:1451` — Uses full plan, but flag flexibility allows configuration
3. `backend_nautilus/backtest/cache_verify.py:248` — Builds actors for in-memory fresh replay comparison (read-only, never writes cache artifact)

**Rationale**: These callers have legitimate reasons to use reduced or full plans without strict canonical assertion.

#### Scenario: run_backtest_nautilus.py accepts reduced plan

- GIVEN `run_backtest_nautilus.py` with `--planner-mode dependency`
- WHEN it calls `build_raw_actors_and_strategy()`
- THEN the reduced dependency plan is accepted without assertion

#### Scenario: cache_verify.py builds for comparison

- GIVEN `cache_verify.py` builds actors for in-memory fresh replay
- WHEN it calls `build_raw_actors_and_strategy()`
- THEN no cache_build guard is enforced (read-only operation)
- AND the fresh replay produces values for comparison against cache

### Requirement: Production Caller Audit Trail

Maintain awareness of all production call sites to `build_raw_actors_and_strategy()`:

1. `build_cache_nautilus.py:284` — cache_build=True
2. `nautilus_cache.py:365` — cache_build=True  
3. `cache_verify.py:248` — cache_build=False (read-only spot-check)
4. `run_backtest_nautilus.py:1356` — cache_build=False (reduced plan allowed)
5. `run_live_nautilus.py:1451` — cache_build=False (live mode)

**Verification**: Any new call site to `build_raw_actors_and_strategy()` MUST be reviewed to determine the correct cache_build value.

#### Scenario: New caller audited for cache_build setting

- GIVEN a new feature adds a call to `build_raw_actors_and_strategy()`
- WHEN code review occurs
- THEN the reviewer MUST confirm whether `cache_build=True` or `cache_build=False` is appropriate
- AND the decision MUST be documented in a comment or PR description

### Requirement: Test Coverage for Cache Build Guard

Automated tests MUST verify the cache_build guard is correctly scoped:

1. Test that `assert_full_canonical_plan()` is called when `cache_build=True`
2. Test that `assert_full_canonical_plan()` is skipped when `cache_build=False`
3. Test that cache builders (`build_cache_nautilus.py`, `nautilus_cache.py`) pass `cache_build=True`
4. Test that other callers use the default or pass `cache_build=False`

#### Scenario: Guard test passes full plan

- GIVEN a test with `cache_build=True` and a full canonical actor plan
- WHEN `build_raw_actors_and_strategy()` is invoked
- THEN the function completes without raising

#### Scenario: Guard test fails reduced plan

- GIVEN a test with `cache_build=True` and a reduced dependency plan
- WHEN `build_raw_actors_and_strategy()` is invoked
- THEN `assert_full_canonical_plan()` raises with a clear error message

### Requirement: Facade Shares Warmup and Dead-Day Skip Predicate

The `build_nautilus_cache()` facade MUST route its per-day skip decision through the same
`day_cached_with_matching_warmup()` and `is_dead_day()` predicate used by the CLI. A day
built with mismatched warmup or containing dead snapshots MUST be rebuilt rather than
silently skipped.

#### Scenario: Facade rebuilds mismatched warmup

- GIVEN a cached day was built with different warmup provenance
- WHEN the facade evaluates whether to skip that day
- THEN the facade rebuilds it

#### Scenario: Facade does not persist a dead day

- GIVEN a facade build produces a dead day
- WHEN the facade reaches the save boundary
- THEN the dead day is rejected rather than persisted as cached

### Requirement: FULL_ACTOR_ORDER Bound to Hash Coverage

An automated test MUST resolve every actor in `FULL_ACTOR_ORDER` and MUST verify that its
source belongs to the `code_hash` input set. A new actor placed outside the hashed inputs
MUST fail loudly.

#### Scenario: All current actors are hash-covered

- GIVEN the current `FULL_ACTOR_ORDER`
- WHEN the hash-coverage test resolves every actor source
- THEN every source is inside a hashed indicator directory or named hashed file

#### Scenario: New actor outside hash inputs fails

- GIVEN an actor is added to `FULL_ACTOR_ORDER` from an unhashed source location
- WHEN the hash-coverage test runs
- THEN the test fails and identifies the uncovered actor

### Requirement: Hash Coverage Test Isolation

Tests that prove `code_hash` coverage MUST mutate temporary copies of hash-covered files,
not repository source files. The repository MUST remain untouched even if a test process
is interrupted.

#### Scenario: Coverage test leaves source untouched

- GIVEN a hash-coverage mutation test uses a temporary project root
- WHEN the test is interrupted before cleanup completes
- THEN no hash-covered repository source file has been modified

### Requirement: No Hardcoded Machine-Specific Paths in Hash-Covered Actors

Actor sources covered by `code_hash`, including the `ohlcv`, `base_accumulator`, and
`bar_stats` actors, MUST NOT use machine-specific absolute development paths as defaults.

#### Scenario: Hash-covered actors contain no development path literal

- GIVEN the hash-covered actor source tree
- WHEN it is scanned for machine-specific development paths
- THEN no such default path is present

### Requirement: Deterministic Container Snapshot Ordering

`isolate_containers()` MUST NOT return run-dependent ordering for `set` or `frozenset`
values. It MUST either produce a deterministic representation or reject those values
before snapshot serialization. The current contract rejects them with
`CacheContractError`.

#### Scenario: Set-valued snapshot cannot become run-dependent bytes

- GIVEN a snapshot value is a `set` or `frozenset`
- WHEN `isolate_containers()` processes it
- THEN `CacheContractError` is raised instead of returning run-dependent order

### Requirement: Identical Fee Float Across Parity Lanes

Cache and fresh parity lanes MUST use the identical `taker_fee` floating-point value.
Neither lane may use a lossy percentage round-trip such as `*100//100`.

#### Scenario: Fee value matches bit-for-bit

- GIVEN a parity comparison with an explicit `taker_fee`
- WHEN both lanes are evaluated
- THEN both receive the identical floating-point value

### Requirement: Save-Time Dead-Day Gate on Nautilus Facade

`NautilusCacheStorage.save()` MUST raise `CacheDeadDayError` before persisting a dead day.
A legitimate day with zero snapshots MUST remain persistable.

#### Scenario: Dead day is rejected at save time

- GIVEN a `NautilusDayCache` whose snapshots satisfy `is_dead_day()`
- WHEN `NautilusCacheStorage.save()` is called
- THEN it raises `CacheDeadDayError` before writing the artifact

#### Scenario: Legitimate empty day persists

- GIVEN a `NautilusDayCache` with zero snapshots
- WHEN `NautilusCacheStorage.save()` is called
- THEN the artifact is persisted without a dead-day error

### Requirement: Generalized Hardcoded Development-Path Detection

`test_no_hardcoded_dev_paths.py` MUST scan every hash-covered actor directory for any
machine-specific absolute development path pattern, rather than matching only one known
username or repository path.

#### Scenario: Different-username development path is caught

- GIVEN a hash-covered actor contains `C:/Users/<different-user>/...`
- WHEN the generalized source scan runs
- THEN the test fails

#### Scenario: Hash-covered tree has no development paths

- GIVEN the hash-covered actor tree contains only portable defaults
- WHEN the generalized source scan runs
- THEN the test passes

## Non-Goals

- Changing actor plan selection logic itself
- Modifying the canonical actor set (handled by other SDD changes)
- Adding cache_build checks to other builder functions (scope is the shared seam only)

## Related Work

This spec complements:
- **nautilus-cache-contract**: Code hash covers all indicator dependencies (Tier 1)
- **fidelity**: Wall-clock fail-loud guards in 9 calculators (Tier 2a)

Together, these three specs form a three-layer cache fidelity protection:

1. **Tier 1**: Code changes invalidate cache (code_hash covers all files)
2. **Tier 2a**: Wall-clock fallbacks fail explicitly, not silently
3. **Tier 2b**: Canonical actor plan is enforced at cache boundaries (shared seam)
