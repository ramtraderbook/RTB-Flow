## Exploration: optimize-nautilus-replay-performance

### Current State

The Nautilus backtester (backend_nautilus/) has two execution paths:

1. **Cached paths** (`--use-nautilus-cache`, `--use-indicator-cache`) — very fast, used for strategy hunting at scale.
2. **Full streaming replay** (default) — tick-by-tick via `BacktestEngine` with 18+ actors. This is the fidelity reference path.

Recent profiling on the full streaming replay path shows:
- **Per-tick actor processing**: ~13,500 ticks/sec — acceptable, NOT the bottleneck.
- **Startup/warmup**: dominates total runtime. ~7-9s of a ~10s 10k-tick run is spent loading and resampling klines.
- **Root cause**: multiple actors independently load **all 470 `klines_1m` parquet files** and resample multi-million-row DataFrames to 5 TFs each. With ~10 actors subclassing `BaseAccumulatorActor`, this results in ~10× redundant I/O and pandas work.
- **Prior red herring**: a 68.7s 10k-tick UI smoke run was caused by DEBUG-level per-tick `print()` statements (`Processing TradeTick(...)`). Already fixed by keeping `verbose=False` on normal paths.

Key files involved:
- `backend_nautilus/indicators/base_accumulator_actor.py` — `_load_klines_df()` loads all files unconditionally; `_resample_klines()` uses slow `iterrows()`.
- `backend_nautilus/data/catalog_helpers.py` — `bars_from_df()` uses `iterrows()` to build Nautilus `Bar` objects.
- `backend_nautilus/data/klines.py` — `aggregate_klines()` already implements bounded file reads (`max_bars` + `lookback_days`) but is not used by the base actor warmup.
- `scripts/run_backtest_nautilus.py` — orchestrates actor wiring and data feeding.

### Affected Areas

- `backend_nautilus/indicators/base_accumulator_actor.py` — `_load_klines_df()` and `_resample_klines()` are the hot paths.
- `backend_nautilus/indicators/orderflow/cvd_actor.py` — `_seed_all_from_parquet()` duplicates the load logic instead of using the base helper.
- `backend_nautilus/indicators/orderflow/delta_actor.py` — `_seed_all()` calls `_load_klines_df()`; redundant with other actors.
- `backend_nautilus/indicators/general/general_accumulators_actor.py` — `_seed_all()` calls `_load_klines_df()`.
- `backend_nautilus/data/catalog_helpers.py` — `bars_from_df()` row-by-row conversion.
- `backend_nautilus/backtest/engine_runner.py` — builds and seeds all actors; natural injection point for a shared cache.
- `backend_nautilus/tests/test_backtest_determinism.py` — must continue to pass bit-exact after any change.

### Approaches

#### 1. Shared Klines Cache (highest impact)

**Description**: Introduce a process-scoped LRU cache keyed by `(data_dir, symbol, replay_start_ms, max_lookback_days)` that stores the consolidated 1m klines DataFrame. The first actor to request klines loads the parquet files; subsequent actors reuse the cached DataFrame. Cache lifetime is one backtest run (not persistent on disk).

**Pros**:
- Eliminates ~90% of redundant parquet I/O and DataFrame concatenation.
- Minimal code change: add a module-level cache in `base_accumulator_actor.py` or `klines.py`.
- Fidelity-safe: same data, same resampling math — just loaded once.

**Cons**:
- Must not leak between independent test runs or subprocess backtest invocations.
- Needs bounded eviction to avoid unbounded memory growth in long-running processes.

**Effort**: Low

#### 2. Bounded Warmup with lookback_days

**Description**: Replace unconditional `glob + pd.concat(all 470 files)` in `_load_klines_df()` with the bounded logic already proven in `aggregate_klines()`:
1. Compute `lookback_days = (max_bars_needed * longest_tf_seconds) / 86400 + buffer`.
2. Filter parquet files to `[replay_start_day - lookback_days, replay_start_day]`.
3. Only load and concat those files.

Each actor declares its `max_bars_needed` (e.g., CVDActor needs ~42 bars for 4h, VolumeAnalyzer needs 720 bars for 1h). The base helper uses the maximum across requesting actors, or actors call a new `load_klines_bounded(max_bars)` method.

**Pros**:
- Dramatically reduces file count from ~470 to typically <30 files for a 1-day backtest with 14-day warmup.
- Directly addresses the "~7-9s of ~10s" startup dominance.
- Fidelity-safe: extra history beyond lookback is not consumed by any current indicator.

**Cons**:
- Requires auditing each actor to know its true historical window requirement.
- If an indicator later needs a longer lookback, the bound must be updated.

**Effort**: Medium

#### 3. Vectorize `bars_from_df` and `_resample_klines`

**Description**: Replace `iterrows()` loops with vectorized pandas operations:
- `bars_from_df`: after `groupby().agg()`, use `grouped.reset_index().to_dict('records')` or `apply()` with a vectorized constructor, instead of `for period_start, row in grouped.iterrows()`.
- `_resample_klines`: same pattern — use `grouped.reset_index().to_dict('records')` to produce the list of dicts.

**Pros**:
- Pure pandas speedup; no semantic change.
- Easy to validate with a fidelity test comparing old vs new output on synthetic data.

**Cons**:
- Nautilus `Bar` / `TradeTick` objects must still be constructed one-by-one (Cython/Nautilus constraint), so the win is limited to the dataframe-grouping phase.
- Must verify that `to_dict('records')` preserves the exact column ordering and float precision required by downstream seeders.

**Effort**: Low

#### 4. Verbose Guard (already fixed in spirit)

**Description**: Ensure normal UI/API calls never pass `verbose=True`. `args.verbose` should remain an explicit CLI/debug flag only. The `--progress` flag provides compact progress without DEBUG logging.

**Pros**:
- Zero code risk; policy enforcement.
- Prevents regression of the 68.7s per-tick logging disaster.

**Cons**:
- None.

**Effort**: Very Low

### Recommendation

Implement **all four approaches in sequence** as a single coherent change, ordered by risk and dependency:

1. **Verbose guard** — tighten CLI defaults so `verbose=False` is truly the default in UI/API calls (no backtester code change, just caller policy).
2. **Shared klines cache** — add a module-level `@lru_cache` or explicit dict in `backend_nautilus/data/klines.py` (or `base_accumulator_actor.py`) keyed by `(data_dir, symbol, replay_start_ms)`. First actor loads, rest reuse. This alone should cut startup by ~70%.
3. **Bounded warmup** — layer on top of the shared cache by filtering parquet files before loading. Combines with (2) to cut both I/O count and DataFrame size.
4. **Vectorize dataframe loops** — replace `iterrows()` in `_resample_klines` and `bars_from_df` with `to_dict('records')` or vectorized construction. Validate with a fidelity test.

**Why this sequence?**
- (2) gives the biggest win with the lowest risk.
- (3) compounds the win and is already proven by `aggregate_klines()`.
- (4) is a safe cleanup with a clear fidelity validation path.
- (1) is policy and prevents regression.

### Risks

1. **Determinism regression**: Any change to startup data feeding must not alter the indicator values produced after warmup. `test_backtest_determinism.py` (smoke and full-day x3) is the mandatory gate.
2. **Memory leak in shared cache**: If the cache is module-level and not cleared between backtest runs in the same Python process (e.g., pytest session), memory grows. Mitigation: cache keyed weakly, or explicit `clear_klines_cache()` helper called by `engine_runner` and `run_backtest_nautilus.py` on teardown.
3. **Bounded warmup cutting too deep**: If `max_bars` is underestimated for an indicator, its history will be shorter than before, potentially changing percentile or divergence outputs. Mitigation: audit each actor's true lookback and add headroom (+20%). Add a fidelity test comparing full-load vs bounded-load outputs.
4. **Vectorized loop producing different float rounding**: `iterrows()` returns Python `float`; `to_dict('records')` also returns Python `float`, but column ordering or NaN handling may differ. Mitigation: fidelity test on synthetic data.
5. **Actor planner interaction**: If the shared cache is keyed by `replay_start_ms`, actor planner minimal-plan paths (which may not call `_load_klines_df()` at all) are unaffected. Good — no coupling introduced.

### Ready for Proposal

**Yes** — the scope is well understood, the fixes are fidelity-safe, and the biggest risk (determinism) is covered by existing tests.

What the orchestrator should tell the user:
> "Profiling confirms startup is the bottleneck, not per-tick processing. Four low-risk optimizations are ready: shared klines cache, bounded warmup, vectorized dataframe loops, and a verbose policy guard. Total estimated wall-time reduction for a single-day backtest: ~70-85%. The mandatory fidelity gate is `pytest backend_nautilus/tests/test_backtest_determinism.py`."
