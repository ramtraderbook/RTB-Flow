# Cache builder hardening (PR0-PR2)

Implements PR0-PR2 of `docs/research/RTB_FLOW_CACHE_BUILDER_HARDENING_SPEC.md` (sections 3-9 are binding; contracts C1-C8 are inviolable).
Branch `perf/cache-builder-hardening`, worktree `orca/workspaces/RTB-Flow-v1.0/cache-hardening`. Never edit the hashed Cribado surface (`cache_build_core.py`, `catalog_helpers.py`, etc.).

## Specs

- S1: "Nunca alteres Data, bots, paper/live, los archivos brutos o cachés históricos."
- S2: "Cualquier propuesta de optimización debe conservar los contratos de fidelidad y demostrar paridad antes de cambiar el camino productivo."
- S3: "una vez revisado, implementa por PRs aislados."
- S4: "luego de cada implementacion o al final (como tu consideres) lanza dia del juicio para auditar..."
- S5: "estoy tabajando con otras sesiones en otros temas, no interfiramos... creemos una rama/worktree...."
- S6: "5 dias, el punto intermedio. tu elije la fecha. ojala sea un periodo con bastante volatilidad para rener numeros extremos." Chosen window: 2026-02-02..2026-02-06 (largest aggTrades files of the dataset; 2026-02-05 = 170 MB). Caveat: pre-2026-02-13 OI is irrecoverable, so OI actors run degraded (None).
- S7 (spec PR0): read-only baseline; stage timings measured from outside the hashed surface; output only to an isolated cache dir under %TEMP% and `results/cache_builder_perf/<run_id>/`; deliver `CACHE_BUILDER_BASELINE.md` and `CACHE_SOURCE_DEPENDENCIES.md`.
- S8 (spec PR1): source manifests (SHA-256 per feed/day/file), coverage report, verify/inspect read-only tooling, opt-in sidecar; negative tests T04, T05, T06, T20; `code_hash` unchanged.
- S9 (spec PR2): single decompression in `day_cached_with_matching_warmup` with identical return/exception semantics; call-count tests on every path; benchmark T15 on 30+ built days; do not merge if no material gain.

## Tasks

- T1 [S5] Worktree + branch, research docs committed — route inline — commit: pending
- T2 [S1,S6,S7] PR0 baseline profiler + baseline/dependency reports — inline — commit: pending
- T3 [S4] Judgment day on PR0 — judgment-day — pending
- T4 [S1,S2,S8] PR1 source manifests + tests — inline — commit: pending
- T5 [S4] Judgment day on PR1 — pending
- T6 [S1,S2,S9] PR2 skip-guard single read + tests + benchmark — inline — commit: pending
- T7 [S4] Judgment day on PR2 — pending

## Log

- L1 (user, original request): "C:\Users\Administrator\Desktop\RTB-Flow-v1.0\docs RTB_FLOW_CACHE_HARDENING_Codex_PI ... Lee `RTB_FLOW_CACHE_BUILDER_HARDENING_SPEC.md` y `AUDITORIA_CATALOGO_V4_CACHE_BUILDER_216.md`. Primero valida el commit, revisa `docs/OPERATIONS_RUNBOOK.md` y el código real actual, produce un diagnóstico y plan PR0→PR2 **sin modificar aún código o datos ni iniciar un build real**. Nunca alteres Data, bots, paper/live, los archivos brutos o cachés históricos. Cualquier propuesta de optimización debe conservar los contratos de fidelidad y demostrar paridad antes de cambiar el camino productivo. Devuélveme cuáles hipótesis confirmaste y qué pruebas faltan; una vez revisado, implementa por PRs aislados. ... luego de cada implementacion o al final (como tu consideres) lanza dia del juicio para auditar... estoy tabajando con otras sesiones en otros temas, no interfiramos... creemos una rama/worktree...."
- L2: Diagnosis delivered (Engram #15497). Baseline hashes: code_hash ed244264f188eb38, actor_plan_hash 5f49419e79e1b9be, engine_order_hash c81528e3ae0e0978, CACHE_SCHEMA_VERSION 1.
- L3 (user): "5 dias, el punto intermedio. tu elije la fecha. ojala sea un periodo con bastante volatilidad para rener numeros extremos.  te apruebo el plan"
