# Proposal: Optimize Nautilus Replay Performance

## Intent

Full streaming replay (the canonical fidelity path) spends ~70-90% of wall time in startup/warmup, not tick processing. Multiple actors independently load all 470 klines_1m parquet files and resample multi-million-row DataFrames via slow `iterrows()` loops. This change eliminates redundant I/O, bounds warmup to required history, and vectorizes dataframe conversion — without altering indicator math, signal cadence, or execution truth.

## Scope

### In Scope
- Shared klines warmup cache (process-scoped, one load per backtest run)
- Bounded warmup with actor-declared `max_bars` + lookback_days filtering
- Vectorized `bars_from_df()` and `_resample_klines()` replacing `iterrows()`
- Verbose guard: enforce `verbose=False` as default in UI/API paths

### Out of Scope
- Cached indicator stream path (`--use-indicator-cache`) — untouched
- Indicator math or signal evaluation cadence
- Any change to `backend/` (LEGACY)
- Cache becoming execution truth — non-cached replay remains canonical

## Capabilities

### New Capabilities
None.

### Modified Capabilities
- `fidelity`: Add scenarios for bounded-warmup fidelity parity and vectorized-loop fidelity parity (full-load vs bounded-load outputs must match within 1e-10)

## Approach

Implement four optimizations in dependency order:

1. **Verbose guard** — policy enforcement: `args.verbose` defaults `False`; UI/API callers never pass `True`.
2. **Shared klines cache** — module-level dict in `backend_nautilus/data/klines.py` keyed by `(data_dir, symbol, replay_start_ms)`. First actor loads; rest reuse. Explicit `clear_klines_cache()` called on teardown.
3. **Bounded warmup** — filter parquet files to `[replay_start - lookback_days, replay_start]` before loading. Each actor declares `max_bars_needed`; base helper uses the max across actors with +20% headroom. Reuses bounded-lookup logic already proven in `aggregate_klines()`.
4. **Vectorize dataframe loops** — replace `iterrows()` in `_resample_klines()` and `bars_from_df()` with `to_dict('records')` or vectorized construction. Validate with fidelity test on synthetic data.

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend_nautilus/data/klines.py` | Modified | Add shared cache dict + `clear_klines_cache()` |
| `backend_nautilus/indicators/base_accumulator_actor.py` | Modified | Bounded warmup, vectorized resample, use shared cache |
| `backend_nautilus/data/catalog_helpers.py` | Modified | Vectorize `bars_from_df()` |
| `backend_nautilus/indicators/orderflow/cvd_actor.py` | Modified | Use base helper instead of duplicate load logic |
| `backend_nautilus/indicators/orderflow/delta_actor.py` | Modified | Use base helper instead of duplicate load logic |
| `backend_nautilus/indicators/general/general_accumulators_actor.py` | Modified | Use base helper instead of duplicate load logic |
| `backend_nautilus/backtest/engine_runner.py` | Modified | Call `clear_klines_cache()` on teardown |
| `scripts/run_backtest_nautilus.py` | Modified | Ensure `verbose=False` default for non-debug paths |
| `backend_nautilus/tests/test_backtest_determinism.py` | Modified | Add bounded-warmup and vectorized-loop fidelity scenarios |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| Determinism regression from startup changes | Medium | `test_backtest_determinism.py` (smoke + full-day x3) is mandatory gate |
| Shared cache memory leak across pytest runs | Low | Explicit `clear_klines_cache()` on teardown; cache lifetime = one run |
| Bounded warmup cuts history too deep | Low | Audit each actor's true lookback + 20% headroom; fidelity test full vs bounded |
| Vectorized loop produces different float rounding | Low | Fidelity test on synthetic data comparing old vs new output |

## Rollback Plan

Each optimization is independent and can be reverted separately by reverting its commit. The shared cache and bounded warmup changes are additive (new code path, old path preserved behind flag). If determinism tests fail at any step, revert that step and proceed with remaining optimizations.

## Dependencies

- `backend_nautilus/tests/test_backtest_determinism.py` — existing determinism gate
- `backend_nautilus/data/klines.py:aggregate_klines()` — proven bounded-lookup logic to reuse

## Success Criteria

- [ ] `pytest backend_nautilus/tests/test_backtest_determinism.py` passes bit-exact (smoke + full-day x3)
- [ ] Single-day full streaming replay wall time reduced by ≥60% vs current baseline
- [ ] No indicator values changed at any tick (fidelity parity: full-load vs bounded-load within 1e-10)
- [ ] `verbose=False` enforced in all non-CLI paths (no per-tick logging regression)
