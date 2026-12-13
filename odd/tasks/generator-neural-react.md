# Generator LLM/AUTO — React rebuild to the Neural artboards

Rebuild the real Generator page (LLM first, AUTO preserved) to match the approved artboards in `design/generator-neural/`, keeping every real control and data contract.
Branch `feat/generator-neural-react` in worktree `D:/RTB-Flow/.worktrees/generator-react`, from master 29c3c616 (Neural palette already global).

## Specs

- **S1 — Objective.** Owner: "ok vamos necesitamos terminar el tema para verificar/audita por completo el obketivo de esta sesion que es el frontend de generator llm/auto!!". The Generator page (`frontend/src/pages/GeneratorPage.tsx`, `frontend/src/components/generator/**`) is rebuilt to the artboards: 01 launch LLM (chosen layout: three-column inspector + launch rail), 04 live LLM, 05 results LLM, 06 strategy detail, 07 history & comparison, 08 quality, 09 launch AUTO, 10 live AUTO, 11 results AUTO; 00 is the system board.
- **S2 — Original goals of the redesign** (owner, earlier in this redesign): rejected «todo tan grande, tan separado», endless scroll and generic AI look; wants a compact professional layout in the brand palette, LLM prioritised without losing AUTO, all controls present and operable, and the running process understandable by stages, bars and %, plus iterations, trades, equity curves, history, comparison and quality. At 1920×1080 no page scroll; below 1600×1000 bounded internal scroll.
- **S3 — No lost function.** Every real control and behaviour survives: direction BOTH; causal critic separate from the consultative LLM critic; model catalogue with «— default —» reset on provider change; real launch preflight; pause/resume only in the classic lane; composition, hypothesis, abstentions and mechanism diversity from PR #374; ReplayApprovalPanel; SearchRiskCard; trades drawer; filters/sort; VALIDAR TOP N; save blocked on rejection or while a Replay runs; recovery of saved strategies; tab routing `?tab=` and keyboard navigation. Existing tests stay green unless a test pins old layout, in which case it is updated without weakening behaviour assertions.
- **S4 — Honest data.** Frontend only. Where an artboard shows data the frontend does not receive today (fine-grained live stages, per-stage timings, heartbeat, per-attempt milestone ledger, AUTO strategies during the run, p95/distributions, history window/rejections, per-trade quantity, per-strategy equity series when absent), render «Sin datos · requiere backend» instead of inventing it. Never invent telemetry or alter calculations. Cribado stays labelled approximate and separate from Replay Nautilus; VALIDATED means a fresh bounded Replay ran, not approval or profitability.
- **S5 — Visual system.** Neural chrome tokens from `frontend/src/styles/globals.css` and the style guide (data colours from the guide; red-marker rule only on surface-2/3 and selected/hover wash); panels radius 10, controls 28 px, minimum 11 px text, European number format, ISO dates; colour never the only cue; WCAG 2.2 AA (axe clean on the Generator route).
- **S6 — Delivery and checks.** No application build (CLAUDE.md); Vitest focused per unit and full suite before merge; capture before/after at 1366×768, 1440×900, 1920×1080, 2560×1440; rtb-financial-ui-audit and Judgment Day on the real React before merge; work-unit commits ≈400 lines.

## Tasks

| ID | Specs | Unit | Route | Commit |
|---|---|---|---|---|
| G1 | S1 S2 S3 S5 S6 | Shell + launch LLM (01): `GeneratorShell`, `generator-theme.css`, `ConfigPanel` LLM sections, `launch/*`, `LaunchReadiness` → three-column inspector + rail | writer | |
| G2 | S1–S6 | Live LLM (04): live parts of `LLMResultsPanel`, `live/*`, `LLMIterationsTable`, funnels, steppers | writer | |
| G3 | S1–S6 | Results LLM (05): `LLMTopPanel`, `ResultsSummary`, results view of `LLMResultsPanel` | writer | |
| G4 | S1–S6 | Strategy detail (06): `CandidateDetailPanel`, `DetailPanel`, `ReplayApprovalPanel`, `SearchRiskCard`, `StrategyTradesPanel`, `TradeDetailDrawer`, `VirtualizedTradesTable`, `EquityCurveChart` | writer | |
| G5 | S1–S6 | History & comparison (07): `RunHistory`, comparison in `LLMQualityPanel` | writer | |
| G6 | S1–S6 | Quality (08): `LLMQualityPanel`, `MechanismDiversityBlock`, `NicheArchive` | writer | |
| G7 | S1–S6 | Launch AUTO (09): `launch/auto/*`, AUTO part of `ConfigPanel` | writer | |
| G8 | S1–S6 | Live AUTO (10): `ProgressPanel` | writer | |
| G9 | S1–S6 | Results AUTO (11): `AutoResults`, `ResultsTable` (+ batch validate) | writer | |
| G10 | S6 | Captures, axe, rtb-financial-ui-audit, Judgment Day | parent + judges | |
| G11 | S6 | Merge to master and cleanup | parent | |

## Log

- **L1** (owner, verbatim): "ok vamos necesitamos terminar el tema para verificar/audita por completo el obketivo de esta sesion que es el frontend de generator llm/auto!!"
- **L2** Parent scope decision announced to the owner: frontend only; data not received today is shown as «Sin datos / requiere backend» (S4); backend telemetry would be a separate feature.
- **L4** Decisions so far: LLM is the default launch mode (owner prioritises LLM); launch enablement rule unchanged (no new preflight gating); history stage bars map LLM `iterations_completed`/`iters_passed`/`candidates_count`/`validated_count` and AUTO `total_tested`/`total_passed` (scale `total_generated`) — the semantics of `candidates_count` as the third stage must be confirmed in the audit; AUTO live run configuration is not in the progress data, shown as requiring backend.
- **L5** Integration still pending after the component units: the quality layout (funnel, archive, comparison in one board) and the results LLM layout are composed in `LLMResultsPanel.tsx` / `GeneratorPage.tsx`; they are done in G3 after G2 releases `LLMResultsPanel.tsx`. Native date inputs show the browser locale; the board adds the ISO value next to them.
- **L6** G9 added a client-side Save gate in AUTO results (blocked on a rejected Replay or while a Replay/batch runs), aligning AUTO with the LLM gate in S3; previously AUTO left it to the server gate — more restrictive, review in Judgment Day. The AUTO confirm label changed to English («Confirm») under the owner's English-buttons decision. `frontend/src/components/generator/results/` matches `.gitignore:63` (`results/`): new files there must be added with `git add -f`.
- **L3** Explorer map (master 29c3c616): page composes five tabs via `GeneratorShell` (`?tab=launch|live|results|history|quality`); `ConfigPanel` 619 lines (11 tests), `ProgressPanel` 904 (0 tests), `ResultsTable` 786, `LLMResultsPanel` 608, `DetailPanel` 506, `LLMReasoningPanel` 498, `CachePanel` 498; 48 test files. Colour debt: hardcoded literals in most components (ProgressPanel 125, LLMReasoningPanel 77, DetailPanel 73, ResultsTable 68, ConfigPanel 52 …); `ConfigPanel.tsx:32` labels `#6b7280` fail axe (3,51:1). Data contracts: launch `DEFAULT_CONFIG` + preflight (`useGenerator.ts:57-260`), live WS `syncProgress` (`:434`) + funnel/iterations polling, results `/llm/runs/{id}/top`, history `/runs`, `/llm/runs`, quality/archive own fetches.
