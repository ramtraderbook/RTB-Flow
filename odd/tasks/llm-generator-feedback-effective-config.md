# LLM Generator — evidence-honest feedback and effective fitness config

Phase 1 of the external Generator audit (2026-11-19), owner-selected scope "Fase 1: H1 + H3".
Branch `fix/llm-generator-feedback-effective-config`. Outside the Cribado `code_hash` surface (backend/generator, backend/api, frontend only).

## Specs

- S1 (H1, audit quote): "El LLM todavía puede recibir mensajes de «estrategia aprobada» basados en Cribado" — "Haría que el modelo reciba mensajes diferentes según el origen y la calidad de la evidencia". The iteration feedback for a candidate that passed the filters on Cribado metrics must not say "APROBADA" nor present the fitness score as an approval; it must say it is eligible on the approximate Cribado prefilter and that only a fresh Replay Nautilus confirms PnL.
- S2 (H1): The FAIL_FITNESS feedback must say the candidate was discarded by the approximate Cribado financial prefilter, and the metrics block shown to the LLM must be labeled as approximate Cribado metrics (exits at 5m bar close), not demonstrated profitability. Activity, coverage and validation feedback stay unchanged.
- S3 (H3, audit quote): "Recomendaría que cada nuevo run LLM almacene y presente su configuración económica efectiva completa antes de comenzar. Así evitamos cambiar silenciosamente los defaults compartidos con AUTO." One function resolves the effective LLM fitness thresholds (submitted `fitness_targets` merged over the iterator defaults); `_make_fitness_filters` uses it with identical behavior; defaults are NOT changed.
- S4 (H3): The prompt's fitness-target block renders the effective thresholds (including defaults applied when a key is omitted and the consecutive-loss key `max_consec_loss` the run actually uses), labeled as the approximate Cribado prefilter.
- S5 (H3): `POST /api/generator/llm/preflight` returns `effective_fitness_targets`; a newly created LLM run persists `effective_fitness_targets` in its `config_json`.
- S6 (H3): The frontend launch-readiness panel shows the effective fitness thresholds from the preflight report before start.

## Tasks

- T1 — S1, S2 — worker — prompt_builder feedback copy + tests — commit: c6dbd891 ✅
- T2 — S3, S4, S5 — worker — effective targets helper, prompt rendering, preflight + persistence — commit: c6dbd891 ✅
- T3 — S6 — inline — LLMLaunchPreflight renders effective thresholds + Vitest — commit: fd200ca9 ✅
- T4 — docs/LLM_GENERATOR.md — inline — commit: c6dbd891 ✅
- T5 — judgment day over c6cc76de..fd200ca9 — JUDGMENT: APPROVED ✅
- T6 — real checks — preflight live ✅, Playwright ✅, real prompt render ✅; real 2-iteration LLM run PENDING (owner-run: needs the LLM key from .env, blocked for the agent by the secrets guard)

## Log

- L1 (user, verbatim excerpt): "analiza e interpeta este analisis sobre el modulo generator LLM que hice con otro agente externo, verifica que nos conviene aplicar/implementar/mejorar, constata vs nuestro codigo: [...] todo cambio que hagamos debe venir con dia del juicio, pruebas reales, pruebas del frontend con playwright (lo que convenga segun el caso)"
- L2 (user decision): "Fase 1: H1 + H3" — "Feedback según origen de evidencia + config efectiva visible y persistida."
- L3 (evidence): iterator.py:2180-2181 copies passed/fitness from Cribado fitness (not forced 0.0 as the audit said); prompt_builder.py:1043 says "APROBADA". iterator.py:132-146 applies WR 40 / stagnation 30 when keys are omitted while `_format_fitness_targets` prints only submitted keys ("Sin objetivos específicos" for `{}`), and maps `max_consec_losses` while the run key is `max_consec_loss`.
- L4 (evidence, T5): two blind judges, one shared WARNING (JD-A-001 = JD-B-001): a JSON `null` numeric target raises TypeError in `effective_llm_fitness_targets`, now visible at preflight; previously the same `float(None)` failed later inside the iterator. Informational, no fix round. Final verification: backend/tests/generator 1080 passed; tests/ 1078 passed, 1 skipped; Vitest src/components/generator 174/174.
- L6 (evidence, independent verify, Risk item 3): gentle-ai-verify found two regressions in 2f1b6e41: (S5) `effective_fitness_targets` entered the request-aware admission hash, so retries of pre-change requests got 409; (S2) every FAIL_FITNESS got the financial header. Fixed in 48963b6b, 1c1fc5af and the follow-up commit: the key is merged after admission (`created` only, non-fatal like the designer merge; execution re-derives thresholds from `fitness_targets`), and the financial header requires the worker's `screening_financial_prefilter` marker or untagged legacy fitness strings (activity, eligibility, integrity, INVALID_CONFIG and NAUTILUS_UNSUPPORTED are non-financial). The LLM micro-run always forces `financial_prefilter: True` (iterator.py:1127-1132). S3 differential check vs c6cc76de: 9 cases, 0 diffs; null fails identically. backend/tests/generator 1086 passed. Pre-existing advisory left out of scope: trade-frequency guidance can say "0 trades" when screening rows drop `total_trades` (iterator.py:255-264). Slice boundary: about 400 authored lines reached with these commits; the branch closes here.
- L5 (evidence, T6): isolated Lab from this branch on 127.0.0.1:8011 (fresh temp DB, placeholder Binance env vars, no .env). Live `POST /api/generator/llm/preflight` window 2026-07-25..2026-08-05: cache ready (content check); `fitness_targets {}` -> effective min_win_rate 40.0, max_stagnation 30.0, min_avg_pnl_enabled true; frontend defaults -> min_win_rate 0.0, max_stagnation 100.0, max_dd 25.0, min_avg_pnl_enabled false. Playwright on Lab UI 5183 /generator, "Comprobar requisitos": group "Prefiltro financiero efectivo" shows Win Rate mínimo % 0, Estancamiento máximo % 100, PnL promedio desactivado, caption "métricas aproximadas de Cribado, no aprueba". Real templates rendered through `PromptBuilder.build_request`: first prompt lists the effective defaults under "Prefiltro financiero del operador"; the iteration-2 prompt for a passed result has no "APROBADA" and carries the Cribado-approximate labels. Real LLM run not executed (provider key unavailable to the agent).
