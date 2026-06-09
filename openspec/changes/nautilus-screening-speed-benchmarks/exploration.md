# Exploration: nautilus-screening-speed-benchmarks (SDD-2)

> Phase: explore · Project: rtb-flow-v1.0 · Store: hybrid
> Engram: `sdd/nautilus-screening-speed-benchmarks/explore` (obs #1437)
> Date: 2026-06-08 · Builds on: SDD-1 (native execution trustworthy, archived)

## Executive Summary

The Nautilus-native cache contract (WU 3.1–3.4) is **fully implemented**: strict key/path/invalidation,
chunked builder, cache-vs-fresh parity gate, explicit API/UI `cache_mode`. Three work units remain:
**3.5 mass-batch evaluator** (the core speed lever), **3.6 Generator integration**, **3.7 stable benchmark targets**.
Guiding rule preserved: **cache = SCREENING, fresh Nautilus replay = VALIDATION** (finalists always re-replayed).

## Area A — Nautilus-native cache (WU 3.1–3.4: DONE)

`backend_nautilus/backtest/cache.py` (canonical, ~455 lines):
- `CacheKey` = `date + symbol + code_hash + actor_plan_hash + execution_mode` (all 5 required for exact match).
- File naming: `YYYY-MM-DD__BTCUSDT__{code_hash}__{actor_plan_hash}__{execution_mode}.pkl.gz`. Path `data/nautilus_indicator_cache/btcusdt_precise`.
- `code_hash` = MD5 of `backend_nautilus/indicators/{general,orderflow,technical}/**/*.py`; `actor_plan_hash` = SHA256 of full canonical actor plan.
- `load_strict()`/`load_range_strict()` hard-fail on miss/stale/schema mismatch (`CacheMissError`, `CacheStaleError`, `CacheInvalidSnapshotError`). `_validate_snapshots()` checks monotonic timestamps.
- `bar_snapshot_actor.py` — Nautilus Actor; appends `{ts_event_ns, ts_event_ms, values}` per 5m bar close from `registry._store`.
- `scripts/build_cache_nautilus.py` — chunked builder (`--chunk-days` 30 / `--warmup-days` 14), idempotent, always `full_actor_plan()`.
- `nautilus_cache_evaluator.py` — `evaluate_from_nautilus_cache(strategy_name, ...)`: ONE strategy/call, fresh `(RegistryAdapter, RegistryBridge, YAMLSignalStrategy, TradeSimulator)` per call, re-reads pkl.gz each call. Annotates `result_class="SCREENING"`, `cache_source="nautilus_native"`.
- Tests: `test_cache_contract.py`, `test_cache_parity.py` (roundtrip + cache-vs-fresh).
- Physically separate from the LEGACY `backend/` Indicator Stream Cache (`data/indicator_cache/`). Do not conflate.

## Area B — Mass-batch evaluator (WU 3.5: PENDING — core speed lever)

`evaluate_from_nautilus_cache()` is single-strategy; N strategies = N calls = N pkl re-reads. No function:
- loads DayCaches ONCE for a range,
- evaluates N YAMLs against the same in-memory snapshots,
- returns per-strategy metrics with isolation.

Legacy prior art: `backend/generator/engine.py:641-667` `_backtest_single()` → legacy `backend.backtest.indicator_cache.replay_strategy_from_cache` (separate cache path; still N reads). Capa 3 pattern: load one day's pkl once, iterate snapshots, evaluate one strategy.

**Isolation constraint**: each strategy needs its OWN `RegistryAdapter` (shared registry contaminates state). Batch evaluator must build N `(RegistryAdapter, RegistryBridge, YAMLSignalStrategy, TradeSimulator)` tuples upfront, feed each snapshot to each strategy independently. Cost at N=100: ~288 snapshots/day × ~750 keys × 100 = ~21.6M dict.set()/day — must benchmark.

## Area C — Benchmark targets (WU 3.7: PENDING)

`docs/NAUTILUS_BACKTESTER_USAGE.md` Screening Benchmark Playbook documents 8 commands + expected fields but **zero wall-time SLAs**. No reproducible benchmark script, no speedup-vs-fresh-replay measurements.

## Area D — Generator integration (WU 3.6: PENDING — separate PR)

`backend/generator/engine.py:739` `_resolve_cache_dir()` auto-detects only the LEGACY `data/indicator_cache/`. GeneratorEngine invokes legacy `backend.backtest.BacktestReplay` + legacy cache; ZERO calls into `backend_nautilus/`. Integration must NOT modify deprecated `backend/generator/engine.py` directly — prefer a standalone `scripts/run_batch_nautilus.py`.

## Approaches (mass-batch evaluator)

| Approach | Pros | Cons | Effort |
|---|---|---|---|
| **A — augment `nautilus_cache_evaluator.py` with `batch_evaluate_from_nautilus_cache()`** | minimal surface, reuses contract, mirrors Capa 3 | N×750 ops/snapshot (measure); per-strategy day-reset | Medium (~300) |
| B — separate `NautilusBatchEvaluator` class | cleaner separation | more boilerplate, larger PR | Med-High (~360) |
| C — subprocess pool over single-strategy evaluator | trivial isolation | N pkl reads, Windows spawn overhead, not faster at scale | Low (wrong tool) |

**Recommended: Approach A.** Pre-load DayCaches once → N isolated tuples → feed snapshots in a tight loop → collect per-strategy metrics.

## Recommended first slice (~400 budget, split if tight)

| Deliverable | Lines | File |
|---|---|---|
| `batch_evaluate_from_nautilus_cache()` | ~150 | `nautilus_cache_evaluator.py` |
| CLI `--strategy-list` or `run_batch_nautilus.py` | ~80 | scripts |
| Tests: isolation + per-strategy metrics | ~100 | `test_batch_evaluator.py` (new) |
| Benchmark harness | ~70 | `benchmark_nautilus_cache.py` (new) |

Split: PR1 = evaluator + tests; PR2 = benchmark + doc targets from real measurements. **WU 3.6 (Generator) = separate PR** (touches legacy).

## Risks

1. Registry isolation cost at N>100 — benchmark before claiming viability.
2. `RegistryAdapter._store` vs `_values` ambiguity — confirm both refer to same dict (BarSnapshotActor reads `_store`; CacheWriter falls back `_values`→`_store`→`get_all()`).
3. `reset_daily()` per-strategy at day boundary — verify it doesn't clear open-position state across midnight.
4. Actor planner parity unproven at scale → full canonical plan is the only safe cache plan; all batch results are SCREENING; finalists need fresh replay.
5. WU 3.6 must not touch `backend/generator/engine.py` directly.

## Constraints

Fidelity inviolable (sim-time only, no wall-clock leaks, byte-reproducible cache, stale rejection). strict_tdd=true; backend_nautilus tests use `.venv-nautilus` python. Single-symbol BTCUSDT, precise mode (current cache limitation); multi-symbol/full-depth out of scope.

## Next

`sdd-propose`.
