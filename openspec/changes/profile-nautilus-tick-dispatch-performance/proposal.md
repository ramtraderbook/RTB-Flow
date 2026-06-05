# Proposal: Profile Nautilus Tick Dispatch Performance

## Intent

Replay loop (~15.7s for 50k ticks) is dominated by actor `on_trade_tick` handlers. Largest fidelity-safe win: memoize `VolumeProfileCalculator.compute()`, which recomputes sorted profile + VPOC/VAH/VAL from scratch on every call even when no trades arrived. Secondary wins: batch registry writes, dict-allocation reduction.

## Scope

### Primary Slice
- Memoize `_VPCalculator.compute()`: dirty flag + cached dict. Expected **1.5–2.0s** savings on 50k ticks.
- Fidelity parity test proving bit-identical output.

### Secondary Slices (if forecast permits)
- `RegistryAdapter.set_multi()` for hot actors (0.15–0.25s).
- `BarStatsCalculator.to_dict()` dict-template reuse (0.3–0.6s).

### Out of Scope
- Skipping actors, signal cadence changes, removing `round()` without parity proof, PriceLevelsActor int-boundary (noise), Nautilus internals, any indicator math change.

## Capabilities

### New
- `tick-dispatch-memo`: Memoization + batch-write optimizations. Pure implementation detail — no spec-level behavior.

### Modified
- None.

## Approach

1. Add `_profile_dirty` + `_cached_compute` to `_VPCalculator` (volume_profile.py:120). Dirty on `add_trade()`, `on_bar_close()`, `seed_from_klines()`.
2. 50k-tick parity test: registry snapshot diff pre vs post.
3. If primary passes: `set_multi()` in `RegistryAdapter`, adopt in VP/BarStats/OHLCV actors.
4. If secondary passes: `_BarAccumulator.to_dict()` template reuse.
5. Determinism test after each slice.

## Affected Areas

| Area | Change |
|------|--------|
| `backend_nautilus/indicators/general/volume_profile.py` | Dirty flag + cached compute |
| `backend_nautilus/indicators/general/bar_stats.py` | `to_dict()` template reuse |
| `backend_nautilus/registry/adapter.py` | Add `set_multi()` |
| `backend_nautilus/indicators/general/volume_profile_actor.py` | Use `set_multi()` |
| `backend_nautilus/indicators/general/bar_stats_actor.py` | Use `set_multi()` |
| `backend_nautilus/indicators/general/ohlcv_actor.py` | Use `set_multi()` |

## Risks

| Risk | Mitigation |
|------|------------|
| Dirty flag misses mutation → stale output | Audit all 3 mutation points + parity test |
| Measurement noise masks small wins | Full-day determinism test for secondary slices |
| Cython dispatch is true bottleneck | Python actors dominate cumtime per profiling |

## Rollback Plan

All changes additive (new fields/methods). Revert individual files to restore original behavior. No data migration.

## Dependencies

None.

## Success Criteria

- [ ] Bit-identical output with/without memoization on 50k-tick smoke
- [ ] ≥1.0s wall-time reduction (primary slice)
- [ ] Full-day determinism test passes (triple-run bit-exact)
- [ ] No `datetime.now()`/`time.monotonic()` in decision paths
- [ ] `pytest backend/tests` unchanged
