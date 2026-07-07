# Design: Profile Nautilus Tick Dispatch Performance

## Technical Approach

Primary slice only: memoize `_VPCalculator.compute()` in `backend_nautilus/indicators/general/volume_profile.py` with a dirty flag and defensive return copies. This targets the proposal’s dominant hot path: `VolumeProfileActor.on_trade_tick()` throttles publishes, but every publish calls `VolumeProfileCalculator.get_indicators()`, which recomputes VPOC/VAH/VAL for 4h/1D/1W even when no trade changed a profile between reads. No indicator math, cadence, actor skipping, wall-clock usage, or Nautilus integration changes.

## Architecture Decisions

| Decision | Options / tradeoff | Choice / rationale |
|---|---|---|
| Cache scope | Coordinator-level cache would mix tap/position/naked state; `_VPCalculator` cache targets only pure profile math. | Cache inside `_VPCalculator`, per TF. VPOC/VAH/VAL depend only on `_profile`, so invalidation is local and auditable. |
| Cache shape | Returning the same dict is fastest but exposes cache mutation; deep-copying every scalar call wastes the win. | Store private scalar cache and optional profile rows. Return `dict(cached_scalar)` for `include_profile=False`; for `include_profile=True`, return scalar copy plus `[dict(row) ...]`. Cached internals are never returned directly. |
| Invalidation | Version counters are robust but more code; dirty bool is enough if every mutator is covered. | Add `_profile_dirty: bool = True`, `_cached_scalar: dict | None`, `_cached_profile_rows: tuple[dict, ...] | None`. Mark dirty in every profile mutator. |
| Secondary slices | `set_multi()`/`to_dict()` can save more but broaden files and review size. | Defer to optional follow-up slices after primary parity + ≥1.0s 50k win. Design keeps primary independently revertible. |

## Data Flow

```text
TradeTick ─→ VolumeProfileActor.on_trade_tick()
          └→ VolumeProfileCalculator.update_trade()
              └→ _VPCalculator.add_trade()/on_bar_close()/seed_from_klines()
                    mark profile dirty

publish throttle ─→ get_indicators()
                 └→ _VPCalculator.compute(False)
                       dirty? recompute + cache : copy cached scalar dict
```

## File Changes

| File | Action | Description |
|---|---|---|
| `backend_nautilus/indicators/general/volume_profile.py` | Modify | Add `_VPCalculator` dirty/cache fields, invalidation helper, defensive cache returns, and optional forced recompute helper for tests. |
| `backend_nautilus/indicators/general/volume_profile_actor.py` | No primary change | Actor already treats `get_indicators()` output as read-only and writes values to registry. `set_multi()` deferred. |
| `backend_nautilus/tests/test_volume_profile_parity.py` | Modify | Add cached-vs-forced recompute parity and 50k smoke measurement around existing real-day fixture. |
| `backend_nautilus/registry/adapter.py` | Deferred | Optional `set_multi(items: dict)` slice after primary measurement. |
| `backend_nautilus/indicators/general/bar_stats.py` | Deferred | Optional `_BarAccumulator.to_dict()` allocation slice after primary measurement. |

## Interfaces / Contracts

Mutation/invalidation points in `_VPCalculator`:

- `add_trade()` MUST mark dirty after mutating `_profile[key]`.
- `seed_from_klines()` MUST mark dirty after `clear()` + rebuild, including empty seeds.
- `on_bar_close()` MUST call `compute()` before reset, append a defensive copy to `_bar_profiles`, then reset `_profile` and mark dirty/clear cache for the new empty bar.

`compute(include_profile=False)` MUST return a caller-owned dict. `include_profile=True` MUST also return caller-owned profile row dicts. Current consumers (`VolumeProfileCalculator.get_indicators()`, `detect_breakout()`, `get_vp_levels()`, tests, `VolumeProfileActor`) read values only; none mutate compute output, but defensive copies make that contract safe.

## Testing Strategy

| Layer | What to Test | Approach |
|---|---|---|
| Unit | Cached output equals forced recompute | Feed synthetic + real 50k trades; compare `compute(False)` and forced recompute for 4h/1D/1W after repeated reads, seed, and bar close. |
| Actor parity | Registry output unchanged | Existing `test_synthetic_byte_exact` and real-day VP actor test compare pre/post behavior; add a variant forcing publish every tick over 50k if runtime permits. |
| Determinism | No nondeterministic cache state | Run `backend_nautilus/tests/test_backtest_determinism.py` smoke x3; primary changes introduce no wall-clock. |
| Performance | 50k before/after | Use first 50k `2026-03-10.parquet`, `time.perf_counter()`, same process/command, report median of 3 for `update_trade()` + throttled `get_indicators()` path. |

## Migration / Rollout

No migration required. Rollback is file-level: revert `volume_profile.py` and added tests. If parity fails, disable by removing cache fields and returning original recompute path. Secondary slices (`set_multi`, `to_dict`) should be separate tasks/PR slices only after primary win is proven.

## Open Questions

- None blocking.
