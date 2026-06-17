# Delta for Indicator Cache

## MODIFIED Requirements

### Requirement: Cache Invalidation

The cache MUST be invalidated when any of these change: indicator actor code,
snapshot capture logic, engine runner wiring, actor plan composition, or execution
mode. The `code_hash` MUST be computed over ALL of the following source paths:

- `backend_nautilus/indicators/general/`
- `backend_nautilus/indicators/orderflow/`
- `backend_nautilus/indicators/technical/`
- `backend_nautilus/backtest/bar_snapshot_actor.py`
- `backend_nautilus/backtest/engine_runner.py`

Stale cache MUST NOT produce results silently.

(Previously: `code_hash` covered indicator directories only; changes to
`bar_snapshot_actor.py` or `engine_runner.py` were not detected, allowing stale
capture behavior to serve incorrect cached values without warning.)

#### Scenario: Indicator actor code change invalidates cache

- GIVEN a cache built with code hash H1
- WHEN any monitored source file changes (new hash H2 ≠ H1)
- THEN cache lookups MUST warn and MUST NOT return stale values without explicit rebuild

#### Scenario: Actor plan change invalidates cache

- GIVEN a cache built with a full actor plan
- WHEN a dependency-aware plan with different actor composition is used
- THEN cache lookups detect the plan hash mismatch and trigger rebuild

#### Scenario: Snapshot actor change invalidates cache

- GIVEN a cache built with hash H1
- WHEN `bar_snapshot_actor.py` is modified
- THEN `_compute_hash_for_backend_nautilus()` returns H2 ≠ H1
- AND storage lookups using key H1 return a miss

#### Scenario: Change outside monitored paths preserves hash

- GIVEN only files outside `backend_nautilus/indicators/` and `backend_nautilus/backtest/` change
- WHEN `_compute_hash_for_backend_nautilus()` is called
- THEN the hash is unchanged (no spurious invalidation)
