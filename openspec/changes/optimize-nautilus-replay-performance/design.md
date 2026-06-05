# Design: Optimize Nautilus Replay Performance

## Technical Approach

Optimize only the canonical non-cached Nautilus replay startup path. Indicator calculators, bar-close cadence, signal evaluation, and execution semantics remain unchanged. The change makes warmup data access shared and bounded, then replaces slow DataFrame row iteration with equivalent vectorized/grouped conversion. Cached replay paths remain untouched.

## Architecture Decisions

| Decision | Choice | Alternatives considered | Rationale |
|---|---|---|---|
| Shared warmup source | Add process-scoped helpers in `backend_nautilus/data/klines.py`: `load_klines_1m_df(...)`, `clear_klines_cache()`, and optional `max_bars_by_tf`/`lookback_days`. | Cache inside each actor; global singleton in `engine_runner.py`. | Keeps I/O policy in the data layer and lets actors keep current seed math. |
| Actor access | `BaseAccumulatorActor._load_klines_df()` delegates to `load_klines_1m_df()`; `CVDActor` stops duplicating parquet load and uses the base helper. | Pass DataFrame into actor constructors. | Avoids constructor churn across manual/kernel paths and preserves actor contracts. |
| Bounded warmup | Compute required 1m file window from actor-declared `WARMUP_MAX_BARS_BY_TF` plus 20% headroom; if any actor has unknown/unbounded need, load full history. | Hard-code days; always load last N days. | Fidelity-safe: bounded only when the required history is known. |
| Vectorization | Replace `iterrows()` in `_resample_klines()` and `bars_from_df()` with grouped aggregation + `to_dict("records")`/`itertuples()`. | Rewrite calculators; use Nautilus catalog only. | Speeds conversion without touching indicator math or execution truth. |
| Verbose guard | Keep CLI `--verbose` and `--progress`; API/UI command appends only `--progress`, never `--verbose`; change `BacktestConfig.verbose` default to `False`. | Remove verbose support. | Normal runs stay quiet while explicit CLI debug remains available. |

## Data Flow

```text
API/UI ──no --verbose──→ run_backtest_nautilus.py --progress
                                   │
                                   ▼
engine_runner builds actors ──→ Actor._seed_all()
                                   │
                                   ▼
BaseAccumulatorActor._load_klines_df()
                                   │
                                   ▼
data/klines.py shared cache ──→ bounded parquet files ──→ sorted 1m DataFrame
                                   │
                                   ▼
existing actor resample/seed math ──→ calculators ──→ registry snapshots
```

## File Changes

| File | Action | Description |
|---|---|---|
| `backend_nautilus/data/klines.py` | Modify | Add shared 1m DataFrame loader/cache, bounded file selection, cache clear, and vectorized aggregation helpers while preserving `aggregate_klines()` contract. |
| `backend_nautilus/indicators/base_accumulator_actor.py` | Modify | Delegate loading to shared helper; vectorize `_resample_klines()` output construction; expose overridable warmup requirement metadata. |
| `backend_nautilus/indicators/orderflow/cvd_actor.py` | Modify | Replace duplicate full-history load/resample with base helper and shared resampler. |
| `backend_nautilus/indicators/orderflow/delta_actor.py` | Modify | Declare bounded warmup needs; keep existing seeding format. |
| `backend_nautilus/indicators/general/general_accumulators_actor.py` | Modify | Declare bounded warmup needs for volume/trade rolling windows. |
| `backend_nautilus/data/catalog_helpers.py` | Modify | Vectorize `bars_from_df()` grouped row conversion. |
| `backend_nautilus/backtest/engine_runner.py` | Modify | Clear shared klines cache after each run/build lifecycle. |
| `scripts/run_backtest_nautilus.py` | Modify | Ensure non-debug defaults are quiet; retain `--verbose` as explicit debug. |
| `backend_nautilus/api/backtest_routes.py` | Modify | Test/guard API command construction: `--progress` allowed, `--verbose` forbidden. |
| `backend_nautilus/tests/*` | Modify/Create | Add fidelity, determinism, verbose, and performance smoke tests. |

## Interfaces / Contracts

```python
def load_klines_1m_df(data_dir, replay_start_ms, symbol="btcusdt", *, max_bars_by_tf=None, force_full=False) -> pd.DataFrame | None
def clear_klines_cache() -> None
```

Bounded loading MUST include only klines with `open_time < replay_start_ms`, MUST sort by `open_time`, and MUST fall back to full load when required bars cannot be proven.

## Testing Strategy

| Layer | What to Test | Approach |
|---|---|---|
| Unit | Bounded file selection and cache reuse/clear | Synthetic dated parquet list; assert one load, stable ordering, full fallback on unknown. |
| Unit | Vectorized equivalence | Compare old-loop fixture output vs new `_resample_klines()` and `bars_from_df()` within `1e-10`. |
| Integration | Replay determinism | Extend `backend_nautilus/tests/test_backtest_determinism.py` smoke x3/full-day x3. |
| Integration | Warmup fidelity | Run same strategy with full warmup vs bounded warmup and compare metrics/trade keys. |
| API | Verbose guard | Assert `backend_nautilus/api/backtest_routes.py` command has `--progress` but not `--verbose`. |
| Performance | Focused smoke | One-day non-cached replay or `max_ticks=50000`; assert startup below baseline threshold, marked non-flaky/slow. |

## Migration / Rollout

No data migration required. Roll out in independent slices: verbose guard, shared loader, bounded warmup, vectorization. Keep a `force_full` fallback available for diagnosis and rollback. If any fidelity or determinism test fails, revert the slice or force full warmup while retaining safe verbose/cache cleanup changes.

## Open Questions

- [ ] Exact `WARMUP_MAX_BARS_BY_TF` values must be audited from each calculator before enabling bounded mode for that actor.
