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

- T1 — S1, S2 — inline — prompt_builder feedback copy + tests — commit: pending
- T2 — S3, S4, S5 — inline — effective targets helper, prompt rendering, preflight + persistence — commit: pending
- T3 — S6 — inline — LLMLaunchPreflight renders effective thresholds + Vitest — commit: pending
- T4 — docs/LLM_GENERATOR.md — inline — commit: pending
- T5 — judgment day over T1-T4 — pending
- T6 — real checks: preflight against live Lab API, real short LLM run, Playwright on Generator panel — pending

## Log

- L1 (user, verbatim excerpt): "analiza e interpeta este analisis sobre el modulo generator LLM que hice con otro agente externo, verifica que nos conviene aplicar/implementar/mejorar, constata vs nuestro codigo: [...] todo cambio que hagamos debe venir con dia del juicio, pruebas reales, pruebas del frontend con playwright (lo que convenga segun el caso)"
- L2 (user decision): "Fase 1: H1 + H3" — "Feedback según origen de evidencia + config efectiva visible y persistida."
- L3 (evidence): iterator.py:2180-2181 copies passed/fitness from Cribado fitness (not forced 0.0 as the audit said); prompt_builder.py:1043 says "APROBADA". iterator.py:132-146 applies WR 40 / stagnation 30 when keys are omitted while `_format_fitness_targets` prints only submitted keys ("Sin objetivos específicos" for `{}`), and maps `max_consec_losses` while the run key is `max_consec_loss`.
