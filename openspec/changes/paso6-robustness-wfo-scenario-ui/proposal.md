# Proposal: WFO + Scenario Robustness — HTTP Feed and Frontend UI (Paso 6B/6C)

## Intent

One user story: **WFO and Scenario robustness reports are fully computed at the
data-contract + CLI level, but have NO HTTP endpoint** — only Familia A exposes
one (`/api/robustness/*`). The three planned frontend components (Fase 6B/6C of
`docs/PASO6_ROBUSTNESS_PLAN.md` §7/§8/§9) therefore cannot render, and the
`promotion_gate` pre-paper advisory (`docs/STRATEGY_PROMOTION_WORKFLOW.md`
Step 2c) never reaches the operator's eyes. This change closes the plumbing gap
end-to-end: it adds the missing HTTP feed AND the components that consume it. No
new robustness math — the `WfoReport`/`ScenarioReport` contracts and their CLI
producers already exist and are unchanged.

## Scope

### In Scope

- **WFO HTTP endpoints** in a new `backend_nautilus/api/wfo_routes.py`:
  `POST /api/robustness/wfo/run` (spawns `scripts/run_wfo_nautilus.py`),
  `GET /api/robustness/wfo/status/{job_id}`,
  `GET /api/robustness/wfo/result/{job_id}` (serves the emitted `WfoReport`
  JSON, schema `familia_b_wfo/4`). Subprocess-worker pattern mirroring the
  Familia A router exactly.
- **Scenario HTTP endpoints** in a new `backend_nautilus/api/scenarios_routes.py`:
  `POST /api/robustness/scenarios/run` (spawns `scripts/run_scenarios_nautilus.py`),
  `GET /api/robustness/scenarios/status/{job_id}`,
  `GET /api/robustness/scenarios/result/{job_id}` (serves the `ScenarioReport`
  JSON, schema `scenarios/2`, carrying `promotion_gate`).
- **Shared subprocess-worker helper** `backend_nautilus/api/_subprocess_job.py`
  factoring the hardened job-store + async watcher + pruning + results-root
  path-scoping used by Familia A, so the two new routers do not re-derive
  (and re-drift) the security lessons of JD rounds 1-3.
- **Router registration** in `backend/main.py` alongside the Familia A router
  (`~line 1592`), with the same import-guard shape.
- **Three frontend components** under `frontend/src/components/robustness/`
  (`.tsx` + co-located `.test.jsx`): `WfoFoldsTable`, `SensitivityHeatmap`,
  `ScenarioStressTable`.
- **`RobustnessPanel.tsx` tab switch** (Familia A | WFO | Scenarios), each tab
  with its own launch form + poll loop mirroring the existing Familia A fetch
  code. The existing Familia A tab keeps its current behavior byte-for-byte.
- **`robustnessVerdict.js` extension**: add an `INCONCLUSIVE` mapping to
  `VERDICT_COLORS` for the scenario `promotion_gate`.

### Out of Scope

- Any new robustness metric, gate math, or contract field — the reports are
  consumed as-is.
- **Server-side promotion enforcement.** `promotion_gate` is surfaced as a
  read-only pre-paper ADVISORY (Step 2c is documented as advisory, NOT
  server-enforced). No endpoint blocks paper/testnet/real on a gate value.
- Refactoring the existing Familia A router onto the new shared helper
  (deferred; the helper is adopted by the two new routers only).
- 2D param-interaction heatmaps — the sensitivity view is a 1D per-param
  stability grid (PLAN §7 intent), not a what-if cross-product.
- Cribado cache anywhere in the WFO/Scenario feed (see Inviolable constraints).

## Capabilities

### New Capabilities

- `robustness-wfo-scenario-ui`: contract for the WFO + Scenario HTTP feed
  (endpoint shapes, subprocess-worker semantics, results-root scoping, and the
  **fidelity guarantee** that these runs use `nautilus_trade_fill` and NEVER
  Cribado cache), plus the UI-surfacing rules for the WFO folds table, the
  client-side param-sensitivity heatmap, the scenario stress table, and the
  advisory-only `promotion_gate` badge.

### Modified Capabilities

- None. The Familia A capability (`robustness-analysis`) is untouched; this is
  an additive sibling feed.

## Approach

Two new routers, each a thin wrapper over its existing CLI script, built on one
shared subprocess-worker helper so the job-store hardening is written once. The
endpoints add ZERO execution flags of their own beyond what the CLI already
requires — critically, no cache flag exists to add, and the CLI scripts already
hard-reject Cribado (verified in JD round 3 F1). The frontend gains a tab switch;
each new tab is a copy of the Familia A launch-form + poll state-machine
retargeted at its endpoint group, and three pure presentational components that
null-safely render the report contracts. The `promotion_gate` is rendered as a
labeled advisory badge with an interpretation line — never as a control that
gates promotion.

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend_nautilus/api/_subprocess_job.py` | New | Shared job-store + watcher + pruning + results-root scoping helper |
| `backend_nautilus/api/wfo_routes.py` | New | WFO run/status/result endpoints over `run_wfo_nautilus.py` |
| `backend_nautilus/api/scenarios_routes.py` | New | Scenario run/status/result endpoints over `run_scenarios_nautilus.py` |
| `backend/main.py` | Modified | Register both new routers (import-guard + `include_router`, ~line 1592) |
| `backend_nautilus/tests/test_wfo_routes.py` | New | Endpoint contract + no-cache-flag fidelity test |
| `backend_nautilus/tests/test_scenarios_routes.py` | New | Endpoint contract + no-cache-flag fidelity test |
| `frontend/src/utils/robustnessVerdict.js` | Modified | Add `INCONCLUSIVE` to `VERDICT_COLORS` |
| `frontend/src/components/robustness/WfoFoldsTable.tsx` (+ `.test.jsx`) | New | Folds table + report-level verdict/summary |
| `frontend/src/components/robustness/SensitivityHeatmap.tsx` (+ `.test.jsx`) | New | Client-side per-param stability grid from `candidate_params` |
| `frontend/src/components/robustness/ScenarioStressTable.tsx` (+ `.test.jsx`) | New | Scenario stress table + advisory `promotion_gate` badge |
| `frontend/src/components/robustness/RobustnessPanel.tsx` | Modified | Tab switch; two new launch-form + poll loops; Familia A untouched |
| `frontend/src/components/robustness/RobustnessPanel.test.jsx` | Modified | Tab-switch coverage; Familia A behavior regression |

**Inviolable constraints (cite CLAUDE.md "Fidelity Backtester ↔ Live/Paper/Real"):**
WFO and Scenario runs are strategy-validation feeds — their PnL MUST come from a
fresh **Replay Nautilus** (`nautilus_trade_fill`, `SimulatedExchange` fills),
NEVER from the **Cribado (cache)** which is approximate by design ("Cribado NUNCA
para PnL/WR"). The new endpoints MUST NOT introduce any cache flag; the CLI
scripts already reject `--use-nautilus-cache`. Number format stays European
(`1.234,56`); null/NaN renders `—`, never `"null"`. Conventional commits, no
Co-Authored-By. `npm run typecheck` is a hard gate (Vitest passes even when TS
does not compile — known project gotcha).

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| A cache flag silently leaks into the WFO/Scenario feed, breaking fidelity | Low | No cache flag exists on these endpoints by construction; CLI rejects it; explicit spec requirement + test asserting the built cmd carries no cache flag |
| Job-store hardening (TOCTOU, task GC, pruning, path-scoping) re-drifts across three copies | Med | Single shared `_subprocess_job.py`; the two new routers reuse it verbatim instead of hand-copying |
| `promotion_gate` misread as a hard promotion control | Med | Rendered as labeled ADVISORY badge + interpretation line; design.md locks the deliberate no-server-block decision; matches documented Step 2c stance |
| Fixed-param WFO runs yield empty `candidate_params` → heatmap renders garbage | Med | Honest empty-state ("no param search — fixed params") required by spec + test |
| Timeframe-color misuse on folds/scenarios (style-guide reserves TF colors) | Low | Decision locked: use verdict/neutral palette only; folds/scenarios are not TF-grouped |
| Diff exceeds 400 lines (feed + 3 components + tests) | High | Single merge requested; forecast flags full 4R review; work-unit table plans one change |

## Rollback Plan

Fully additive and revertible. `git revert` drops the two routers, the shared
helper, the three components, the tab switch, and the `INCONCLUSIVE` color — the
Familia A tab and its endpoints are untouched, so revert leaves the prior UI and
API exactly as before. No data migration, no contract change, no cache rebuild
(no indicator code is touched). The CLI scripts continue to work standalone.

## Success Criteria

- [ ] `POST/GET /api/robustness/wfo/*` and `/scenarios/*` return the same job
      lifecycle shape as Familia A (`{job_id, status}` → poll → parsed report).
- [ ] The built subprocess cmd for both feeds contains NO cache flag; a test
      asserts `--use-nautilus-cache` is never present (fidelity guard).
- [ ] `WfoFoldsTable` renders folds + report-level verdict + median_decay /
      oos_profitable_count summary, all null-safe, European numbers.
- [ ] `SensitivityHeatmap` renders a 1D per-param stability grid from
      `candidate_params`, with an honest empty-state on fixed-param runs.
- [ ] `ScenarioStressTable` renders per-scenario rows + an advisory
      `promotion_gate` badge (ROBUST/CAUTION/REJECT/INCONCLUSIVE) with an
      interpretation line and NO promotion-blocking behavior.
- [ ] `RobustnessPanel` tab switch works; the Familia A tab behavior is
      unchanged (regression test green).
- [ ] `cd frontend && npm test` green AND `npm run typecheck` clean AND backend
      pytest for the two new route tests green.
