# Generator LLM operational closure (Data/Lab split)

Make the LLM Generator work end to end in the Lab program (port 8001) with OpenCode Zen and OpenAI, close the pending/deferred items left by the plan V3 audit, and prove it with real paid runs, Playwright and Judgment Day.
Branch `feat/generator-llm-operational` from origin/master 4304e6f4.

## Specs

- S1 User request: "si vamos resuelve todo... ten en cuenta que dividos en data y lab... vamos soluciona todo y deja funcionano al generator llm... funcionando sin errores y que cumpla los objetivos establecidos..."
- S2 The Generator must run in the Lab program (Data/Lab split, ADR-0015) without touching the Data program or the Cribado hashed surface.
- S3 Real paid smoke with OpenCode Zen and the current default `deepseek-v4.1-flash`, small capped run, launched through the Lab API: no errors, iterations persisted, cost reported.
- S4 Real paid smoke with OpenAI direct after the last default/catalog change: no errors, cost reported.
- S5 Embedded planner real cost measurement (pending T19 of plan V3).
- S6 Playwright on the Lab UI (5173): launch a run from the browser, progress, history, quality panel, 0 console errors.
- S7 Deferred items from odd/tasks/generator-audit-fixes.md: Save button in the LLM panel; resume Replay after reload/restart; propagate run fees/slippage to the Replay UI.
- S8 Generator selector consistency: Anthropic hidden for new Generator launches, including the fallback list (ConfigPanel.tsx:497).
- S9 Judgment Day over the delivered changes (and a5b51f27 which had none).
- S11 (from L9) An LLM response whose strategy YAML has top-level `enabled: false` must be rejected in the LLM validation stage (before any backtest/Cribado subprocess) with a clear, actionable rejection the feedback loop sends to the next iteration (e.g. return an enabled, valid strategy instead of a disabled placeholder). Model-agnostic; no change to AUTO/MANUAL or to the Cribado hashed surface.
- S12 (from L10) After the operator clicks INICIAR LLM, and after a page reload while a run is active, the generator panel must show and poll the active run (the one `/api/generator/llm/runs/active` reports), never a stale previously completed run.
- S10 Objectives (CLAUDE.md): Cribado never approves; finalists only via fresh Replay Nautilus; no AI coupling to the Signal Engine.

## Tasks

- T1 S2-S4 real smoke Zen + OpenAI via Lab API — inline — pending
- T2 S5 embedded planner cost — inline — pending
- T3 S8 selector fallback — inline — done a9aba519 (RED 1 failed → generator vitest 24 files/172 passed)
- T4a S7 fees/slippage + Save button — gentle-ai-worker mwnrx0yy-3-3dwe — already delivered, no change (L6)
- T4b S7 Replay resume after reload/restart — already delivered by odd/tasks/generator-recovery-provenance.md S2 (L6); browser QA of reload restore folded into T5
- T5 S6 Playwright Lab UI — inline — pending
- T6 S9 Judgment Day — jd judges — pending
- T7 S10 docs + close — inline — pending
- T8 S11 reject `enabled: false` drafts at LLM validation before Cribado — gentle-ai-worker mwns3hsx-4-5k0l — done 959f36b1 (RED FAIL_BACKTEST→FAIL_VALIDATE; root tests 1068 passed/1 skipped; backend generator 1122 passed)
- T9 S12 web adopts the active/just-launched LLM run after launch and after reload — gentle-ai-worker — pending

## Log

- L1 User (verbatim): "si vamos resuelve todo... ten en cuenta que dividos en data y lab... vamos soluciona todo y deja funcionano al generator llm... funcionando sin errores y que cumpla los objetivos establecidos..."
- L2 Previous turn audit: plan V3 M1-M8 closed with JD APPROVED; gaps: no paid call to DeepSeek Flash default, OpenAI evidence predates a5b51f27, no JD ledger for a5b51f27, Playwright navigation only, deferred items S7, T19 embedded planner cost pending.
- L3 Production state 2026-11-19: Desktop master 4304e6f4 = origin/master, split mode; Data 8000 healthy, Lab API 8001 listening, Lab UI 5173, Data UI 5174. Lab /api/generator/llm/providers reports anthropic, opencode_zen (default deepseek-v4.1-flash) configured.
- L4 Finding: the HTTP API default `run_config.indicator_filters.modules=[]` is rejected by preflight ("indicator_filters.modules no puede estar vacío"); the web always sends ['orderflow']. Generator features/planner modes exist only on the classic lane (/llm/runs); milestone lane forbids `generator_features`.
- L5 T1 run A: milestone default lane, opencode_zen deepseek-v4.1-flash, 2026-07-25..2026-09-01 (cache content_check ready, 0 missing), max_iterations 3, budget USD 0.5 → run llm_a53de42b282a started.
- L6 T4 audit: the generator-audit-fixes.md deferrals are stale. Fees/slippage: freshReplayValidation.ts:133-136 reads the persisted run config, defaults otherwise; storage.py:3296-3300 exposes it; tests freshReplayValidation.test.ts:62-76,97-101. Save: LLMTopPanel.tsx:147 → CandidateDetailPanel.tsx:57-61,83-84, tests LLMTopPanel.test.tsx:55-79. Parent ran both files: 2 files/29 passed. Replay resume after reload/restart delivered in generator-recovery-provenance.md (S2, L11, L27 real cross-process E2E); browser QA of it never ran (L27) → T5.
- L7 Run A llm_a53de42b282a (Zen deepseek-v4.1-flash, milestone) finished 16:39Z in ~2.5 min, no errors: COMPLETED_NO_VALIDATED_CANDIDATE (empty_shortlist), stop max_iterations. Iter1 fail_validate R06 (poi_nearest_buy_5m role_hint=context as required), 26,201 in/3,245 out, USD 0.01175, 6.0 s. Iter2 short_aggressive_burst_fade_breakdown Cribado 341 trades, rejected by approximate financial prefilter, USD 0.01419. Iter3 long_aggressive_burst_continuation 308 trades, prefilter, USD 0.00949. Total USD 0.0354. The feedback loop recovered from R06. /quality 404 is expected (classic-lane feature). Prefilter used the API defaults WR 40 / stagnation 30 because the body omitted fitness_targets; the web sends 0/100. Per-entry-point default divergence is already documented (generator-audit-fixes.md L14a); not changed (contract used by AUTO/CLI). S3 met.
- L8 Run B llm_7923757c7882: classic lane, openai gpt-6.1-sol, planner embedded + structured draft + critic + quality dashboard + research record + exploration progress, same window, 3 iterations, budget USD 0.5, started.
- L9 Run B finished 16:41:52Z in ~2 min, no errors, stop max_iterations. Quality: planned 3 / parsed 3 / schema_ok 3 / semantic_ok 2 / critic_ok 1; total USD 0.2359 (mean 0.0786, p90 0.1057 per attempt), latency mean 22.1 s, 3 distinct thesis fingerprints. Iter1 fail_validate RA01 (breakout_confirmation needs price_level required), 41,150 in/2,337 out USD 0.1057. Iter2: the model returned a deliberately disabled draft (`enabled: false`, description "Borrador deshabilitado..." because it could not satisfy RA01); it reached Cribado and was rejected `INVALID_CONFIG: strategy is disabled` → wasted a Cribado subprocess → S11/T8. Iter3 fail_validate fire_rate (oi_longs_exiting_5m mono-trigger). Embedded planner real cost (S5/T19): no extra call; the card rides in the same typed response, so cost per attempt = the designer call (OpenAI ~USD 0.06-0.11 with 26-41k input tokens vs Zen Flash ~USD 0.01-0.014). S4 and S5 met.
- L10 T5 Playwright on production Lab UI 5173 (Desktop master 4304e6f4): /generator loads, 0 console errors; panel showed run A llm_a53de42b282a (API-launched) funnel 3/3/3(1 rej)/2/2 and the Cribado prefilter label. LLM tab defaults Zen + deepseek-v4.1-flash, WR 0, stagnation 100, payout 0. Filled brief, 2026-07-25..2026-09-01, 2 iterations, budget 0.5; "Comprobar requisitos" → "requisitos disponibles", cache content-verified, planned output $0,0098. INICIAR LLM created llm_70fdce7ac117 (source web, milestone, in_progress; /api/generator/llm/runs/active returns it). BUG: the panel kept showing llm_a53de42b282a COMPLETADO after launch and after a full reload; network shows GET runs?limit=20, llm/runs/active (200, active true run llm_70fdce7ac117 milestone), llm/runs?limit=20, then funnel only for llm_a53de42b282a → S12/T9.
