# Generator pending items (2026-12-09)

Resolve the LLM Generator pending items from the 2026-12-09 audit, in priority order, on branch `feat/generator-pending-items`.
Evidence base: prod DB read-only (Desktop `rtbflow.db`), Engram obs 15741.

## Specs

- S1 (user, verbatim): "1. Arreglar el test que falla usando un indicador que de verdad no esté soportado."
  Known failure: `backend/tests/test_replay_approval_api.py::test_preflight_refuses_a_strategy_the_replay_cannot_validate` — its fixture uses `value_area_state_1D`, which `actor_planner` now maps. The test must keep asserting the refusal, using an indicator that is genuinely unsupported (verified against the real gate, not assumed).
- S2 (user, verbatim): "2. Atacar por qué 15 de 23 corridas terminan sin lista corta: estudiar los motivos de rechazo del Cribado y meterlos en el prompt o en la validación previa."
  Measured (15 `empty_shortlist` milestone runs, 146 iterations): 97 PF<1 with enough trades (no edge, approximate financial prefilter); 13 zero trades; 17 under the activity floor (<10 trades; 12 of the 15 runs used a 12-day window, so the floor needs ~0.83 trades/day); 11 fire_rate guard; 5 archetype; 3 parse/syntactic.
- S3 (user, verbatim): "3. El presupuesto previo a lanzar solo estima los tokens de salida. No cuenta el planner, el historial ni los reintentos, así que no es un tope real de gasto."
- S4 (user, verbatim): "4. El catálogo ofrece indicadores de OI y liquidaciones sin comprobar que haya datos para la ventana elegida. El OI anterior al 13 de febrero no existe."
- S5 (user, verbatim): "5. Quedan seguimientos menores registrados en generator-followups-defaults-and-hardening.md: position_size escalar, un bucle de symlink, los reintentos del SDK de Anthropic y demoras de BEGIN IMMEDIATE. Hay que confirmar si siguen vigentes."

## Tasks

- T1 — S1 — replace the stale fixture indicator with a genuinely unsupported one (`lthttf_active`, rejected by actor_planner) — worker — commit: `b177ea49` (35 passed)
- T2 — S5 — confirm W1-W5 in HEAD: already fixed in `d1edea60` (scalar sizing, symlink loop, AsyncAnthropic max_retries=0) and `280d3ea7` (BEGIN busy-wait scaled to busy_timeout); rerun their focused tests — parent — commit: n/a
- T3a — S3 — pre-launch estimate becomes a conservative upper bound of locally accounted cost (input incl. history, planner, repairs, critic, retries, top-tier pricing) with breakdown — worker — commit: `cf303986`
- T3b — S3 — runtime per-attempt reservation: refuse any call whose worst case would cross the cap; explicit stop reason — worker — commit: `cfbce93b` (guard primitives), `52d7acf1` (context injection; slice boundary ~400 lines reached here), iterator wiring parked on branch `wip/t3b-runtime-reservation` (`c2d3b967`, root suite red: 9 failures; `max()` reconciliation undercounts mixed charges; guard keeps its own spent total) after six worker rounds without convergence
- T4 — S2 — feed Cribado rejection causes back: explicit activity target from window and min trades, run-level rejection summary in the iteration feedback — worker — commit: `dfa483c6`, `0e1edc5c` (resume restore + loop test)
- T5 — S4 — data-availability check of OI and liquidation data for the chosen window; unavailable families leave the catalog and are rejected in pre-validation — worker — commit: `cb46957f` (coverage), `f89944c2` (catalog + pre-validation; retries keep rebuild + 409 drift contract), `b283e3d6` (readiness UI + docs)
- T6 — all — Judgment Day on the branch diff — judges — commit: n/a

## Log

- L1 (user, verbatim): "respecto a Generatoe LLM resuelve: Pendientes y mejoras posibles, por prioridad: 1. Arreglar el test que falla usando un indicador que de verdad no esté soportado. 2. Atacar por qué 15 de 23 corridas terminan sin lista corta: estudiar los motivos de rechazo del Cribado y meterlos en el prompt o en la validación previa. 3. El presupuesto previo a lanzar solo estima los tokens de salida. No cuenta el planner, el historial ni los reintentos, así que no es un tope real de gasto. 4. El catálogo ofrece indicadores de OI y liquidaciones sin comprobar que haya datos para la ventana elegida. El OI anterior al 13 de febrero no existe. 5. Quedan seguimientos menores registrados en generator-followups-defaults-and-hardening.md: position_size escalar, un bucle de symlink, los reintentos del SDK de Anthropic y demoras de BEGIN IMMEDIATE. Hay que confirmar si siguen vigentes. en worktree. cusndo convenga juzgas con skill dis del juicio"
- L2 (evidence): S2 histogram above. Two thirds of the failures are candidates with enough trades and PF<1: no prompt or validation change creates edge; the addressable share is activity (30) and validation rejections (19).
- L3 (evidence): S5 fixes present in HEAD (`backend/generator/milestone_runtime.py:117,158-163`, `backend/llm/anthropic_provider.py:106`, `backend/storage/database.py:389-443`).
