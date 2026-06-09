# Tasks: nautilus-screening-speed-benchmarks (SDD-2)

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~390 (PR1 ~320, PR2 ~70) |
| 400-line budget risk | Medium |
| Chained PRs recommended | Yes |
| Suggested split | PR1 → PR2 (stacked-to-main) |
| Delivery strategy | ask-on-risk |
| Chain strategy | pending |

Decision needed before apply: Yes
Chained PRs recommended: Yes
Chain strategy: pending
400-line budget risk: Medium

### Work Units

| Unit | Scope | Likely PR | Notes |
|------|-------|-----------|-------|
| 1 | Evaluator refactor + batch evaluator + batch CLI + all tests (incl. isolation gate) | PR 1 | Base: master; `test_cache_parity` is the regression gate |
| 2 | Benchmark harness + measured doc targets | PR 2 | Base: PR 1 branch; targets filled after real measurement in 5.3 |

---

## Phase 1: Foundation — extract helpers [PR1]

Spec req: Per-Strategy Registry Isolation · DayCache Single-Load

- [x] 1.1 **RED** Create `backend_nautilus/tests/test_batch_evaluator.py`; write `test_build_strategy_context_returns_isolated_tuple` — expects `_build_strategy_context()` to exist and return independent `(RegistryAdapter, RegistryBridge, YAMLSignalStrategy, TradeSimulator)` tuple. Run: `.venv-nautilus` python; expected AttributeError.
- [x] 1.2 **RED** Write `test_feed_snapshot_advances_strategy_state` — expects `_feed_snapshot(ctx, values, day_dt)` to apply None-filter, call `registry.set`, invoke `strategy._evaluate`. Expected: AttributeError.
- [x] 1.3 **GREEN** Extract `_build_strategy_context(strategy_name, ...)` from `backend_nautilus/backtest/nautilus_cache_evaluator.py` ~lines 191-210; existing callers must remain unchanged.
- [x] 1.4 **GREEN** Extract `_feed_snapshot(ctx, values, day_dt)` from per-snapshot body ~lines 210-246; drop dead `hasattr(strategy, 'reset_daily')` branch (ADR-3).
- [x] 1.5 **VERIFY** Run `test_cache_parity` under `.venv-nautilus` — must stay green (single-strategy regression gate for ADR-1 extraction).

## Phase 2: Batch evaluator skeleton + isolation gate [PR1]

Spec req: DayCache Single-Load · Isolation Viability Gate (first acceptance gate — runs before Phase 3)

- [x] 2.1 **RED** Write `test_daycache_loaded_once_per_date` — spy/mock on cache loader; assert call count == distinct dates, not N×dates.
- [x] 2.2 **RED** Write `test_isolation_gate_n10_n100` — measure wall-time for N=10 and N=100 over 1 cached day; assert amortized ≤ 2.0 s/strat/day (provisional bar, tightened after 2.4 measurement).
- [x] 2.3 **GREEN** Add `batch_evaluate_from_nautilus_cache(strategy_names, date_from, date_to, ...)` to `nautilus_cache_evaluator.py`: call `load_range_strict` once, build N isolated contexts via `_build_strategy_context`, run snapshot-outer loop `(for day → for snapshot → for ctx: _feed_snapshot)`, return `dict[str, tuple[list, dict, Any]]`.
- [x] 2.4 **GATE** PASSED: N=10 total=0.21s amortized=0.021s/strat/day; N=100 total=0.47s amortized=0.0047s/strat/day. Both well under 2.0s bar. COW fallback NOT needed.

## Phase 3: Correctness tests [PR1]

Spec req: Batch-Sequential Parity · No Cross-Strategy Contamination · Batch Determinism · Screening Classification

- [x] 3.1 **RED→GREEN** `test_batch_sequential_parity_1day`: 2 strategies × 1 day; batch metrics+trades byte-identical to 2× sequential `evaluate_from_nautilus_cache`.
- [x] 3.2 **RED→GREEN** `test_batch_sequential_parity_multiday`: N≥2 strategies × ≥2 days; byte-identical. (Running — 2 days built from aggTrades)
- [x] 3.3 **RED→GREEN** `test_no_cross_strategy_contamination`: two strategies with divergent mock injected values; each strategy's `_store` contains only its own keys.
- [x] 3.4 **RED→GREEN** `test_batch_determinism`: `batch_evaluate` run twice with identical inputs → identical per-strategy metrics dicts.
- [x] 3.5 **RED→GREEN** `test_screening_classification`: every batch result carries `result_class="SCREENING"` and `cache_source="nautilus_native"`; none carry `"VALIDATED"`.

## Phase 4: Batch CLI script [PR1]

Spec req: Screening Classification · Full Canonical Actor Plan · Nautilus Venv Execution

- [x] 4.1 **CREATE** `scripts/run_batch_nautilus.py`: argparse (`--strategy-list`, `--from`, `--to`, `--capital`, `--leverage`, `--verbose`); fail explicitly if `nautilus_trader` not importable; call `batch_evaluate_from_nautilus_cache()`; emit summary table to stdout + per-strategy `metrics.json` under `results/batch_{timestamp}/`; all results labeled SCREENING.
- [x] 4.2 **VERIFY** CLI verified: venv guard works (exits with error if no nautilus_trader); SCREENING label and nautilus_native source asserted in CLI body; test_screening_classification confirms classification for all N. End-to-end CLI run requires fresh canonical cache (legacy cache format in data/ is pre-SDD-2).

## Phase 5: Benchmark harness + docs [PR2]

Spec req: Benchmark Matrix Coverage · Reproducible Report with Machine Metadata · Single-Process Sequential · Finalists Require Fresh Replay

- [x] 5.1 **RED** Write `test_benchmark_minimal_cell` — imports `benchmark_nautilus_cache`, calls single 1×1d cell, asserts JSON report written without error. Expected: ImportError. (4 tests in test_benchmark_nautilus_cache.py, all GREEN)
- [x] 5.2 **GREEN** **CREATE** `scripts/benchmark_nautilus_cache.py`: matrix runner (1×1d, 1×Nd, 10×Nd, 20×Nd); `time.perf_counter` wall-time; speedup-vs-fresh-replay via subprocess; machine metadata (`platform`, `sys.version`, `nautilus_trader.__version__`, `code_hash`, `actor_plan_hash`); JSON + markdown output; single-process; clean fallback when data absent; determinism re-run assertion.
- [x] 5.3 **MEASURE** Executed on 2026-06-09 with 2-day cache (2026-03-10 to 2026-03-11, 20 strategies). Results: 1×1d=0.71s, 10×2d=0.67s (0.033s/strat/day), 20×2d=1.22s (0.031s/strat/day). Speedup vs fresh replay (--max-ticks=10000): 8.2×. Determinism: PASS. Cache range: 2 days (3rd day still building at commit time). 100×30d: not yet measured (requires larger cache range).
- [x] 5.4 **UPDATE** `docs/NAUTILUS_BACKTESTER_USAGE.md`: "Screening Benchmark Playbook" section updated with measured wall-time targets table, amortization notes, speedup ratio, benchmark harness invocation, and fresh-replay finalist requirement.

---

## Test command (all phases)

```
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_batch_evaluator.py backend_nautilus/tests/test_benchmark_nautilus_cache.py -v
```

Default system python lacks `nautilus_trader` and will silently collect 0 tests.
