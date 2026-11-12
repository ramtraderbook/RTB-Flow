# generator-audit-fixes

Fixes from the 2026-11-12 read-only audit of the strategy generator (AUTO / MANUAL / LLM / milestone, backend + frontend).
Hard constraint for every task: never edit the Cribado cache hash surface (see S9). A multi-day cache build is running from the `master` checkout; all work happens in this worktree, branch `feat/generator-screening-gates`.

## Specs

S1. Cribado screening must stop deciding pass/fail with strict financial thresholds. Owner's words: "si quito pnl y semejantes, todo loque abra auqnue sea una operacion va esta arpobado?" — the answer must be NO. Screening uses two eliminatory tiers (S2, S3); the strict user targets move to Replay (S5).

S2. Tier 1 — activity gate (eliminatory, Cribado). Every threshold is relative to the run window, never a fixed count. Owner's words: "creo que es mejor establecer porcentajes que solo color numeros fijos" and "que pasar si solo corro en 10 dias y no en 300 dias? no voy a tener ni de chiste 30 operaciones" and "valores que sirven de manera global general, para muchos casos, y no un defacult para detemiando periodo de tiempo". With `window_days` = inclusive calendar days in `[date_from, date_to]`:
  - minimum trades = `max(min_trades_floor, ceil(min_trades_per_day * window_days))`, defaults `min_trades_floor=5`, `min_trades_per_day=0.15`. Examples: 10 days -> 5; 30 days -> 5; 300 days -> 45.
  - maximum trades = `floor(max_trades_per_day * window_days)`, default `max_trades_per_day=30`. Examples: 10 days -> 300; 300 days -> 9000.
  - time coverage: split the window into `B = min(10, window_days)` equal-duration buckets; trades (by entry time) must fall in at least `ceil(min_active_bucket_pct * B)` distinct buckets, default `min_active_bucket_pct=0.30`. Examples: 10 or 300 days -> 3 of 10 buckets; 1 day -> 1 of 1. If entry times are not available to the evaluator, this sub-rule is skipped and reported as `coverage_unavailable` (never silently passed as satisfied, never fabricated).

S3. (rewritten after L6/L8: implemented in the evaluator but OFF by default and NOT wired; Cribado must not gate on financial fields.) Tier 2 — loose economic floor. Applied only when trades >= `economic_min_sample` (default 20); below that the floor is skipped and the result is flagged `low_sample`. Floor: profit factor >= `min_profit_factor_floor` (default 0.85) and max drawdown % <= `max_drawdown_pct_ceiling` (default 40.0). Win rate, payout, consecutive losses, average PnL and stagnation are NOT eliminatory in Cribado.

S4. A Cribado survivor is a screening **candidate**, never "approved". Stored outcome values consumed by the frontend and DB must stay backward compatible; add an explicit screening verdict (`candidate` / `rejected`) plus the failed tier, the rule, the observed value and the required value (e.g. tier `activity`, rule `min_trades`, observed 3, required 5, window_days 10), and the `low_sample` / `coverage_unavailable` flags. Cribado financial metrics stay visible as approximate diagnostics.

S5. (rewritten after L8: the operator's `min_trades` is non-financial and IS authoritative in Cribado — when > 0 it replaces the window-relative minimum, 0 means auto. The financial targets below move to Replay; that enforcement is task T7.) The user's strict financial fitness targets (PF, WR, DD, payout, ...) are not eliminatory in Cribado. They remain stored with the run, are reported against Cribado metrics as non-eliminatory diagnostics, and are the thresholds for the Replay Nautilus stage. If a fresh-validation stage already enforces thresholds (milestone flow), wire these targets to it; if no such enforcement point exists, do not invent one — report the gap.

S6. (already true, see L6: the worker zeroes `fitness_score`; nothing to do.) Results coming from Cribado must not be ordered by `fitness_score`. Order candidates first, then by non-financial screening evidence, reusing `backend/generator/screening_priority.py`.

S7. (deferred to T6, not done in T1.) LLM loop: an iteration rejected by S2/S3 after a valid backtest does not count toward the consecutive-failure stop (`max_failures`); parse, validation and backtest-error failures still count. The backend default for consecutive failures is aligned with the UI default (12). Patience, iteration limit, target and budget stops are unchanged.

S8. (rewritten after L8: existing contract `test_screening_feedback_excludes_financial_metrics` forbids financial metrics in screening feedback; only the gate reason is added.) The next LLM prompt receives the exact tier/rule that rejected the previous strategy, with observed and required values.

S9. (partially done in T1: the worker reads every gate parameter from `config_json.screening_gates`, and the operator's `min_trades` already flows from AUTO and LLM requests. Exposing the secondary parameters — `min_trades_floor`, `min_trades_per_day`, `max_trades_per_day`, `min_active_bucket_pct` — in the request models and the UI is moved to T3.) All tier parameters are configurable per run with the defaults above, through the generator request models — NOT through `BacktestConfig`. Forbidden to edit (cache `code_hash` surface): every file under `backend_nautilus/indicators/general/`, `backend_nautilus/indicators/orderflow/`, `backend_nautilus/indicators/technical/`; `backend_nautilus/backtest/{bar_snapshot_actor,engine_runner,actor_planner,cache_build_core,data_loader,config,cache}.py`; `backend_nautilus/registry/adapter.py`; `backend_nautilus/data/{catalog_helpers,klines,klines_1d,oi_lookup}.py`; `backend_nautilus/indicators/{base_accumulator_actor,errors}.py`.

S10. MANUAL mode keeps its current permissive behavior. AUTO and LLM share the new tiers.

S11. API returns `rejection_layer` and `rejection_details` per LLM iteration plus per-stage funnel counts; UI shows the funnel, the exact rejecting rule per row, a visible polling error/retry state, and stops calling legacy endpoints for milestone runs after reload.

S12. UI preflight before "Iniciar LLM": cache coverage for the selected dates (missing days listed), provider/key readiness, estimated cost; Dry Run wired or removed; `response_format` aligned with backend; model catalog and default refreshed.

S13. The LLM catalog/gate must not offer keys the cache cannot serve: `changepoint_*_1D`, ADR-0012 masked high-TF keys; warn/exclude `liq_*` and OI keys when the window lacks data; fix `docs/LLM_GENERATOR.md` (`layering_*`). Catalog/gate only, never actors.

S14. LLM panel next step: "validate with Replay Nautilus" and save actions per candidate, candidate detail (metrics, equity, exits, YAML), approximate-metrics label.

S15. Hardening: per-request budget cap; AUTO 422 names rejecting indicators; recovery of classic LLM runs stuck `in_progress`; shared start lock; CWD-independent cache path only if achievable outside S9 files; tests for LLM components; number-format helpers; accessible names.

## Tasks

- [x] T1 — S1, S2, S4, S5 (min_trades part), S8-S10 — window-relative activity gate wired into the shared Cribado worker (AUTO + LLM; MANUAL unchanged) — route: inline + independent verify (Risk item 3) — commits: 5d92abb (evaluator), 168014e (wiring), next commit (verify fix). Slice boundary: T1 closes this ~550-line slice; T2+ start a new one
- [ ] T2 — S11 — rejection reasons + funnel (API + UI) — commit:
- [ ] T3 — S12, S9 (request models + UI for the secondary gate parameters) — preflight and honest controls — commit:
- [ ] T4 — S13 — catalog without unservable keys — commit:
- [ ] T5 — S14 — LLM panel next step — commit:
- [ ] T6 — S15, S7 — hardening and polish — commit:
- [ ] T7 — S5 — apply the operator's financial targets (DD, PF, WR...) to the Replay Nautilus result before a milestone candidate is accepted (`backend/generator/milestone_coordinator.py`, VALIDATING receipt checks / `commit_validated_candidate`); UI must say where each filter applies — NOT approved yet — commit:

## Log

L1 (2026-11-12, original request, verbatim): "realiza auditoria interna a todo lo concerniente a la generacion automatica de estrategias, tanto backend y frontend.... debemos ver que estos modulos funcionen correctamente, generen estrategias y no me hagan perder e tiempo, tanto par manual, auto y con LLM o exite algun otro modo... los modos que mas voy a utilizar es el modulo de generacion con LLM. asique debe eser profesional, bonito, util, eficeinte, bien operativo, facil de util en el frontend, con los resultados necesarios para interpetarlos.... compara con otros repositorios github semejantes.... y te aviso que en otra sesion estot cachendo data, asi que nointerfieras..... cualquier cosa que te apruebe pues va en worktree/rama.... y me mencionas si alguna mejora o correcion de error invalida el cacheo (esto seria lo mas importante, para no perder el tiempo de cacheo)"

L2 (owner): "recuerda no corremper el programa ni desviarnos del objetivo principal,.... tampoco debemos modificar algo que invalide todos sus usos (por arreglar una cosa afectamos a mas cosas)"

L3 (owner, approval of T1 only): "Recomendación final: tres escalones... los valores default, analizalos bien... creo que es mejor establecer porcentajes que solo color numeros fijos.... o algo semejante... porque sinpones por ejemplo 30 operaciones?? que pasar si solo corro en 10 dias y no en 300 dias? no voy a tener ni de chiste 30 operaciones... es decir valores que sirven de manera global general, para muchos casos, y no un defacult para detemiando periodo de tiempo .... ten encuenta esto y pues te apruebo para que continues"

L4 (evidence): build `results/cache300_ckpt_2x150_4129023` launched from the master checkout at commit 4129023; `git diff 4129023 88ff832` over the S9 surface is empty. T2-T6 are NOT yet approved by the owner; only T1 is.

L5 (audit evidence for T1): `backend/generator/llm_designer/iterator.py` ~1770-1780 sets `result.passed = fitness_result.passes_filters` from Cribado fitness; `backend/generator/storage.py` ~2597 and ~2818 `ORDER BY fitness_score DESC`; UI default targets in `frontend/src/hooks/useGenerator.ts` ~122 (`min_pf 1.0, max_dd 25.0, min_trades 10, min_win_rate 40.0, ...`); backend default `max_consecutive_failures: int = 5` in `backend/api/generator_routes.py` ~380; AUTO/LLM share `backend_nautilus/generator/nautilus_batch_worker.py` ~604-665 (`FitnessEvaluator`).

L6 (2026-11-12, correction of L5 — audit premise was wrong): `backend_nautilus/generator/nautilus_batch_worker.py:220-239` `_apply_screening_authority` already overrides the fitness verdict for every Cribado result: `passes_filters = evidence["eligible"]`, `fitness_score = 0.0`. `eligible` (`backend/generator/screening_priority.py:55-62`) = semantic_valid AND indicators_supported AND result_class == "SCREENING" AND eval_clean AND coverage_ppm > 0 AND entry_signal_count > 0. So today Cribado does NOT filter or rank by PnL/WR; a strategy with a single entry signal already passes, and the LLM loop counts it toward `target_passed` (`iterator.py:1103`, `:1775`). Introduced by commit f112373 (P0-5 screening-bounded milestone), whose stated principle is "rank eligible evidence without reading any financial field". Consequence: S2 (activity tier) tightens the current behavior and is consistent with that principle; S3 (economic floor) would re-introduce a Cribado financial gate that f112373 removed on purpose — needs a fresh owner decision before wiring. T1 is paused after slice 1.

L7 (evidence): slice 1 = pure evaluator `backend/generator/screening_gates.py` + `tests/test_screening_gates.py` (14 passed), not wired; production behavior unchanged. Fixed inline: +inf profit factor (no losing trades) must not be rejected, NaN must.

L8 (2026-11-12, owner delegates the decision, verbatim): "si tu decide lo mejor, lo que que vaya con el objetivo del programa y sea lo que los demas proyectos repositorios lo hacen..... receurda que desde la web frontend lanzo el generador asi que ahi debe quedar todo claro.... ahi manualmente  yo seleccionaba los trades (ejemplo) o el drawdown... me gustaba asi como esta.... porque por ejemplo buscaba estrartegia con mas de 10 operaciones y menos de 15%DDmax... algo logico cierto!!!!??"
Decision taken: (a) non-financial filters gate Cribado — window-relative activity gate, with the operator's `min_trades` authoritative when > 0; (b) financial filters (DD, PF, WR...) must not gate Cribado (existing contract `backend/tests/generator/test_p0_5_screening.py::test_financial_fields_cannot_change_shortlist_membership_or_order`) and belong on the Replay result — new task T7; (c) economic floor stays off and unwired.

L9 (evidence, T1 wiring): `python -m pytest tests/test_screening_activity_gate_wiring.py tests/test_screening_gates.py backend/tests/generator/test_p0_5_screening.py backend/tests/generator/test_p0_5_coordinator.py backend/tests/generator/test_p0_5_api.py tests/test_nautilus_dispatch.py tests/test_llm_nautilus_dispatch.py tests/test_fitness_result_class.py tests/test_error_feedback_loop.py -q -p no:cacheprovider` -> 87 passed, 1 failed (`test_use_nautilus_true_spawns_worker_per_iteration`, pre-existing: `Settings` needs Binance env values absent in this worktree; `backend/tests/generator/test_registry_bootstrap_characterization.py` fails collection for the same reason). RED observed first as ImportError on `_build_activity_gate`. Not run: full `tests/` + `backend/tests/generator` (timed out at 30 s on a machine loaded by the cache build), Nautilus suite, frontend tests, any real Cribado run. No S9 file touched.

L10 (2026-11-12, independent verify of T1, gentle-ai-verify): S1/S2/S5/S8/S10 PASS (62 independent boundary assertions; `timestamp_ms` confirmed milliseconds end to end; no-gates runs byte-identical to base; no consumer or hash broken by the `activity_gate` key; no S9 cache file in the diff). Two defects reported: (1) secondary gate parameters not exposed in request models (AUTO silently drops `screening_gates`, LLM rejects it as extra) -> scope decision, moved to T3; (2) `min_trades_floor=5.9` was truncated to 5 -> fixed: non-integral values now fail closed (`gate_unavailable`), with RED/GREEN test. S4 persistence was verified by reading and by existing consumer tests, not by an end-to-end SQLite run (verifier probe could not be admitted): remains unproven end to end until a real Cribado run after the cache build.
