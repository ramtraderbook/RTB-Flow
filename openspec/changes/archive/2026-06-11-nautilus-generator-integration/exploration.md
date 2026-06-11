# Exploration: nautilus-generator-integration (WU 3.6)

> Phase: explore · Project: rtb-flow-v1.0 · Store: hybrid
> Engram: `sdd/nautilus-generator-integration/explore`
> Date: 2026-06-10 · Builds on: SDD-2 (mass-batch evaluator)

## Executive Summary

The legacy Generator runs strategies SEQUENTIALLY one-at-a-time via `BacktestReplay`. Migrating
Auto+Manual modes to Nautilus is forced down ONE path by a hard constraint: `backend_nautilus` needs
the `.venv-nautilus` python, but FastAPI runs under the default venv → the main process CANNOT import
the Nautilus evaluator → it MUST run in a SUBPROCESS (the existing manual/LLM worker pattern).
Recommended first slice: Auto + Manual modes behind a `use_nautilus=True` flag, via a new Nautilus
subprocess worker that reuses `batch_evaluate_from_nautilus_cache`. LLM mode is DEFERRED (it's an
iterative LLM-feedback loop, incompatible with batch-first).

## Legacy Generator architecture

- `backend/generator/engine.py` `GeneratorEngine.run()` (~:177) iterates strategies in a plain `for` loop; `asyncio.create_task(_backtest_single())` is for cancellation, NOT concurrency. **NO parallelism — one strategy backtest at a time.**
- 3 modes / 3 paths:
  - **Auto** `POST /api/generator/run` → in-process asyncio task → `_backtest_single()`.
  - **Manual** `POST /api/generator/run-manual` → subprocess `worker_manual.py` → `BacktestReplay`.
  - **LLM** `POST /api/generator/llm/runs` → subprocess `worker.py` → `iterator.py` `BacktestReplay` per iteration (iterative).
- `_backtest_single()` (~:607): writes strategy YAML to tmpdir → BacktestConfig → checks LEGACY indicator cache (`_resolve_cache_dir` ~:739) → cache hit `replay_strategy_from_cache` else `BacktestReplay().run()` → returns `(metrics, equity_curve, trades)` → `FitnessEvaluator.evaluate()` → `FitnessResult`.

## Nautilus batch surface (reuse target)

- `backend_nautilus/backtest/nautilus_cache_evaluator.py::batch_evaluate_from_nautilus_cache` (~:418): input `strategy_names: list[str]` (YAML files on disk) + date range; loads DayCache once, fans out to N isolated contexts; returns `dict[name → (trades, metrics, strategy)]`; `result_class="SCREENING"`, `cache_source="nautilus_native"`. **HARD: `compat_fixed_slippage` only** (cache = screening). Synchronous (would block FastAPI loop → subprocess/to_thread). Requires the Nautilus-native cache (separate format/build script from legacy).

## Critical constraints

1. **venv isolation (BLOCKING)**: main FastAPI = default venv; `backend_nautilus` needs `.venv-nautilus`. Can't import the evaluator in-process → **subprocess required** (existing manual/LLM worker precedent).
2. **dicts vs named YAML files**: Auto generates in-memory strategy dicts (`StrategyCombinator`); the batch evaluator needs named YAML files → write all generated dicts to a shared tmpdir first, pass names (also enables single-load amortization).
3. **metric key mismatch**: `FitnessEvaluator` reads `avg_duration_seconds`; Nautilus emits `avg_duration` → 1-line adapter.
4. **`by_exit_reason` missing** from Nautilus metrics → minor UI breakdown loss, not a blocker.
5. **equity_curve format compatible** (`{equity, drawdown_pct, peak}`).
6. **DB schema**: the worker writes `FitnessResult` via the existing schema; `result_class` (SCREENING) is new → additive column migration.

## Approaches

| Approach | Pros | Cons | Effort |
|---|---|---|---|
| A — swap `_backtest_single` in-place | minimal surface | venv blocks in-process import; still sequential; no amortization | Medium (unviable) |
| B — new `NautilusGeneratorEngine` | clean | duplicates run loop; venv still unsolved | High (unviable) |
| **C — dual-path flag + Nautilus subprocess worker** (recommended) | solves venv (existing pattern); true batch amortization; zero legacy breakage; incremental | DB holds strategy YAML before worker; subprocess orchestration; cache pre-built; venv path from config | Med-High |

**Option C is the only viable path** (the venv constraint is physical).

## Recommended first slice (~400 lines)

**Auto + Manual modes, `use_nautilus=True` flag; LLM stays legacy.**
- NEW `backend_nautilus/generator/nautilus_batch_worker.py` (~150): reads run config from DB by run_id → writes all strategy dicts to tmpdir as YAMLs → `batch_evaluate_from_nautilus_cache` → adapts `avg_duration`→`avg_duration_seconds` → `FitnessEvaluator` per result → writes `FitnessResult` to DB → exits. Invoked via `.venv-nautilus` (path from `NAUTILUS_VENV_PATH` env/config, NOT hardcoded).
- MOD `backend/api/generator_routes.py`: add `use_nautilus: bool = False` to RunBody/RunManualBody; dispatch to the nautilus worker subprocess when set (~50-80).
- MOD frontend Generator config: a Nautilus engine toggle + "requires pre-built Nautilus cache" note (~20-30).
- **LLM deferred**: `StrategyIterator` needs each iteration's metrics to prompt the next — incompatible with pre-generate-all-then-batch. Separate future slice.

## Risks

1. venv path from config (`NAUTILUS_VENV_PATH`), never hardcoded.
2. Nautilus cache pre-build is a NEW UX dependency (separate format/script from legacy). Missing-cache → CLEAR UI error; **NEVER silently fall back to legacy** (would violate the SCREENING contract / mislead).
3. Scale: batch evaluator is single-process; 1000+ strategies may need chunking/worker pool — benchmark first.
4. LLM mode excluded (iterative; separate design).
5. DB additive `result_class` column.
6. `execution_mode` locked to compat (SCREENING); finalists → fresh `run_backtest_nautilus.py` replay. Communicate in UI: Generator-via-Nautilus always outputs SCREENING.

## Constraints

Fidelity inviolable: Generator-via-Nautilus = SCREENING; finalists = fresh replay; no silent legacy fallback. Don't break the legacy `backend/` (still runs supervisor/AI). strict_tdd; .venv-nautilus 3.14; LLM Generator tests in root `tests/`.

## Next
`sdd-propose`.
