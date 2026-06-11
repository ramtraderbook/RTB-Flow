# Tasks: Nautilus Generator LLM Dispatch

> Change: nautilus-generator-llm-dispatch · Project: rtb-flow-v1.0 · Store: hybrid

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~217 |
| 400-line budget risk | Low |
| Chained PRs recommended | No |
| Suggested split | Single PR |
| Delivery strategy | ask-on-risk |
| Chain strategy | stacked-to-main |

Decision needed before apply: No
Chained PRs recommended: No
Chain strategy: stacked-to-main
400-line budget risk: Low

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | Full LLM dispatch + tests | PR 1 (single) | All 5 modified files + new test file land together; ~217 lines within budget |

---

## Phase 1: Flag Threading (route → worker → engine → iterator)

> **CROSS-FILE COUPLING**: tasks 1.1–1.5 span 4 files and MUST land in the same commit. Dropping any link causes the flag to be silently ignored downstream.

- [x] 1.1 `backend/api/generator_routes.py` — Add `use_nautilus: bool = False` to `LLMRunBody` (top-level sibling of `run_config`/`designer`). Satisfies: S2, S8, S9, S10.
- [x] 1.2 `backend/api/generator_routes.py` — In `start_llm_run`, call `_get_nautilus_venv_python()` **before** `save_llm_run` when `body.use_nautilus is True`; raise HTTP 400 if venv absent (no DB write). Then pass `{"designer": designer_dict, "use_nautilus": body.use_nautilus}` to `merge_run_config_json`. Satisfies: S2, S10.
- [x] 1.3 `backend/generator/worker.py` — In `_run`, read `use_nautilus = bool(config_payload.get("use_nautilus", False))`; forward as `engine.run_llm(..., use_nautilus=use_nautilus)`. Satisfies: S11.
- [x] 1.4 `backend/generator/engine.py` — Add `use_nautilus: bool = False` keyword to `run_llm` signature; pass through to `StrategyIterator(..., use_nautilus=use_nautilus)`. Satisfies: S11.
- [x] 1.5 `backend/generator/llm_designer/iterator.py` — Add `use_nautilus: bool = False` to `__init__` signature; assign `self._use_nautilus = use_nautilus`. Flag threading complete. Satisfies: S10, S11.

---

## Phase 2: Core Implementation

- [x] 2.1 `backend/generator/llm_designer/iterator.py` — Implement `async _eval_via_nautilus_subprocess(self, yaml_dict_local, strategy_name, iteration, output_dir) -> tuple`. Micro-run lifecycle:
  1. Build `micro_id = f"{self._run_id}__iter{iteration}"`.
  2. Stage `config_dict` with `fees_pct = self._run.taker_fee * 100` (**GOTCHA**: `nautilus_batch_worker` reads `fees_pct` as a percent value, e.g. `0.055` for 0.00055 fraction — pass `taker_fee * 100`, not `taker_fee`).
  3. Call `save_manual_run_config(micro_id, config_json, date_from, date_to, initial_capital, leverage, backtest_mode="precise")`.
  4. Resolve `venv_python` from `backend.config.NAUTILUS_VENV_PATH`; build `db_path = self._storage._db._path`.
  5. `Popen([venv_python, "-m", "backend_nautilus.generator.nautilus_batch_worker", micro_id, "--db-path", db_path])`; open `logs/nautilus_llm_{micro_id}.log`, close after `Popen` (no handle leak).
  6. Bounded wait: `wait_for(to_thread(proc.wait), timeout=POLL)` polling `self._stop_flag`; on stop detected → `proc.terminate()` → raise.
  7. On non-zero exit: read `generator_runs.error_message` (propagates `NAUTILUS_CACHE_MISSING:…`); still delete micro-run row in step 9.
  8. `SELECT * FROM generator_strategies WHERE run_id=micro_id LIMIT 1` via `self._storage._db`; extract `equity_curve_json`.
  9. `await self._storage.delete_run(micro_id)` (cascades strategies row).
  
  Returns `(metrics_dict, equity_curve, error_str_or_None, fitness_row_or_None)`. Satisfies: S1, S3, S5, S6.

- [x] 2.2 `backend/generator/llm_designer/iterator.py` — Implement `_fitness_row_to_iteration_result(self, row) -> tuple`. Adapter mapping to `_summarize_metrics_for_feedback` shape: `total_pnl ← net_profit`; `avg_trade ← net_profit / total_trades` (0.0 if `total_trades == 0`); `sharpe_ratio ← sharpe`; `sortino_ratio ← 0.0` (field absent from worker output — PromptBuilder MUST use `.get()` to avoid `KeyError`); `avg_duration_seconds ← avg_duration_minutes * 60`; `passed ← bool(passes_filters)`; `filter_failures ← json.loads(row["filter_failures"] or "[]")`; `fitness_score ← fitness_score`. Satisfies: S4, S7.

- [x] 2.3 `backend/generator/llm_designer/iterator.py` — In `_run_iteration`, add dispatch branch:
  ```
  if self._use_nautilus:
      metrics, equity_curve, error, fitness_row = await self._eval_via_nautilus_subprocess(...)
      result = self._fitness_row_to_iteration_result(fitness_row)
  else:
      # existing to_thread(_compute_heavy_sync) path — byte-identical, untouched
  ```
  PromptBuilder / provider / parse / validate / persist blocks remain identical in both branches. Satisfies: S1, S11, S12.

---

## Phase 3: Testing & Verification

- [x] 3.1 Create `tests/test_llm_nautilus_dispatch.py` (~50 lines). Six test functions, each mapping to spec scenarios:

  | Test | Covers |
  |------|--------|
  | `test_use_nautilus_true_spawns_worker_per_iteration` — mock `Popen`; assert called once per iteration | S1 |
  | `test_missing_venv_returns_400_before_db_write` — mock `_get_nautilus_venv_python` to raise; assert HTTP 400 and `save_llm_run` NOT called | S2 |
  | `test_legacy_path_unchanged_when_use_nautilus_false` — assert `_eval_via_nautilus_subprocess` never called with `use_nautilus=False` | S11, S12 |
  | `test_adapter_maps_fields_including_sortino_zero` — feed `FitnessResult` row without `sortino_ratio` key; assert output `sortino_ratio == 0.0` and all other required fields present | S7, S4 |
  | `test_feedback_loop_metrics_in_next_iteration` — seed iteration N result; assert `PromptBuilder` receives adapted metrics in iteration N+1 call | S4 |
  | `test_no_backend_nautilus_import_in_main_process` — import `backend.generator.llm_designer.iterator`; assert `"backend_nautilus"` not in `sys.modules` | Import isolation hard constraint |

- [x] 3.2 Verification: run `python -m pytest tests/test_llm_nautilus_dispatch.py -v` (all 6 must pass). Then run `python -m pytest tests/ -q` full regression; expect the same 11 pre-existing failures, **0 new failures**.

---

## Scenario Coverage Matrix

| Scenario | Satisfied by |
|----------|-------------|
| S1 — LLM iteration dispatches Nautilus worker | 2.1, 2.3, 3.1 |
| S2 — venv missing → HTTP 400 before DB write | 1.1, 1.2, 3.1 |
| S3 — cache missing → hard error, no legacy fallback | 2.1 |
| S4 — iteration N metrics in iteration N+1 prompt | 2.2, 2.3, 3.1 |
| S5 — micro-run row deleted after FitnessResult read | 2.1 |
| S6 — stop during subprocess wait exits cleanly | 2.1 |
| S7 — sortino_ratio absent → 0.0 | 2.2, 3.1 |
| S8 — use_nautilus=true routes Manual to Nautilus worker | 1.1, 1.2 |
| S9 — use_nautilus=true routes Auto to Nautilus worker | 1.1, 1.3 |
| S10 — LLM route threads flag to iterator | 1.2, 1.5 |
| S11 — legacy path unchanged when use_nautilus=false | 1.3, 2.3, 3.1 |
| S12 — legacy behavior byte-for-byte identical | 2.3, 3.1 |
