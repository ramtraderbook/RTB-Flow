# New Spec: Cache-Key-Integrity — Shared Builder Seam Guard (Tier 2b)

## Summary

Extend the canonical actor plan assertion to the shared builder seam (`build_raw_actors_and_strategy()`) in engine_runner.py. Currently only cache builders assert full plans; paper-trading and standard backtesting with reduced plans bypass the check.

## ADDED Requirements

### Requirement: Cache Build Flag on Shared Builder

**Specification**: The function `build_raw_actors_and_strategy()` in `backend_nautilus/backtest/engine_runner.py` MUST accept a `cache_build: bool = False` parameter:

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

**Rationale**: The cache builders (`build_cache_nautilus.py`, `nautilus_cache.py`) must always use the full canonical actor plan. Other callers may legitimately use reduced plans (for paper-trading, backtest with specific actors, etc.). The flag allows the shared builder to enforce this distinction without branches in actor-selection logic.

### Requirement: Cache Builders Pass cache_build=True

**Specification**: Update all cache builder call sites to pass `cache_build=True`:

1. `scripts/build_cache_nautilus.py:284-289` — incremental cache building
2. `backend_nautilus/backtest/nautilus_cache.py:365-375` — cache load with validation

**Rationale**: Only these two functions are responsible for building and validating persistent cache artifacts. They MUST use the full canonical plan.

### Requirement: Other Callers Use Default cache_build=False

**Specification**: Ensure these callers use the default `cache_build=False`:

1. `run_backtest_nautilus.py:1356` — May use reduced dependency plan for specific experiment runs
2. `run_live_nautilus.py:1451` — Uses full plan, but flag flexibility allows configuration
3. `backend_nautilus/backtest/cache_verify.py:248` — Builds actors for in-memory fresh replay comparison (read-only, never writes cache artifact)

**Rationale**: These callers have legitimate reasons to use reduced or full plans without strict canonical assertion.

### Requirement: Production Caller Audit Trail

**Specification**: Maintain awareness of all production call sites to `build_raw_actors_and_strategy()`:

1. `build_cache_nautilus.py:284` — cache_build=True
2. `nautilus_cache.py:365` — cache_build=True  
3. `cache_verify.py:248` — cache_build=False (read-only spot-check)
4. `run_backtest_nautilus.py:1356` — cache_build=False (reduced plan allowed)
5. `run_live_nautilus.py:1451` — cache_build=False (live mode)

**Verification**: Any new call site to `build_raw_actors_and_strategy()` MUST be reviewed to determine the correct cache_build value.

## Non-Goals

- Changing actor plan selection logic itself
- Modifying the canonical actor set (handled by other SDD changes)
- Adding cache_build checks to other builder functions (scope is the shared seam only)

## Related Work

This change complements the Tier 1 (code_hash completeness) and Tier 2a (wall-clock fail-loud) changes to create three layers of cache fidelity protection:

1. **Tier 1**: Code changes invalidate cache (code_hash covers all files)
2. **Tier 2a**: Wall-clock fallbacks fail explicitly, not silently
3. **Tier 2b**: Canonical actor plan is enforced at cache boundaries (shared seam)
