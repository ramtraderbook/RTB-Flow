# Delta Spec: Nautilus Cache Contract — Code Hash Completeness (Tier 1)

## Summary

Extend the code_hash fingerprint to include 5 previously-omitted critical files. These files affect cache validity but were not hashed, creating a silent fidelity gap.

## ADDED Requirements

### Requirement: Code Hash Must Cover All Indicator Dependencies

**Specification**: The `_compute_hash_for_backend_nautilus()` function in `backend_nautilus/backtest/cache.py` must compute a deterministic hash that covers:

1. **Indicator module rglob** (existing): All Python files in `indicators/{general,orderflow,technical}/`
2. **Named files** (existing and new):
   - Existing (5): bar_snapshot_actor, engine_runner, registry/adapter, data/catalog_helpers, actor_planner
   - **NEW (5)**: 
     - `indicators/base_accumulator_actor.py` — base class for 15/19 actors; changes break all dependent actors
     - `data/klines.py` — warmup seed data feed
     - `data/klines_1d.py` — daily aggregation seed
     - `data/oi_lookup.py` — open-interest lookups
     - `backtest/cache_build_core.py` — replay_one_day and chunk_with_warmup orchestration

**Rationale**: 
- `base_accumulator_actor.py` is a top-level sibling of the rglob'd `indicators/{general,orderflow,technical}/` subdirectories. Changes to its interface or behavior affect all derived actors.
- The data/*.py modules directly feed warmup initialization. Changes here affect historical state seeding.
- `cache_build_core.py` contains the core replay logic (replay_one_day, chunk_with_warmup). Changes to warmup policy, boundary handling, or replay orchestration invalidate prior cache artifacts.

**Verification**: Hash computation remains deterministic (rglob sorted + named files appended in fixed order, no set iteration). New file list must be documented in code comments.

### Requirement: Code Hash Mismatch Blocks Cache Load

**Specification**: If `_compute_hash_for_backend_nautilus()` produces a different hash than the stored cache artifact's metadata, the cache MUST NOT load. The operator receives a clear error message and is responsible for rebuilding the cache.

**Rationale**: Prevents silent stale-state bugs where code changes go undetected because the hash didn't cover them.

## MODIFIED Requirements

### Requirement: Hash Determinism (Existing — Clarified)

**Update**: Explicitly document that hash order is deterministic:
1. `indicators/` rglob results are sorted alphabetically
2. Named files are appended in a fixed list order, never using set iteration
3. No random seeds or environmental variables influence hash computation

**Rationale**: Ensures reproducible caches across different machines and time periods.

## Non-Goals

- Tier 3 items: _marker_is_valid partial validation, snapshot copy depth, synthetic context init
- Data fingerprinting (separate concern, lower priority)
