# Tasks: optimize-nautilus-replay-performance

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | 280–380 |
| 400-line budget risk | Medium |
| Chained PRs recommended | No |
| Suggested split | Single PR (4 independent additive slices) |
| Delivery strategy | ask-on-risk |
| Chain strategy | pending |

Decision needed before apply: No
Chained PRs recommended: No
Chain strategy: pending
400-line budget risk: Medium

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | Verbose guard + BacktestConfig default | PR 1 | Self-contained; no fidelity risk |
| 2 | Shared klines loader/cache + clear | PR 1 | New functions in klines.py; isolated |
| 3 | Bounded warmup with actor declarations | PR 1 | Depends on Unit 2; careful but additive |
| 4 | Vectorized resample + bars_from_df | PR 1 | Depends on Unit 2+3; equivalence-tested |

---

## Phase 1: Verbose Guard

- [x] 1.1 In `backend_nautilus/backtest/config.py`, change `verbose: bool = True` → `verbose: bool = False` on line 61.
- [x] 1.2 In `backend_nautilus/api/backtest_routes.py`, verify API command construction uses `--progress` only, never `--verbose`. Add assertion test.
- [x] 1.3 In `scripts/run_backtest_nautilus.py`, confirm `--verbose` / `--progress` remain as CLI debug flags (no change needed — behavior unchanged for explicit CLI users).
- [x] 1.4 Add test in `backend_nautilus/tests/test_backtest_determinism.py`: smoke run without `--verbose` produces no per-tick log output.

## Phase 2: Shared Klines Loader/Cache

- [x] 2.1 In `backend_nautilus/data/klines.py`, add module-level `_klines_cache: dict = {}` after imports.
- [x] 2.2 Add `load_klines_1m_df(data_dir, replay_start_ms, symbol="btcusdt", *, max_bars_by_tf=None, force_full=False) -> pd.DataFrame | None` that:
  - Returns cached DataFrame if key `(str(data_dir), symbol, replay_start_ms)` exists.
  - On cache miss: loads, sorts by open_time, caches, and returns the DataFrame.
  - Respects I-8 filter (bars with `open_time` < `replay_start_ms`) and sorted order.
- [x] 2.3 Add `clear_klines_cache() -> None` that empties `_klines_cache`.
- [x] 2.4 In `backend_nautilus/backtest/engine_runner.py`, call `clear_klines_cache()` at the end of `build_registry_and_actors()` (after actor seeding) and at the end of `run_replay_loop()` (after finalize).
- [x] 2.5 Write test in `backend_nautilus/tests/test_klines_aggregation.py`: two calls with same args return same DataFrame identity; `clear_klines_cache()` empties the dict.

## Phase 3: Bounded Warmup

- [x] 3.1 In `backend_nautilus/indicators/base_accumulator_actor.py`, add class attribute `WARMUP_MAX_BARS_BY_TF: dict[str, int] | None = None` to `BaseAccumulatorActor`. Subclasses override.
- [x] 3.2 Add `max_bars_by_tf()` method to `BaseAccumulatorActor` that returns `WARMUP_MAX_BARS_BY_TF` (or `None` if not set).
- [x] 3.3 Add `_load_klines_bounded()` helper in `BaseAccumulatorActor` that calls `load_klines_1m_df(self._data_dir, replay_start_ms, max_bars_by_tf=self.max_bars_by_tf())` instead of the current `_load_klines_df()`.
- [x] 3.4 Update `_load_klines_df()` to delegate to `_load_klines_bounded()` — removes duplicate load logic; the shared helper does the bounded file selection.
- [x] 3.5 In `CVDActor` (`backend_nautilus/indicators/orderflow/cvd_actor.py`): remove duplicate `_load_klines_df()` / resample code; use base class `_load_klines_bounded()` for warmup instead of `aggregate_klines()` in `_seed_all_from_parquet()`.
- [x] 3.6 In `DeltaActor` (`backend_nautilus/indicators/orderflow/delta_actor.py`): declare `WARMUP_MAX_BARS_BY_TF` with audited lookback values for its rolling windows.
- [x] 3.7 In `GeneralAccumulatorsActor` (`backend_nautilus/indicators/general/general_accumulators_actor.py`): declare `WARMUP_MAX_BARS_BY_TF` for volume/trade rolling windows.
- [x] 3.8 Audit `WARMUP_MAX_BARS_BY_TF` values: compute required bars = `max_bars * interval_s / 86_400 * 1.2` (20% headroom). If any actor cannot declare a bound, it falls back to unbounded (full history).
- [x] 3.9 Write test: bounded warmup vs full warmup produces identical indicator values within 1e-10.

## Phase 4: Vectorized Conversion

- [x] 4.1 In `backend_nautilus/data/klines.py`, refactor `aggregate_klines()` groupby loop (lines 111-129): replace `for bucket_key, group in filtered.groupby(...)` + `iterrows()` with `to_dict('records')` over grouped result columns.
- [x] 4.2 In `backend_nautilus/indicators/base_accumulator_actor.py`, refactor `_resample_klines()` (lines 181-190): replace `for _, row in grouped.iterrows()` with `itertuples()` or direct column access on the grouped DataFrame.
- [x] 4.3 In `backend_nautilus/data/catalog_helpers.py`, refactor `bars_from_df()` (lines 112-125): replace `for period_start, row in grouped.iterrows()` with `itertuples()` over grouped result.
- [x] 4.4 Write test `backend_nautilus/tests/test_catalog_helpers.py`: synthetic DataFrame fixture; compare old vs new output field-by-field; assert all values match within 1e-10.
- [x] 4.5 Write test `backend_nautilus/tests/test_klines_aggregation.py`: vectorized `aggregate_klines()` output matches iterrows reference on 30-day synthetic data for all TFs.

## Phase 5: Integration + Determinism Gate

- [x] 5.1 Run `pytest backend_nautilus/tests/test_backtest_determinism.py::TestBacktestDeterminism::test_smoke_determinism_x3 -v` — must pass with identical keys. Verified via bounded Phase 5 run: smoke/verbose subset passed (`3 passed, 5 deselected`, 60.09s).
- [x] 5.2 Run `pytest backend_nautilus/tests/test_backtest_determinism.py::TestBacktestDeterminism::test_full_day_determinism_x3 -v` — must pass with identical keys. Passed in 755.23s (12:35), 3 full-day identical backtests.
- [ ] 5.3 Run performance smoke: single-day bounded replay with `--max-ticks 50000`; assert startup wall time < baseline * 0.4 (60% reduction target). Executed bounded smoke in ~8.2s vs 13.7s baseline (~40% reduction); significant improvement, target not yet met.
- [x] 5.4 Verify verbose=False in `BacktestConfig` is respected: run without `--verbose` and check no per-tick `progress_every` output. Verified by verbose-guard smoke tests.

---

## Phase 6: Cache Reuse for aggregate_klines* (Post-Phase-5 Optimization)

- [x] 6.1 In `backend_nautilus/data/klines.py`, refactor `aggregate_klines()` to delegate parquet loading to `load_klines_1m_df(data_dir, replay_start_ms, force_full=True)` instead of reading parquet directly. Apply I-8 bucket filter, sort, and aggregate on a `.loc[mask].copy()` of the cached DataFrame — never mutate the cache. Preserve `max_bars` truncation.
- [x] 6.2 In `backend_nautilus/data/klines_1d.py`, refactor `aggregate_klines_1d()` to import and use `load_klines_1m_df()` + vectorized `groupby().agg()`. Preserve I-8, `max_days` truncation, and output keys. Remove direct parquet read loop.
- [x] 6.3 Add tests `E.1`–`E.7` in `backend_nautilus/tests/test_klines_aggregation.py`:
  - Cached `aggregate_klines_1h` / `aggregate_klines_1d` / `aggregate_klines_5m` output == direct parquet-read reference
  - Second call does NOT trigger `pd.read_parquet` (cache hit verified via mock)
  - Cold-cache vs hot-cache output identity
  - `max_bars` and `max_days` truncation preserved through cache path
- [x] 6.4 Run Phase 6 tests and confirm all pass. 34 aggregation + 5 klines_1d + 27 parity + 1 determinism smoke = all green.

---

## Implementation Order

1. **Phase 1 (Verbose guard)** — always first: no dependency on any other change. Guards against noisy logs during development of later phases.
2. **Phase 2 (Shared cache)** — foundation for bounded warmup. Adding `load_klines_1m_df()` + `clear_klines_cache()` before touching actor warmup.
3. **Phase 3 (Bounded warmup)** — depends on Phase 2. The `_load_klines_bounded()` path reuses the shared cache.
4. **Phase 4 (Vectorization)** — independent of Phases 2–3 but depends on the `load_klines_1m_df()` interface being stable. Can run in parallel with Phase 3.
5. **Phase 5 (Integration tests)** — after all 4 phases complete. The mandatory determinism gate.

## Key Files to Modify

| File | Phase | Change |
|------|-------|--------|
| `backend_nautilus/backtest/config.py` | 1 | `verbose=False` |
| `backend_nautilus/api/backtest_routes.py` | 1 | Guard assertion |
| `backend_nautilus/data/klines.py` | 2, 4 | Add cache + vectorized helpers |
| `backend_nautilus/indicators/base_accumulator_actor.py` | 2, 3, 4 | Bounded loader + vectorized resample |
| `backend_nautilus/indicators/orderflow/cvd_actor.py` | 3 | Use base helper |
| `backend_nautilus/indicators/orderflow/delta_actor.py` | 3 | Declare warmup bounds |
| `backend_nautilus/indicators/general/general_accumulators_actor.py` | 3 | Declare warmup bounds |
| `backend_nautilus/data/catalog_helpers.py` | 4 | Vectorized `bars_from_df()` |
| `backend_nautilus/backtest/engine_runner.py` | 2 | Call `clear_klines_cache()` on teardown |
| `backend_nautilus/tests/test_backtest_determinism.py` | 5 | Smoke + full-day x3 |
| `backend_nautilus/tests/test_klines_aggregation.py` | 4, 5 | Vectorized equivalence |
| `backend_nautilus/tests/test_catalog_helpers.py` | 4 | bars_from_df equivalence |

## Phase 7: Per-Tick Datetime Allocation Reduction — Reverted

- [x] 7.1 Profiled `PriceLevelTracker`/`VWAPMultiPeriod` datetime allocation reduction as a candidate optimization.
- [x] 7.2 Implemented parity-tested prototype, then measured 50k tick smoke.
- [x] 7.3 Reverted prototype because wall-time impact was noise (`~7.76s` after Phase 6 vs `~7.72s` after Phase 7) while touching sensitive temporal internals.

### Decision
Do not keep Phase 7. It was technically correct in tests, but not performance-significant enough to justify changing temporal state internals in a fidelity-critical backtester.

---

## Open Questions

- [x] **WARMUP_MAX_BARS_BY_TF audit** — values for DeltaActor and GeneralAccumulatorsActor must be confirmed before Phase 3 implementation. Unknown values → fallback to `force_full=True` in bounded helper (safe).
