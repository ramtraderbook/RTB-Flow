# generator-audit-fixes

Fixes from the 2026-11-12 read-only audit of the strategy generator (AUTO / MANUAL / LLM / milestone, backend + frontend).
Hard constraint for every task: never edit the Cribado cache hash surface (see S9). A multi-day cache build is running from the `master` checkout; all work happens in this worktree, branch `feat/generator-screening-gates`.

## Specs

S1. Cribado screening must stop deciding pass/fail with strict financial thresholds. Owner's words: "si quito pnl y semejantes, todo loque abra auqnue sea una operacion va esta arpobado?" — the answer must be NO. Screening uses two eliminatory tiers (S2, S3); the strict user targets move to Replay (S5).

S2. Tier 1 — activity gate (eliminatory, Cribado). Every threshold is relative to the run window, never a fixed count. Owner's words: "creo que es mejor establecer porcentajes que solo color numeros fijos" and "que pasar si solo corro en 10 dias y no en 300 dias? no voy a tener ni de chiste 30 operaciones" and "valores que sirven de manera global general, para muchos casos, y no un defacult para detemiando periodo de tiempo". With `window_days` = inclusive calendar days in `[date_from, date_to]`:
  - minimum trades = `max(min_trades_floor, ceil(min_trades_per_day * window_days))`, defaults `min_trades_floor=5`, `min_trades_per_day=0.15`. Examples: 10 days -> 5; 30 days -> 5; 300 days -> 45.
  - maximum trades = `floor(max_trades_per_day * window_days)`, default `max_trades_per_day=30`. Examples: 10 days -> 300; 300 days -> 9000.
  - time coverage: split the window into `B = min(10, window_days)` equal-duration buckets; trades (by entry time) must fall in at least `ceil(min_active_bucket_pct * B)` distinct buckets, default `min_active_bucket_pct=0.30`. Examples: 10 or 300 days -> 3 of 10 buckets; 1 day -> 1 of 1. If entry times are not available to the evaluator, this sub-rule is skipped and reported as `coverage_unavailable` (never silently passed as satisfied, never fabricated).

S3. Tier 2 — loose economic floor (eliminatory, Cribado). Applied only when trades >= `economic_min_sample` (default 20); below that the floor is skipped and the result is flagged `low_sample`. Floor: profit factor >= `min_profit_factor_floor` (default 0.85) and max drawdown % <= `max_drawdown_pct_ceiling` (default 40.0). Win rate, payout, consecutive losses, average PnL and stagnation are NOT eliminatory in Cribado.

S4. A Cribado survivor is a screening **candidate**, never "approved". Stored outcome values consumed by the frontend and DB must stay backward compatible; add an explicit screening verdict (`candidate` / `rejected`) plus the failed tier, the rule, the observed value and the required value (e.g. tier `activity`, rule `min_trades`, observed 3, required 5, window_days 10), and the `low_sample` / `coverage_unavailable` flags. Cribado financial metrics stay visible as approximate diagnostics.

S5. The user's strict fitness targets (PF, WR, DD, trades, payout, ...) are not eliminatory in Cribado. They remain stored with the run, are reported against Cribado metrics as non-eliminatory diagnostics, and are the thresholds for the Replay Nautilus stage. If a fresh-validation stage already enforces thresholds (milestone flow), wire these targets to it; if no such enforcement point exists, do not invent one — report the gap.

S6. Results coming from Cribado must not be ordered by `fitness_score`. Order candidates first, then by non-financial screening evidence, reusing `backend/generator/screening_priority.py`.

S7. LLM loop: an iteration rejected by S2/S3 after a valid backtest does not count toward the consecutive-failure stop (`max_failures`); parse, validation and backtest-error failures still count. The backend default for consecutive failures is aligned with the UI default (12). Patience, iteration limit, target and budget stops are unchanged.

S8. The next LLM prompt still receives the Cribado metrics and the exact tier/rule that rejected the previous strategy, with observed and required values.

S9. All tier parameters are configurable per run with the defaults above, through the generator request models — NOT through `BacktestConfig`. Forbidden to edit (cache `code_hash` surface): every file under `backend_nautilus/indicators/general/`, `backend_nautilus/indicators/orderflow/`, `backend_nautilus/indicators/technical/`; `backend_nautilus/backtest/{bar_snapshot_actor,engine_runner,actor_planner,cache_build_core,data_loader,config,cache}.py`; `backend_nautilus/registry/adapter.py`; `backend_nautilus/data/{catalog_helpers,klines,klines_1d,oi_lookup}.py`; `backend_nautilus/indicators/{base_accumulator_actor,errors}.py`.

S10. MANUAL mode keeps its current permissive behavior. AUTO and LLM share the new tiers.

S11. API returns `rejection_layer` and `rejection_details` per LLM iteration plus per-stage funnel counts; UI shows the funnel, the exact rejecting rule per row, a visible polling error/retry state, and stops calling legacy endpoints for milestone runs after reload.

S12. UI preflight before "Iniciar LLM": cache coverage for the selected dates (missing days listed), provider/key readiness, estimated cost; Dry Run wired or removed; `response_format` aligned with backend; model catalog and default refreshed.

S13. The LLM catalog/gate must not offer keys the cache cannot serve: `changepoint_*_1D`, ADR-0012 masked high-TF keys; warn/exclude `liq_*` and OI keys when the window lacks data; fix `docs/LLM_GENERATOR.md` (`layering_*`). Catalog/gate only, never actors.

S14. LLM panel next step: "validate with Replay Nautilus" and save actions per candidate, candidate detail (metrics, equity, exits, YAML), approximate-metrics label.

S15. Hardening: per-request budget cap; AUTO 422 names rejecting indicators; recovery of classic LLM runs stuck `in_progress`; shared start lock; CWD-independent cache path only if achievable outside S9 files; tests for LLM components; number-format helpers; accessible names.

## Tasks

- [ ] T1 — S1-S10 — Cribado screening tiers (window-relative) + candidate verdict + ordering + max_failures — route: worker + independent verify (Risk item 3) — commit:
- [ ] T2 — S11 — rejection reasons + funnel (API + UI) — commit:
- [ ] T3 — S12 — preflight and honest controls — commit:
- [ ] T4 — S13 — catalog without unservable keys — commit:
- [ ] T5 — S14 — LLM panel next step — commit:
- [ ] T6 — S15 — hardening and polish — commit:

## Log

L1 (2026-11-12, original request, verbatim): "realiza auditoria interna a todo lo concerniente a la generacion automatica de estrategias, tanto backend y frontend.... debemos ver que estos modulos funcionen correctamente, generen estrategias y no me hagan perder e tiempo, tanto par manual, auto y con LLM o exite algun otro modo... los modos que mas voy a utilizar es el modulo de generacion con LLM. asique debe eser profesional, bonito, util, eficeinte, bien operativo, facil de util en el frontend, con los resultados necesarios para interpetarlos.... compara con otros repositorios github semejantes.... y te aviso que en otra sesion estot cachendo data, asi que nointerfieras..... cualquier cosa que te apruebe pues va en worktree/rama.... y me mencionas si alguna mejora o correcion de error invalida el cacheo (esto seria lo mas importante, para no perder el tiempo de cacheo)"

L2 (owner): "recuerda no corremper el programa ni desviarnos del objetivo principal,.... tampoco debemos modificar algo que invalide todos sus usos (por arreglar una cosa afectamos a mas cosas)"

L3 (owner, approval of T1 only): "Recomendación final: tres escalones... los valores default, analizalos bien... creo que es mejor establecer porcentajes que solo color numeros fijos.... o algo semejante... porque sinpones por ejemplo 30 operaciones?? que pasar si solo corro en 10 dias y no en 300 dias? no voy a tener ni de chiste 30 operaciones... es decir valores que sirven de manera global general, para muchos casos, y no un defacult para detemiando periodo de tiempo .... ten encuenta esto y pues te apruebo para que continues"

L4 (evidence): build `results/cache300_ckpt_2x150_4129023` launched from the master checkout at commit 4129023; `git diff 4129023 88ff832` over the S9 surface is empty. T2-T6 are NOT yet approved by the owner; only T1 is.

L5 (audit evidence for T1): `backend/generator/llm_designer/iterator.py` ~1770-1780 sets `result.passed = fitness_result.passes_filters` from Cribado fitness; `backend/generator/storage.py` ~2597 and ~2818 `ORDER BY fitness_score DESC`; UI default targets in `frontend/src/hooks/useGenerator.ts` ~122 (`min_pf 1.0, max_dd 25.0, min_trades 10, min_win_rate 40.0, ...`); backend default `max_consecutive_failures: int = 5` in `backend/api/generator_routes.py` ~380; AUTO/LLM share `backend_nautilus/generator/nautilus_batch_worker.py` ~604-665 (`FitnessEvaluator`).

L6 (2026-11-12, correction of L5 — audit premise was wrong): `backend_nautilus/generator/nautilus_batch_worker.py:220-239` `_apply_screening_authority` already overrides the fitness verdict for every Cribado result: `passes_filters = evidence["eligible"]`, `fitness_score = 0.0`. `eligible` (`backend/generator/screening_priority.py:55-62`) = semantic_valid AND indicators_supported AND result_class == "SCREENING" AND eval_clean AND coverage_ppm > 0 AND entry_signal_count > 0. So today Cribado does NOT filter or rank by PnL/WR; a strategy with a single entry signal already passes, and the LLM loop counts it toward `target_passed` (`iterator.py:1103`, `:1775`). Introduced by commit f112373 (P0-5 screening-bounded milestone), whose stated principle is "rank eligible evidence without reading any financial field". Consequence: S2 (activity tier) tightens the current behavior and is consistent with that principle; S3 (economic floor) would re-introduce a Cribado financial gate that f112373 removed on purpose — needs a fresh owner decision before wiring. T1 is paused after slice 1.

L7 (evidence): slice 1 = pure evaluator `backend/generator/screening_gates.py` + `tests/test_screening_gates.py` (14 passed), not wired; production behavior unchanged. Fixed inline: +inf profit factor (no losing trades) must not be rejected, NaN must.
