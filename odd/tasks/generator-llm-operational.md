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
- S10 Objectives (CLAUDE.md): Cribado never approves; finalists only via fresh Replay Nautilus; no AI coupling to the Signal Engine.

## Tasks

- T1 S2-S4 real smoke Zen + OpenAI via Lab API — inline — pending
- T2 S5 embedded planner cost — inline — pending
- T3 S8 selector fallback — inline — pending
- T4 S7 deferred UI/Replay items — route TBD — pending
- T5 S6 Playwright Lab UI — inline — pending
- T6 S9 Judgment Day — jd judges — pending
- T7 S10 docs + close — inline — pending

## Log

- L1 User (verbatim): "si vamos resuelve todo... ten en cuenta que dividos en data y lab... vamos soluciona todo y deja funcionano al generator llm... funcionando sin errores y que cumpla los objetivos establecidos..."
- L2 Previous turn audit: plan V3 M1-M8 closed with JD APPROVED; gaps: no paid call to DeepSeek Flash default, OpenAI evidence predates a5b51f27, no JD ledger for a5b51f27, Playwright navigation only, deferred items S7, T19 embedded planner cost pending.
- L3 Production state 2026-11-19: Desktop master 4304e6f4 = origin/master, split mode; Data 8000 healthy, Lab API 8001 listening, Lab UI 5173, Data UI 5174. Lab /api/generator/llm/providers reports anthropic, opencode_zen (default deepseek-v4.1-flash) configured.
