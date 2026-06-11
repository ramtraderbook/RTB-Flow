# Design: Nautilus Generator LLM Dispatch

> Phase: design · Project: rtb-flow-v1.0 · Store: hybrid
> Builds on: proposal (#1522), explore-llm (#1521), auto-dispatch (#1520, PR #13)
> Option A (per-iteration batch-of-1 micro-run) is FIXED. Not re-litigated.

## Technical Approach

LLM mode keeps its per-iteration feedback loop intact and gains Nautilus SCREENING by
crossing the venv boundary once per iteration via an ephemeral **micro-run** (a `generated_strategies:[{name,yaml}]` batch of exactly 1) handed to the UNCHANGED `nautilus_batch_worker`. A new flag `use_nautilus` is threaded route → config_json → worker → engine → iterator (default `False`). When true, `_run_iteration` swaps `asyncio.to_thread(_compute_heavy_sync)` (legacy `BacktestReplay`) for `_eval_via_nautilus_subprocess`; everything else (PromptBuilder, provider.generate, ResponseParser, validation, persistence) is byte-identical.

## Architecture Decisions

| Decision | Choice | Rejected | Rationale |
|---|---|---|---|
| Eval unit | Batch-of-1 micro-run per iteration | Long-lived IPC worker (B); round batching (C) | Reuses worker unchanged; preserves N→N+1 feedback (the value of LLM mode) |
| Venv path resolution | Route guards `_get_nautilus_venv_python()` before DB write; iterator re-resolves `NAUTILUS_VENV_PATH` from `backend.config` at eval time | Embed path in config_json | Mirrors Auto path; worker runs in main venv and can import backend.config |
| Micro-run cleanup | `storage.delete_run(micro_id)` after reading the FitnessResult row | Leave for audit; ephemeral flag + startup sweep | No row accumulation; delete_run already cascades strategies |
| Fitness transport | SQLite `generator_strategies` row (DB rendezvous, WAL) | stdout JSON parsing | Only IPC surface already in use across venvs |
| Stop during wait | Bounded `wait_for(to_thread(proc.wait), timeout)` poll loop on `self._stop_flag`, terminate grandchild | Fire-and-forget `proc.wait` | Stop latency bounded to one poll cycle |

## Data Flow

```
POST /api/generator/llm/runs (use_nautilus=true)
  → _get_nautilus_venv_python()  [HTTP 400 if missing, BEFORE save_llm_run]
  → save_llm_run + merge_run_config_json({designer, use_nautilus:true})
  → Popen(sys.executable -m backend.generator.worker)        [MAIN VENV child]
       worker._run: config_json.use_nautilus → engine.run_llm(use_nautilus=True)
         → StrategyIterator(use_nautilus=True).run()
            per iteration:
              PromptBuilder → provider.generate → parse → validate
              if use_nautilus: _eval_via_nautilus_subprocess(...)   ← NEW
                 ├ save_manual_run_config(micro_id, batch-of-1)
                 ├ Popen(NAUTILUS_VENV python -m ...nautilus_batch_worker micro_id)  [GRANDCHILD]
                 ├ wait_for(to_thread(proc.wait)) poll stop_flag
                 ├ read generator_strategies WHERE run_id=micro_id
                 └ delete_run(micro_id)
              else: asyncio.to_thread(_compute_heavy_sync)          [legacy, unchanged]
              _fitness_row_to_iteration_result → result.backtest_metrics/passed/filter_failures
              → last_result feeds NEXT iteration's prompt (unchanged)
```

## File Changes

| File | Action | Lines | Description |
|---|---|---|---|
| `backend/api/generator_routes.py` | Modify | ~10 | `LLMRunBody.use_nautilus: bool=False`; venv guard before `save_llm_run`; merge flag into config_json |
| `backend/generator/worker.py` | Modify | ~3 | Read `use_nautilus` from config_json; pass to `engine.run_llm` |
| `backend/generator/engine.py` | Modify | ~4 | `run_llm(..., use_nautilus=False)` → `StrategyIterator(use_nautilus=...)` |
| `backend/generator/llm_designer/iterator.py` | Modify | ~150 | `__init__` flag (+2); `_eval_via_nautilus_subprocess` (~95); `_fitness_row_to_iteration_result` (~30); branch wiring in `_run_iteration` (~25) |
| `backend_nautilus/generator/nautilus_batch_worker.py` | UNCHANGED | 0 | Reused as-is for batch of 1 |
| `tests/test_llm_nautilus_dispatch.py` | Create | ~50 | Flag threading, adapter unit, mocked subprocess + cache-miss |

**Total ≈ 217 lines** (within ~400 budget). **Cross-file coupling:** the flag threading spans 4 files (route→worker→engine→iterator); if any link is skipped the flag is silently dropped — implement together.

## Interfaces / Contracts

```python
# generator_routes.py
class LLMRunBody(BaseModel):
    run_config: LLMRunConfigBody = LLMRunConfigBody()
    designer: LLMDesignerConfigBody = LLMDesignerConfigBody()
    use_nautilus: bool = False          # NEW
# in start_llm_run, BEFORE save_llm_run:
if body.use_nautilus:
    _get_nautilus_venv_python()          # raises HTTP 400, no DB write, no Popen
# merge: merge_run_config_json(run_id, {"designer": designer_dict, "use_nautilus": body.use_nautilus})

# worker._run
use_nautilus = bool(config_payload.get("use_nautilus", False))
summary = await engine.run_llm(run_config, designer_config, storage, use_nautilus=use_nautilus)

# engine.run_llm(self, run_config, designer_config, storage, output_dir="results", use_nautilus: bool = False)
iterator = StrategyIterator(..., use_nautilus=use_nautilus)

# iterator
async def _eval_via_nautilus_subprocess(
    self, yaml_dict_local: dict, strategy_name: str, iteration: int, output_dir: str,
) -> tuple[dict, list, str | None, dict | None]:
    """Returns (metrics_placeholder, equity_curve, error, fitness_row).
    Micro-run lifecycle: create→spawn→wait→read→delete."""

def _fitness_row_to_iteration_result(
    self, row: dict,
) -> tuple[dict, SimpleNamespace]:
    """row(generator_strategies) → (summary_metrics_dict, fitness_shim).
    fitness_shim: .fitness_score, .passes_filters, .filter_failures.
    sortino_ratio→0.0; avg_trade=net_profit/total_trades; avg_duration_seconds=avg_duration_minutes*60."""
```

**Micro-run lifecycle (inside `_eval_via_nautilus_subprocess`):**
1. `micro_id = f"{self._run.run_id}__iter{iteration}"`.
2. `config_dict = {date_from, date_to, initial_capital, leverage, slippage_pct, fees_pct=self._run.taker_fee*100, generated_strategies:[{name, yaml}]}` — note `fees_pct` is PERCENT (worker reads `fees_pct`, not `taker_fee`).
3. `await self._storage.save_manual_run_config(micro_id, json, date_from, date_to, initial_capital, leverage, backtest_mode="precise")`.
4. Resolve `venv_python` from `backend.config.NAUTILUS_VENV_PATH`; `db_path = self._storage._db._path`.
5. `Popen([venv_python, "-m", "backend_nautilus.generator.nautilus_batch_worker", micro_id, "--db-path", db_path])`, fresh log `logs/nautilus_llm_{micro_id}.log`.
6. Bounded wait: `wait_for(to_thread(proc.wait), timeout=POLL)`; on TimeoutError check `self._stop_flag` → `proc.terminate()` + raise.
7. `ret != 0` → read `generator_runs.error_message` (NAUTILUS_CACHE_MISSING:…) → return as `error`; still delete micro-run.
8. `SELECT * FROM generator_strategies WHERE run_id=micro_id LIMIT 1` via `self._storage._db._conn`; extract `equity_curve_json`.
9. `await self._storage.delete_run(micro_id)`.

**Wiring in `_run_iteration`:** branch on `self._use_nautilus` — Nautilus path computes `yaml_content_dump` + calls the coroutine + adapter; legacy path keeps `_compute_heavy_sync`. Downstream `result.backtest_metrics = _summarize_metrics_for_feedback(metrics)`, `result.passed`, `result.filter_failures` unchanged (`_summarize` is idempotent over the adapter dict). `trades=[]` (LLM mode already `save_trades=False` — non-regression).

## Testing Strategy

| Layer | What | Approach |
|---|---|---|
| Unit | `_fitness_row_to_iteration_result` mapping incl. sortino→0.0, avg_trade, duration | Synthetic row dict |
| Unit | Flag threading route→config_json | Assert merged config_json carries `use_nautilus` |
| Integration | Micro-run create→spawn→read→delete; cache-miss → error propagated | Monkeypatch `subprocess.Popen` + seed/assert DB rows; assert micro-run row deleted |
| Integration | venv guard 400 before DB write | Unset NAUTILUS_VENV_PATH → HTTP 400, no run row |

## Migration / Rollout

No migration. Flag defaults `False` → legacy LLM path is the fallthrough. Rollback = revert the single PR. Ephemeral micro-run rows are always DELETEd. No new Nautilus code; subprocess boundary keeps `backend_nautilus` out of the FastAPI process.

## Fidelity / Determinism

Worker uses the sim-time `batch_evaluate_from_nautilus_cache` (`execution_mode="compat_fixed_slippage"`) — identical to Auto/Manual. No `time.monotonic()`/`datetime.now()` enters published values. SCREENING tag enforced by the unchanged worker; missing cache → hard `NAUTILUS_CACHE_MISSING` error, never silent legacy fallback.

## Open Questions

- None blocking. `fees_pct` percent-vs-fraction mapping (`taker_fee*100`) is the one easy-to-miss detail; verify against Auto path behavior during apply.
