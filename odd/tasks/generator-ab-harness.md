# LLM Generator — A/B harness: prompt v1 vs v2, and milestone vs classic+V3

Owner approved "Experimentos 1 y 2". Branch `feat/generator-ab-harness` from origin/master 64882275.
Generator-only: never edit `backend_nautilus/**`, the cache/code_hash surface, Campaigns. Runs launch only when the Desktop checkout is free (another session's backtest benchmark is running there). Do not interfere with other sessions.

## Specs

- S1 (prompt traceability; plan quote): "Guardar con cada run la versión del prompt (v1/v2 y su hash) — hoy el reporte de comparación la marca `unknown`; sin esto el A/B no es trazable." Each new LLM run persists `system_prompt_version` ("v1" | "v2") and `system_prompt_sha256` (sha256 of the run's rendered base strategy system prompt, `_build_system_prompt()`; planner and structured-draft additions are identified by the run's persisted generator_features, see L4) in its `config_json`; `quality_report` generation metadata and `compare_quality_runs` read it instead of `unknown`.
- S2 (frozen corpus; plan quote): "12 briefs versionados, 6 LONG y 6 SHORT, que cubren los 4 arquetipos, mezclan timeframes, incluyen uno contradictorio y uno con rangos de salida ajustados, y solo usan indicadores soportados por Cribado. Misma ventana para todos: 2026-07-25 → 2026-08-05." Stored as a versioned JSON file with a manifest sha256.
- S3 (equal conditions; plan quote): "mismo modelo (DeepSeek Flash), temperatura fija 0.7, 8 iteraciones por run, mismo presupuesto tope, memoria apagada, misma economía y mismos rangos de salida."
- S4 (experiments; plan quote): "Experimento 1 — prompt v1 vs v2 — solo carril classic (milestone no admite v2): 12 briefs × 2 brazos × 2 repeticiones = 48 runs." "Experimento 2 — milestone vs classic+V3 — con prompt v1 en ambos para aislar el carril: 12 briefs × 2 brazos = 24 runs."
- S5 (harness): a script launches the runs one at a time through the Lab API (classic `POST /api/generator/llm/runs`, milestone `POST /api/generator/llm/milestones`), waits for each to finish, never runs two at once, respects a total USD cap, is resumable (skips runs already recorded in its results file), and writes one results file plus a summary. It never edits data/cache and never runs Replay itself (milestone's own bounded Replay is part of that lane). Order is interleaved per brief and the arm that goes first alternates by brief and repetition, so cross-run dedup and shared-DB history bias both arms symmetrically; duplicates are reported per arm.
- S6 (metrics; plan quote): "YAML válidos al primer intento; % de iteraciones que llegan al Cribado y candidatas que pasan el gate de actividad; rechazos por capa (formato, semántica, rangos de salida, duplicados); diversidad de hipótesis (cuántas tesis distintas por run); costo en USD y tokens por YAML válido y por candidata." Never Cribado PnL/WR as a criterion.
- S7 (decision rule, fixed before results; plan quote): "v2 pasa a default en classic si, en la comparación brief por brief de los 12: no pierde más de 10 % de candidatas del Cribado, no pierde diversidad y baja los rechazos por rangos de salida y exits copiados. Una función V3 pasa a milestone solo si mejora candidatas y diversidad sin costar más de 1,5 veces." The summary computes these per-brief paired comparisons and prints the verdict, but changes no default.

## Tasks

- T1 — S1 — prompt version + sha persisted, quality report/compare read it — commits d6d1f46d, 6421e701 ✅
- T2 — S2, S3, S4, S5, S6, S7 — corpus JSON + harness script + summary — commits d5f06a0b, 6421e701, 399a49e7, c8b0dea9, 923c760b, 52509eb6 ✅
- T3 — docs (docs/generator_evals/AB_PLAN.md, docs/LLM_GENERATOR.md) ✅
- T4 — judgment day APPROVED (judge B 0 rows; judge A 6 WARNING) + 5 independent verify rounds ✅ (residual risks documented)
- T5 — (after Desktop free) real v2 smoke run, then Experiment 1, then Experiment 2 — pending

## Log

- L1 (user, verbatim): "si tienes que reiniciar pues reinicar y luego:Siguiente paso recomendado: cuando el Desktop esté libre, hacer el run real con v2. Después armar el plan del A/B, que compara el prompt actual contra el v2 y classic contra milestone sobre un corpus fijo de briefs. Te lo presento antes de gastar tokens."
- L2 (user decision): "Experimentos 1 y 2" (~US$ 3–5 in tokens, many hours for milestone's Replays).
- L6 (evidence): Judgment Day on 64882275..d6d1f46d: judge B 0 rows; judge A 6 WARNING (launch error/timeout/reconciliation/milestone/trailing/verdict). No severe rows, so APPROVED. Independent verify (Risk items 3/6), 5 rounds, findings fixed with RED observed on each:
  - round 1: non-hard cap, empty rows as $0, non-unique labels, 30-run lookup, HTTP 500 after commit, pre-Cribado rows counted as reached, mixed diversity definitions, the >=10-brief rule, the compare field type change;
  - round 2: limit 200 > route max 100, 404 lost runs retried, multi-document YAML;
  - round 3: retry without re-reconciliation, legacy records, cross-experiment overlap;
  - round 4: not_created re-POST, timestamp-less 4xx, no fsync.
  Policy now: only definitive 4xx with a launching_at are retryable; any unresolved key blocks; exclusive .lock; fsync. Round 5 confirmed all three closed and listed four residual paths outside the harness's control (proxy 4xx, directory durability, manually removed live lock, a Lab Replay watcher failure); the parent accepted and documented them in AB_PLAN.md. A racing edit+commit emptied AB_PLAN.md in 52509eb6; restored in the next commit. Suites: tests + backend/tests/generator 2265 passed, 1 skipped; tests/test_generator_ab.py 38 passed; Vitest generator 176 passed.
- L5 (decision): the harness writer found that the quality endpoint 404s without quality_dashboard_v1, that first-attempt validity is not exposed (the audit field is stripped and semantic retries exist), that no copied-exit metric exists, and that Exp2 bundles seven V3 features. Parent decision:
  - Compute metrics client-side from the run/iterations endpoints.
  - Report `valid_final` (valid after retries) always; report `first_pass_valid` when derivable, else `unknown`.
  - Copied-exit proxy = share of evaluated YAMLs whose effective exit_config equals the v1 canonical example (stop pct_from_entry 0.4, tp1_rr 2.5, tp1_close_pct 100, max_hold_seconds 14400, trailing disabled).
  - Any verdict whose required evidence is `unknown` is `inconclusive`.
  - Exp2 is a bundle comparison: S7's "una función V3" is evaluated for the bundle, and individual attribution needs later ablations (reported as such).
- L4 (decision): the writer found that the planner sends its own system prompt and that structured drafts amend the strategy prompt, so "exact first request" is ambiguous. The parent narrowed S1 to the base strategy system prompt; mode-specific additions are covered by the persisted features. Documentation goes in T3.
- L3 (evidence): backend/generator/evals runner is scripted/offline (13 cases), not an A/B harness; quality_report.py:218-302 compare_quality_runs marks prompt version `unknown` (:302); classic API /llm/runs, milestone /llm/milestones (generator_routes.py:3060-3066); temperature override opt-in (llm_designer/models.py:67-76); cross-run dedup via storage (storage.py:1725-1754), so memory must be off and duplicates interpreted per arm.
