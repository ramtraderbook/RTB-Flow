# Design: nautilus-generator-integration (WU 3.6)

> Phase: design · Project: rtb-flow-v1.0 · Store: hybrid
> Engram: `sdd/nautilus-generator-integration/design` · Reads: proposal #1510, exploration
> Date: 2026-06-10

## Technical Approach

Dual-path flag (`use_nautilus`) on the Auto/Manual generator routes. When set, the route stages
the generated strategies + run config in the DB (by `run_id`) and spawns a **new subprocess worker**
under `.venv-nautilus` that reuses SDD-2's `batch_evaluate_from_nautilus_cache`. The worker
materializes strategies to a tmpdir, evaluates them in a single amortized cache load, adapts metric
keys, runs `FitnessEvaluator.evaluate()` per result, and writes `generator_strategies` rows tagged
`result_class="SCREENING"`. Legacy path (`use_nautilus=false`) is untouched and remains the default.
This mirrors the existing `worker_manual.py` Popen/log/watcher precedent (routes ~:684-784).

## Architecture Decisions

| # | Decision | Choice | Rejected | Rationale |
|---|----------|--------|----------|-----------|
| 1 | Engine wiring | Dual-path flag + Nautilus subprocess worker (Option C) | A: swap `_backtest_single` in-place; B: parallel `NautilusGeneratorEngine` | venv isolation is physical — main FastAPI (default venv) cannot import `backend_nautilus`. Subprocess is forced; A/B die on it. C reuses the manual/LLM worker pattern, zero legacy breakage. |
| 2 | Strategy staging | Route generates dicts via combinator (default venv) and stages YAML strings in `config_json`; worker materializes to tmpdir as named YAMLs | Have worker import combinator under .venv-nautilus | Keeps heavy generation in the venv that already imports it; worker stays thin and only needs `batch_evaluate` + `FitnessEvaluator`. |
| 3 | venv path | Resolve from `NAUTILUS_VENV_PATH` env, fallback to a `config.py` value; validate existence, clear error if missing. `subprocess.Popen([venv_python, "-m", ...])` | Hardcode like `run_batch_nautilus.py` (`NAUTILUS_ROOT` literal) | Hardcoding breaks on any other machine and violates the secrets/paths-from-config invariant. |
| 4 | Missing/stale cache (FIDELITY) | Worker lets `batch_evaluate` raise `CacheMissError`/`CacheStaleError` (cache.py:52,318), catches them, calls `mark_run_failed` with a distinct prefixed `error_message` (`NAUTILUS_CACHE_MISSING: ...`), exits non-zero. NEVER falls back to legacy. | Silent legacy fallback; generic 500 | Fallback would mislabel cache-backed SCREENING as a clean run — violates the SCREENING contract. The distinct prefix lets the UI render a specific "pre-build the Nautilus cache" message. |
| 5 | DB + result_class | Add `result_class` to `FitnessResult` (default `"LEGACY"`) + migration v11 `ALTER TABLE generator_strategies ADD COLUMN result_class TEXT DEFAULT 'LEGACY'` + extend `save_run` INSERT. Worker sets `"SCREENING"`. | New SCREENING-only write path | Single write path; additive + backward-compatible (existing rows default LEGACY); reuses `_get_table_columns` idempotent migration pattern (storage.py:291-308). |
| 6 | Metric adapter | Worker remaps Nautilus `avg_duration` → `avg_duration_seconds` before `FitnessEvaluator.evaluate()` (fitness.py:149 reads it). `by_exit_reason` absent → empty `exit_reasons_summary` (minor UI loss, non-blocking). | Change FitnessEvaluator | Evaluator is shared by legacy; adapt at the boundary, not the core. |
| 7 | Frontend | Engine toggle + "requires pre-built Nautilus cache" note in Generator config; SCREENING badge on results | Full results redesign | Minimal surface; badge reads the new `result_class` field. |

## Data Flow

    POST /run|/run-manual {use_nautilus:true}
        │ route: combinator.generate_* → YAML strings staged in config_json (by run_id)
        ▼
    spawn Popen([NAUTILUS_VENV_PATH python, -m backend_nautilus.generator.nautilus_batch_worker,
                 run_id, --db-path, --cache-dir])  ──→  legacy path unchanged when false
        ▼
    worker: read config_json → write YAMLs to tmpdir → batch_evaluate_from_nautilus_cache (1 load)
        │   on CacheMiss/Stale → mark_run_failed("NAUTILUS_CACHE_MISSING:") → exit (NO fallback)
        ▼   adapt metrics → FitnessEvaluator.evaluate() per result → result_class="SCREENING"
    save_run → generator_strategies rows  ──→  UI polls /runs/{run_id}, shows SCREENING badge

## File Changes

| File | Action | Description |
|------|--------|-------------|
| `backend_nautilus/generator/nautilus_batch_worker.py` | Create | ~150-line subprocess: DB read by run_id, tmpdir YAMLs, batch_evaluate, metric adapter, FitnessEvaluator, SCREENING rows, cache-miss error. |
| `backend/api/generator_routes.py` | Modify | `use_nautilus: bool=False` on RunBody/RunManualBody; stage strategies in config_json; dispatch branch spawning the Nautilus worker (mirror manual Popen ~:684-784). |
| `backend/generator/fitness.py` | Modify | Add `result_class: str = "LEGACY"` to `FitnessResult`. |
| `backend/generator/storage.py` | Modify | Migration v11 (`result_class` column) + `save_run` INSERT/columns. |
| `backend/config.py` | Modify | `NAUTILUS_VENV_PATH` fallback constant. |
| `frontend/src/.../Generator config + results` | Modify | Nautilus toggle, cache note, SCREENING badge. |

## Worker Subprocess Contract

`{venv_python} -m backend_nautilus.generator.nautilus_batch_worker <run_id> --db-path PATH --cache-dir PATH`.
Reads `generator_runs.config_json` (date_from/to, capital, leverage, fees, `generated_strategies: [{name, yaml}]`),
marks run `in_progress`, materializes YAMLs to a TemporaryDirectory, calls `batch_evaluate_from_nautilus_cache(strategy_names, date_from, date_to, …, strategies_dir=tmp, cache_dir=…)`
→ `dict[name → (trades, metrics, strategy)]` (`result_class=SCREENING`, `cache_source=nautilus_native`),
adapts metrics, evaluates fitness, builds `GeneratorResult`, `storage.save_run`. Reports via DB status rows
(mirrors manual worker); route watcher emits `generator_progress` WS on exit.

## Testing Strategy

| Layer | What | Approach |
|-------|------|----------|
| Unit (.venv-nautilus) | worker: metric adapter, SCREENING tag, FitnessResult rows | mock `batch_evaluate_from_nautilus_cache` or tiny cache fixture; assert rows + `result_class` |
| Unit (.venv-nautilus) | missing-cache | inject `CacheMissError` → assert run marked failed w/ `NAUTILUS_CACHE_MISSING` prefix, NO legacy call |
| Integration | routes dispatch | flag true → Nautilus Popen spawned; false → legacy path; assert no `backend_nautilus` import on main |
| Regression | legacy generator (root `tests/`) | unchanged — confirm green |

## Migration / Rollout

Additive migration v11 (`result_class` default `LEGACY`); existing rows untouched. Flag defaults off →
zero behavior change until an operator opts in. Nautilus-native cache pre-build is an operator
prerequisite (not built here); missing → clear UI error.

## Open Questions

- [ ] Scale: batch evaluator is single-process; benchmark 1000+ strategies before deciding on chunking (follow-up).
