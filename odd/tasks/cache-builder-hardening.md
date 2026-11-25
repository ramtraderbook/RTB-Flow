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
- L4: Commits: T1 520d3473, T6 (PR2) a24a1692, T4 (PR1) 41c99949. Slice boundary: branch past ~400 lines; each PR is its own commit for separate review.
- L5 (user, relayed from the VP/phase5 session): "Base de la rama: perf/vp-bars-phase5 (commit e3ee722c). Ya incluye Volume Profile (cbdd7c74) y la fase 5, así que reconstruís una sola vez con las dos mejoras. ... Al mergearlos se invalidan los 299 días cacheados, que se reconstruyen en unos 2,5 días ... Falta verificar el calentamiento de producción: mi verificación cubre 0 y 1 día de calentamiento, no los 60 días de producción. ... PR #276: el lanzador y el banco de medición no tocan el caché."
- L6: e3ee722c sits 88 commits behind origin/master (base a9740972), so it was MERGED (8fa87905), not used as rebase base, to keep master's EOL-alias/fail-closed hash fixes. New code_hash after merge: ccbd18b643bcba36 (was ed244264f188eb38). Hardening PRs still touch no hashed file.
- L7: JD PR1 round 1: severe IDs JD-A-001..007, JD-B-001 frozen (ledger a33919af...); fix running. JD PR2: judge A JD-A-001 CRITICAL; judge B pending.
- L8: JD PR1 terminal: JUDGMENT: ESCALATED. Round 1 fix fd4df030 (JD-A-001/002/003/006/007, JD-B-001 verified by both judges). Round 2 fix 1a620ace: JD-A-004 verified by both. JD-A-005 corroborated by both after round 2: default verify still certifies a manifest that omits a consumed feed (dependency_scope is advisory), and `--profile cache_build` can never certify an honest six-feed dataset (funding_rate has utc_day=None so the feeds x days cross-product never matches; funding is always partial; aggTrades/liquidations are always closed_utc_day_unverified_coverage). Final suite at 1a620ace: 48 passed. Informational WARNINGs not fixed: JD-B-R1-001 (fixed by round 2), all-null float OHLCV still certifies, plus round-0 WARNING/SUGGESTION rows JD-A-008..012, JD-B-002..013.
- L9 (owner decision on PR1 escalation): "Follow-up PR que rediseñe el inventario". New task T10 (PR1b): per-feed-kind inventory (daily vs range), explicit statuses CERTIFIED_SOURCE_UNVERIFIED_COVERAGE / CERTIFIED_INVENTORY_ONLY, honest six-feed cache_build profile; own judgment day (T11).
- L10: JD PR2: judge B found no severe rows (82/57,034 fuzz divergences, all a lost WARNING log; 0 return/exception divergences). Frozen severe ID JD-A-001 only (ledger 1375506c...); round 1 fix running.
- L11: JD PR2 terminal: JUDGMENT: APPROVED. JD-A-001 fixed in 4285a287, verified by both judges (judge B: 191,664-comparison differential fuzz vs the real 520d3473 module; only divergence is the accepted load() ValueError -> None miss). Final verification: 140 cache tests passed, code_hash ccbd18b643bcba36. Informational WARNINGs not fixed: lost WARNING log when _build_day_cache raises (JD-B-001 initial), differential oracle weakness (now loads real module), bench not runnable from a clean tree without sys.path bootstrap, stale docstring/comment about read count, bench assert under python -O.
- L12: PR1b committed cab4fdb4; JD round 1 fix abd3af79 (63 passed); rejudge running.
- L13: JD PR1b terminal: JUDGMENT: APPROVED. Round 1 fix abd3af79; all six frozen IDs (JD-A-001..004, JD-B-001, JD-B-002) verified by both judges; final verification 63 passed. Judge B: honest real-layout six-feed dataset reaches CERTIFIED_SOURCE_UNVERIFIED_COVERAGE; real funding_rates.json (734 rows) is gap-free on the 8h grid. Finding: real data has NO window where all six feeds overlap (aggTrades 2026-01-01..2026-10-26, net_positions from 2026-11-02, OI from 2026-07-25, liquidations from 2026-08-26), so every historical cache-build window runs with at least net_positions absent. Informational WARNINGs not fixed (PR1b initial): default verify never certifies event-feed days (CERTIFIED_INVENTORY_ONLY unreachable for aggTrades/liquidations), open-then-closed day reports SOURCE_CHANGED, funding loader rate cap not checked, non-contiguous inventory days, duplicate feed declarations collapse, invalid JSON exit 1 without status, dependency_scope always says cache_build.
