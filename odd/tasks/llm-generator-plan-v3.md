# LLM Generator — Plan Maestro V3
Apply `docs/RTB_FLOW_LLM_GENERATOR_PLAN_MAESTRO_CONSOLIDADO_V3.md` (the plan IS the detailed spec; read it fully, especially §0, §2, §3, §5, §7, §9.1, §15, §19).
Branch `feat/llm-generator-plan-v3` from `b30275d`. Generator-only scope; all new behavior behind flags default OFF.

## Specs
- S1 (owner, verbatim): "analiza, interpeta y aplica lo que esta en el siguiente documento. no corrompas el programa ni te desvies de los objetivos estabelcidos. y algo no va acorde de los objetivos del programa pues me lo dices. trabaja de manera autonoma, solo cuando el riesgo es alto pues paras y lo dices"
- S2 (owner, verbatim): "no corrompas ni danes el programa. receurda que tenemos data cacheada que no costo 5 dias de trabajo"
- S3 Cache gate (plan §0, verbatim): "No cambiar su `code_hash`, su `CACHE_SCHEMA_VERSION`, su `BacktestConfig`, el conjunto/planner de actores, las entradas del cache, ni el formato del cache". Baseline: `code_hash=671fa38ee0a9f268`, `CACHE_SCHEMA_VERSION=1`, 299 day files with that hash (+43 stale `d3697f55891fac28`) in `C:/Users/Administrator/Desktop/RTB-Flow-v1.0/data/nautilus_indicator_cache/btcusdt_precise/` (6.3G). No cache build process running at baseline. Every unit must end with the same hash and no writes under `data/`.
- S4 Scope gate (plan §0/§3.2): edits only under `backend/generator/`, generator-only adapters in `backend/api/generator_routes.py`, `frontend/src/components/generator/`, `frontend/src/hooks/useGenerator.ts`, `scripts/llm_generator.py`, generator tests/docs. NO edits to `backend_nautilus/**`, `backend/signals/**`, `backend/ai_analysis/**`, `backend/llm/**` (unless proven generator-only), indicators, supervisor, recorders, Campaigns, Robustness.
- S5 Flags (plan §9.1, verbatim names, default false): `exploration_progress_v1`, `memory_evidence_tiers_v1`, `hypothesis_planner_v1`, `structured_strategy_draft_v1`, `hypothesis_critic_v1`, `research_record_v1`, `quality_dashboard_v1`, `unified_cli_v1`. Never sent to `BacktestConfig` nor the cache key. OFF ⇒ previous behavior byte-identical.
- S6 M1 (plan §5 MEJORA 1, tasks M1.1–M1.7, acceptance "Aceptación M1").
- S7 M5a (plan §5 MEJORA 5 M5.1–M5.3 + Annex B1), offline, fake provider, no DSPy.
- S8 M2 (plan MEJORA 2, M2.1–M2.7). S9 M3 (MEJORA 3, M3.1–M3.6 + Annex B2). S10 M6 (MEJORA 6). S11 M4 (MEJORA 4 + Annex B3). S12 M7 (MEJORA 7). S13 M5b DSPy spike (needs owner authorization to install — NECESITA AUTORIZACIÓN). S14 M8 (MEJORA 8).
- S15 Review policy: judgment-day after each phase (each Mejora) before starting the next; final cache/hash audit at the end (plan §7.4, §19).

## Tasks
- T0 WU-00 baseline (S3) — inline — done (no commit; recorded here)
- T1 M1 exploration progress + memory tiers (S6, S3-S5) — worker — slices `abe335e`, `89e17c8`, `f82461e`; slice 3 pending parent commit and frontend verification.
- T2 M5a synthetic benchmark (S7, Annex B1/F) — worker — done: de29ee2, 72cd5da, 2482b7c (report docs/generator_evals/BASELINE_M5A.md)
- T3 M2 hypothesis planner (S8) — pending
- T4 M3 typed draft → YAML (S9) — pending
- T5 M6 critic (S10) — pending
- T6 M4 research record/export (S11) — pending
- T7 M7 quality panel (S12) — pending
- T8 M5b DSPy spike (S13) — blocked: owner authorization to install
- T9 M8 UI/CLI parity (S14) — pending
- T10 final audit (S3, S15) — pending

## Log
- L1 (owner request, verbatim): "analiza, interpeta y aplica lo que esta en el siguiente documento. no corrompas el programa ni te desvies de los objetivos estabelcidos. y algo no va acorde de los objetivos del programa pues me lo dices. trabaja de manera autonoma, solo cuando el riesgo es alto pues paras y lo dices.... organiza todo el trabajo, mira si lanzamos al finalizar skill dia del juicio o lanzamos luego de cada fase.... no corrompas ni danes el programa. receurda que tenemos data cacheada que no costo 5 dias de trabajo... documento:  C:\Users\Administrator\Desktop\RTB-Flow-v1.0\docs RTB_FLOW_LLM_GENERATOR_PLAN_MAESTRO_CONSOLIDADO_V3"
- L2 Baseline evidence: HEAD b30275d matches plan baseline. Hypothesis §2.3.1 CONFIRMED by reading: `nautilus_batch_worker.py:330-352` forces `fitness_score=0.0`; `iterator.py:620-624` patience improves only on `fitness_score > best_fitness_seen` ⇒ under Cribado every iteration increments `no_improvement_count`; `iterator.py:2926` stops at iteration 11 with default `patience=10` (`models.py:94`) regardless of exploration progress. Temperature (`iterator.py:156-215`) also reads it as stagnation.
- L3 Decision: judgment-day per phase (errors compound across M2→M3→M6→M4 contracts); final audit at the end.
- L4 Sequencing conflict found by T1 worker: plan §6 lists M1 before M5a, but Annex F (later V3 revision) says verbatim "**Secuencia obligatoria:** primero WU-00 baseline/caché; después **M5a** para medir la referencia; luego mejoras M1/M2/M3/M6/M4/M7/M8 según §6". Decision (technical, parent): the newer Annex F governs ⇒ T2 (M5a) runs before T1 (M1). B1/B2 require an explicit no-regression proof with flags OFF.
- L5 M5a synthetic baseline, slice C uncommitted: 13 cases, valid YAML 12/13, strict schema 9/13, semantic pass 8/13, first-pass success 3/13, expectation match 12/13; one numeric-exit case remains a runner limitation, not a proven generator defect. Dataset SHA-256 `379f480ffca93006f6a951c7ae0f885e813ec27f192b1aa7d2f9dc1b66fa9b9b`; two summary files SHA-256 `172f9f4db5dddffa9b6db7cecb607fea069fa8845c67744e026ff6b7ef532e69`. Focused tests 12 passed; generator suite 695 passed; cache hash `671fa38ee0a9f268`. Report: `docs/generator_evals/BASELINE_M5A.md`. T2 remains in progress pending parent review, final commit identity and disposition; no fresh Replay, financial evidence or independent review is implied.
- L6 Review-policy refinement: M5a changed no production module (`git diff --name-only master...HEAD` lists only evals/, script, fixtures, tests, docs), so its review is the parent check; judgment-day runs after each production-changing phase (M1, M2, M3, M6, M4, M7, M8) and once more over the whole branch at T10.
- L7 M1 slice 1b policy: `unknown` evidence and transient provider errors neither reset nor increment exploration patience; only evidence-backed new theses reset it, while repeated hypotheses and rejected iterations increment it. Unknown hypotheses are not marked seen until evidence establishes progress. Existing budget, maximum iterations and provider-failure limits remain in force. Cribado's forced-zero fitness cannot support the legacy family-stall signal when this flag is ON.
- L8 M1 slice 3: Generator API/worker persist and reconstruct flags; absent flags retain legacy defaults. Python focused 7 passed, screening-rank tests 14 passed, generator suite 738 passed. Benchmark summary SHA-256 `172f9f4db5dddffa9b6db7cecb607fea069fa8845c67744e026ff6b7ef532e69`; cache hash `671fa38ee0a9f268`; rank implementation unchanged against master. Frontend test execution remains unverified: Vite's default bundled config loader writes temporary files under `frontend/node_modules/.vite-temp`, outside the allowed edit surfaces. No independent review is implied.
- L9 Frontend verification by parent: `npx vitest run src/components/generator src/hooks` → 31 files, 165 tests passed. Finding left for owner (not changed, it alters default prompt behavior): `backend/generator/llm_designer/templates/system_prompt.txt:129` tells the LLM the exit schema "demostró edge real (PF 1.20 en backtest 30 días)" — an unbound historical claim with no recorded authority (not a fresh Replay receipt).
