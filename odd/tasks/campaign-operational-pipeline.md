# Campaign operational pipeline
Make `/campaigns` operational across every pipeline phase, porting what RTB-MT5 added since the first adaptation, with Judgment Day after each phase.
Branch: `feat/campaign-operational-pipeline` · Worktree: `C:/Users/Administrator/orca/workspaces/RTB-Flow-v1.0/campaign-operational` · Base: `c6cc76de` · Local work-unit commits only; push/merge are owner decisions · Never build; never touch Nautilus engine, the Cribado cache hashed surface, data/cache, or `/generator`.

## Specs

- **S1 — Operational end-to-end:** «necesito tener a /camaping operativo y funcioanl con todos sus modulos/fases del pipeline....». Check: every state from IDEA to TESTNET_PASSED is reachable through supported interfaces (CLI and protected web), each transition backed by real evidence; APPROVED_FOR_REAL stays evidence-only and never arms mainnet.
- **S2 — Port RTB-MT5 progress:** «mira que nos falta por adaptar o mejorar de RTB-MT5 en RTB-Flow lab!!». Check: durable jobs (lease/deadline/watchdog/recovery), preflight/readiness, automatic search-cost accounting feeding DSR, frozen finalist shortlist with decisive fresh Replay Nautilus, guided creation, dossier/comparison; adapted to Binance/Nautilus, no Model1/Model4 or MT5-terminal copies.
- **S3 — Judgment Day per phase:** «recuerda que luego de cada implemetnacion/fase o en la parte final debes verificar con dia del juicio.....». Check: each phase F1–F6 closes with a Judgment Day verdict recorded in Log before the next phase starts.
- **S4 — Scope decision (owner, 2026-11-19):** «F1–F6 completo, en orden, JD por fase». Check: phases run in order F1→F6.
- **S5 — Web mutation decision:** «Sí, con token RTB_LIVE_API_TOKEN + loopback». Check: mutating campaign endpoints require the live token (header `X-RTB-Live-Token` or Bearer) and refuse non-loopback callers when the token is unset; reads stay separate and GET-only.
- **S6 — Post-paper decision:** «Solo ingerir evidencia de ambos». Check: after APPROVED_FOR_PAPER the campaign never launches paper or testnet sessions; it ingests and evaluates their evidence only.
- **S8 — Robustness methods from RTB-MT5:** «luego de todo lo aprobado y cumplas todas tus recomendaciones, deberiamos tambien trabajar en ver las mejores que tiene RTB-Mt en cuestiones de analisis de sensibilidad, robustez, montecarlo, walkforward y ver que aplica en neustro proyecto rtb-flo lab para implementar». Check: after F6, compare RTB-MT5 sensitivity/robustness/Monte Carlo/walk-forward methods against Flow Paso 6 and implement the applicable ones.
- **S7 — Fidelity invariants (CLAUDE.md):** Cribado PnL/WR never ranks or approves; finalists always fresh Replay Nautilus; depth strategies skip Cribado fail-closed; determinism preserved.

## Tasks

- **T1** [S1,S2,S7] `done` — F1 Harden: B fixed (start_pending, advance status), E fixed (admission bound to campaign candidate + YAML sha, zero side effects on refusal), A honest (resume returns BLOCKED/next_action; real step deferred to F2), C/D already fixed with regressions; library-runner fixture repaired (27 pre-existing errors). 1031→1034 passed. Route: worker. Commit: 54d0cf90
- **T2** [S3] `done` — JD F1: `JUDGMENT: ESCALATED`. 2 rounds; JD-A-002 verified by both; JD-A-001 verified by B, residual regression by A: screening runner exceeding the 24h lease (`approval/bundle.py:154`) can overlap a reclaimed retry. Carried into T3. Final verification 1034 passed. Commit: (JD fixes) see L6
- **T3** [S1,S2] `done` (residuals in T3b) — Commits 91a13ad4..c65a0a23: `campaign/stage_runs.py` (lazy table, CAS claim, identity-proof reclaim, heartbeat, deadline watchdog, output reuse), `campaign/process_identity.py` (ctypes, psutil-free), driver/library_execution/bundle integration, CLIs `jobs`/`release-run`/`release-screening`, approval `resume` one real step, BUSY exit 3. Original text: F2 Durable execution: persisted job table with lease, deadline, heartbeat/watchdog, proof-based recovery and resume without duplicate work; MUST include lease renewal/heartbeat for the bundle screening claim (JD-A-001 residual) and a real one-step `resume` for the approval CLI (A). Also carry JD F1 warnings: rejected-candidate state admission (JD-B-001), resume omits checkpoint_id/subject (JD-A-005), KeyError on unknown operation id (JD-B-007), refused start creates db file (JD-A-003), downstream_calls misreport (JD-A-006), driver comment/diagnostic still say APPROVED_FOR_PAPER cap (JD-A-007/B-005). Risk: item 4. Commit: —
- **T3b** [S1,S2] `done` — A-002/A-011/A-004 fixed; independent verify #1 found wrapper-first + split-cwd completion defects (fixed), verify #2 found default JobManager `cancelled` treated as tree cleanup (fixed: tree-cleanup confirmation is a declared capability; default manager → cleanup_unconfirmed). Last fix proven by RED/GREEN regression only (no third independent verify). 1118 passed. Commit: see git log after c65a0a23. Original: F2 residuals escalated by JD F2: (A-002) `approval/library_execution.py:224-231` cancellation with unconfirmed cleanup must mark `cleanup_unconfirmed` (no respawn); (A-011) record `output_ref` resolved against the child's PROJECT_ROOT/cwd, not the caller's; (A-004) a bounded-runner TimeoutExpired with confirmed cleanup must leave the producer attempt retryable (FAILED), not SPAWNING. Risk: item 4. Commit: —
- **T4** [S3] `done` — JD F2: `JUDGMENT: ESCALATED`. 12 severe frozen (B-001 BLOCKER Lab startup + 11 CRITICAL). 2 rounds; verified: B-001, A-001, A-003, A-005, A-006, A-007, A-008, A-009, A-010; survivors → T3b. Independent gentle-ai-verify (Risk item 4) initial S1/S2 FAIL drove the fixes; real 4-process race, crash recovery, CLI release and base-DB migration PASS. Final verification 1109 passed. Commits 09b73b1d, c65a0a23.
- **T5** [S2,S7] `done` — Commits 19db02f5, 72a40cc7 + identity_version follow-up. `campaign/preflight.py` strictly read-only (no OOS reveal, no cache mkdir, window_integrity before providers, depth routing via depth_actor_trust_tiers), CLI `preflight` exit 0/4, auto before each planned spawn; `campaign/search_cost.py` evidence-backed global ledger (same symbol + overlapping campaign IS windows), deny-list identity v2 incl. fill_model/latency, snapshot-bound artifact bytes, n_trials override >= ledger, robustness echo check. 1162 passed. Original: F3 Preflight + search-cost ledger: data coverage, trust tier/depth routing, cache compatibility, OI window; automatic trial counting bound to every attempt feeding DSR. Commit: —
- **T6** [S3] `done` — JD F3: `JUDGMENT: ESCALATED`. 9 severe frozen (8 A + B-001). Verified both judges: A-001, A-003, A-005, A-006, A-007, A-008, B-001, A-004; A-002 survived only for rows written by unreleased intermediate commit 19db02f5 → closed as ordinary follow-up (identity_version 2; unversioned rows never merge; RED/GREEN). Policy decision by parent (L8). Final verification 1162 passed.
- **T7** [S2,S7] `done` — Commits f75f76a0, 0e9b122a, 5d5ef18c + follow-up. Variants (`add-variant`, auto-opens funnel K=2), `campaign/funnel.py` (frozen non-financial order by verified Cribado activity then id, no prefilter in v1, freeze boundary, decisive Replay only with driver admission marker `funnel_decisive`, SKIPPED terminal members, discard), driver enforcement (fresh Replay only, funnel_required for multi-candidate without funnel, OOS winner-only also inside store transaction), reconcile from evidence, CLI `funnel open|freeze|status|discard`. 1226 passed. Note: commit 5d5ef18c accidentally included in-flight follow-up tests (completed in next commit). Original: F4 Funnel: frozen non-financially ordered shortlist from Cribado, decisive fresh Replay revalidation, attempts counted. Commit: —
- **T8** [S3] `done` — JD F4: `JUDGMENT: ESCALATED`. 10 severe frozen (A-001 BLOCKER store OOS guard + 9 CRITICAL). Verified both: A-001, A-003, A-005, A-006, A-007, A-008, A-009, A-010. Survivors: A-002 narrow race (funnel opened while Replay in flight → fail-closed dead end) closed as ordinary follow-up (open refused while replay/oos stage run active; driver re-checks admission after claim); A-004 only for funnels frozen by unreleased 0e9b122a (missing boundary → fail closed; documented). Final verification 1216 → 1226 passed.
- **T9** [S1,S2,S5] `pending` — F5 Console: guided create, launch/resume via protected endpoints, job status, next action, comparison. Risk: item 2. Commit: —
- **T10** [S3] `pending` — JD F5. Commit: —
- **T11** [S1,S6] `pending` — F6 Post-paper: ingest paper/testnet evidence and drive PAPER_PASSED/TESTNET_PASSED; never launch sessions. Commit: —
- **T12** [S3] `pending` — JD F6. Commit: —
- **T13** [S8,S7] `pending` — F7 Port applicable RTB-MT5 sensitivity/robustness/Monte Carlo/WFO improvements. Commit: —
- **T14** [S3] `pending` — JD F7 + final whole-feature JD. Commit: —

## Log

### L1 — Original request (verbatim)

Verifica el estado de construccion de /campaing . Ya esta operativo 100% que falta? 
Ademas verifica el estado de https://github.com/ramtraderbook/RTB-MT5 de donde salio la idea para construir /campaing y adaptar para que funciones en RTB-flow. desde la primera adaptacion, RTB-MT5 avanzo bastante!! mira que nos falta por adaptar o mejorar de RTB-MT5 en RTB-Flow lab!! cuales son tus recomendaciones y sugerencias para continuar y cumplir con los objetivos de /campaing y RTB-FLOW lab... necesito tener a /camaping operativo y funcioanl con todos sus modulos/fases del pipeline.... recuerda que luego de cada implemetnacion/fase o en la parte final debes verificar con dia del juicio.....

### L2 — Owner decisions (verbatim answers, 2026-11-19)

1. Alcance — F1–F6 completo, en orden, JD por fase (Recomendado)
2. Web mutante — Sí, con token RTB_LIVE_API_TOKEN + loopback (Recomendado)
3. Paper/testnet — Solo ingerir evidencia de ambos

### L4 — Added requirement (verbatim, 2026-11-19)

luego de todo lo aprobado y cumplas todas tus recomendaciones, deberiamos tambien trabajar en ver las mejores que tiene RTB-Mt en cuestiones de analisis de sensibilidad, robustez, montecarlo, walkforward y ver que aplica en neustro proyecto rtb-flo lab para implementar

### L5 — F1 exploration

C (staging escape) fixed (`approval/bridge.py:19-28`); D (bool counts) fixed (`gates/backtest_gates.py:84-85`, `_is_integer_count`). Still present: A `scripts/run_codex_strategy_approval.py:39-49` resume == status; B `approval/bundle.py:119` calls missing `ApprovalStore.start_pending` (store has `start`, `store.py:125`); E `approval/service.py:20-28,46` admits caller candidate_id without verifying it exists, labels `evidence_class: productive`; stale docstring `campaign/driver.py:30-35`.

### L6 — JD F1 result

Judges A/B blind on 54d0cf90 (tree 08ff010f). Severe frozen: JD-A-001, JD-A-002. Round 1 fix (bundle retry validates/screens; await_owner keeps ACCEPTED) → A-002 verified both; A-001 regression (overlap runs twice). Round 2 (durable claim via claim_stage_run + release/complete) → B verified with 3 repro sets; A regression: lease 24h expiry while runner still running → second invocation. Verdict ESCALATED; residual owned by F2.

### L7 — JD F2 and worker routing notes

Workers repeatedly stopped on large units; splitting into small disjoint units with exact insertion points worked. Parent decisions: no invented timeouts (deadline optional); reclaim only on identity proof of owner AND child; SPAWNING ambiguity fail-closed with operator release; no `time` import in campaign/ (frozen now_ms default clock, wall clock injected by callers); job without `proc` = no OS child (retryable); PASS/FAIL→COMPLETE, INCONCLUSIVE/ENGINE_ERROR→FAILED retryable. JD F2 BLOCKER: index DDL in CAMPAIGN_TABLES_DDL broke Lab `connect_existing` — stage-runs table now lazy. Slice boundary: branch past ~400 lines (2366 at c65a0a23); delivery shape decided at publish time.

### L8 — DSR trial-scope policy (parent decision, pending owner review)

JD-B-001 showed production creates one candidate per campaign, so a per-campaign ledger always counts ~1 and DSR used n_trials=2. Parent chose the conservative scope: count distinct trial identities across ALL campaigns with the same symbol whose campaign IS windows overlap (re-testing on the same data = data snooping). Stricter approvals; owner may revise.

Owner answer (verbatim, 2026-11-19): «Global: mismo símbolo + ventanas IS superpuestas (Recomendado, ya implementado)».

### L3 — Diagnosis evidence

Backend real (18 states, driver dispatches Cribado→Replay→WFO→Sensitivity→Scenarios→Latency→OOS→APPROVED_FOR_PAPER via `scripts/run_campaign.py run`); paper/testnet gates evaluate evidence only; `/campaigns` GET-only; prior feature `odd/tasks/campaign-yaml-orchestration.md` closed (merged 42c8199). Audit `docs/audits/CAMPAIGNS_MT5_COMPARISON_2026-11-13.md` findings A/B/D/E not confirmed fixed. RTB-MT5 ROADMAP migrations 047–061 (durable jobs, funnel-v1, real-tick admission); commit history unavailable (404).
