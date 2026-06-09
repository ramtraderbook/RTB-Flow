# Design: nautilus-screening-speed-benchmarks (SDD-2)

## Technical Approach

Augment `nautilus_cache_evaluator.py` (Approach A). Extract the per-snapshot body
of `evaluate_from_nautilus_cache()` into a shared helper, then add
`batch_evaluate_from_nautilus_cache()` that loads the DayCache range ONCE and
fans the same helper across N isolated strategy contexts. Byte-identical
batch==sequential parity is guaranteed *by construction* because both paths call
the identical per-snapshot code on per-strategy-private state. SCREENING-only;
finalists still require fresh Nautilus replay.

## Architecture Decisions

### ADR-1 — Mass-batch evaluator: snapshot-outer loop over shared helper
| Option | Tradeoff | Decision |
|---|---|---|
| Snapshot-outer (for each snap: for each strategy: feed) | Decodes snap dict once, cache-local, enables future COW | **CHOSEN** |
| Strategy-outer (for each strategy: walk all snaps) | Re-walks snapshot list N times; no shared-decode hook | Rejected |
| Subprocess pool | N× pkl reads, Windows spawn risk | Rejected |

Refactor: `_build_strategy_context(...)` builds one `(RegistryAdapter, RegistryBridge,
YAMLSignalStrategy, TradeSimulator, …)` tuple; `_feed_snapshot(ctx, values, day_dt)`
runs the existing per-snapshot body (set values → seg price → exit-check → `_evaluate`).
`evaluate_from_nautilus_cache` = 1 ctx; `batch_*` = N ctx, `load_range_strict` once,
loop `for day → for snap → for ctx: _feed_snapshot`. Parity holds because each ctx's
call sequence is identical to its single-strategy run; no shared mutable state.

### ADR-2 — `_store` vs `_values` (RESOLVED)
`RegistryAdapter` holds published values in **`_store`** (plain dict); it has NO
`_values`. `CacheWriter.snapshot()` probes `_values` first only as a defensive
fallback for foreign registries — for `RegistryAdapter` it falls through to `_store`;
`BarSnapshotActor` reads `_store`. Isolation = a **fresh `RegistryAdapter()` per
strategy**; injection reuses the exact single-strategy path (`registry.set(k,v)` with
None-filter + try/except). No cross-strategy leak possible.

### ADR-3 — Daily reset (RESOLVED, risk retired)
`YAMLSignalStrategy` has **no `reset_daily`** — the evaluator's `hasattr` branch is a
no-op. The real reset is `_maybe_daily_reset(now_ms)` inside `_evaluate`, sim-time
driven (`now_ms // 86_400_000`), per-strategy. It clears only `_daily_count`; open
positions (`_current_position`, `_sim`) are untouched → no midnight corruption. Batch
needs no explicit day-boundary handling; feeding `_evaluate` in sim-time order suffices.

### ADR-4 — Isolation cost gate + fallback
First acceptance gate = micro-benchmark N=10 & N=100 over 1 day. Provisional viability
bar **< ~0.5 s/strategy/day at N=100** (confirmed at first measurement, not fabricated).
At N=100: ~288 snaps × ~750 keys × 100 ≈ 21.6M `set()` + N× `_evaluate` (the latter
dominates). **Primary fallback = (a) shared read-only base snapshot + per-strategy
copy-on-write overlay** (ChainMap-backed `RegistryAdapter`: reads fall through to the
once-decoded base, writes land in a tiny overlay — kills the N×750 set cost, stays
single-process, preserves byte-identical reads). Trigger: N=100 amortized > viability
bar AND profiling shows `set()` > ~30% of per-strategy time. (b) columnar/vectorized
rejected (breaks the shared `_evaluate` path → parity risk); (c) chunked/multiprocessing
rejected for slice-1 (Windows `spawn`). **First slice stays single-process sequential.**

### ADR-5 — CLI surface: new `scripts/run_batch_nautilus.py`
Existing `run_backtest_nautilus.py` (1.6k lines) is single-strategy with heavy
per-run output. A dedicated batch script keeps the validated path untouched, emits a
batch summary table + per-strategy `metrics.json` under one batch dir, and matches the
proposal's stated preference. Reuses path/venv setup + SCREENING classification.

## Data Flow

    load_range_strict(keys) ──ONCE──► [DayCache...]
         │
    for day → for snapshot(values) ─┬─► ctx₁(registry₁,strat₁,sim₁) → _feed_snapshot
                                     ├─► ctx₂ ... → _feed_snapshot
                                     └─► ctxN ... → _feed_snapshot
                                              │
                                     per-strategy BacktestMetrics (SCREENING, nautilus_native)

## File Changes
| File | Action | Description |
|---|---|---|
| `backend_nautilus/backtest/nautilus_cache_evaluator.py` | Modify | Extract `_build_strategy_context`/`_feed_snapshot`; add `batch_evaluate_from_nautilus_cache()` |
| `scripts/run_batch_nautilus.py` | Create | `--strategy-list` batch CLI, SCREENING output dir |
| `backend_nautilus/tests/test_batch_evaluator.py` | Create | parity / loaded-once / contamination / determinism / isolation-microbench |
| `scripts/benchmark_nautilus_cache.py` | Create | matrix harness + reproducible report (PR2) |
| `docs/NAUTILUS_BACKTESTER_USAGE.md` | Modify | stable targets AFTER measurement (PR2) |

## Interfaces

```python
def batch_evaluate_from_nautilus_cache(
    strategy_names: list[str], date_from: str, date_to: str, *,
    initial_capital=500.0, leverage=5, fees_pct=0.055, slippage_pct=0.01,
    strategies_dir="", cache_dir="", execution_mode="compat_fixed_slippage",
    symbol="btcusdt", verbose=False,
) -> dict[str, tuple[list[dict], dict, Any]]:  # name -> (trades, metrics, strategy)
```

## Testing Strategy
| Layer | Test | Approach |
|---|---|---|
| Unit | batch==sequential | per-strategy metrics+trades byte-identical to N single calls |
| Unit | DayCache loaded once | spy/counter on `load_strict`; ==1 per date |
| Unit | no contamination | divergent strategies; independent `_store`/`_sim` |
| Unit | determinism | run twice → identical per-strategy metrics |
| Perf | isolation gate | N=10/100×1d amortized s/strat/day vs recorded bar |

All run with `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe`.

## Migration / Rollout
No data migration. New evaluator + script are additive; single-strategy path behavior
unchanged (covered by existing `test_cache_parity`).

## PR split
- **PR1**: evaluator refactor + `batch_*` + `run_batch_nautilus.py` + tests (incl.
  isolation gate). ~320 lines.
- **PR2**: `benchmark_nautilus_cache.py` + measured doc targets. ~70 lines + doc.

## Open Questions
- [ ] Viability bar (~0.5 s/strat/day @N=100) confirmed only at first measurement.
- [ ] COW-overlay `RegistryAdapter` implemented ONLY if the gate fails.
