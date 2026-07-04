# Proposal — Paso 6 Frontend (Familia A robustness UI)

Change: `paso6-frontend-familia-a`
Project: rtb-flow-v1.0
Artifact store: hybrid (this file + engram `sdd/paso6-frontend-familia-a/proposal`)
Status: proposed

---

## 1. Problem & product value

Paso 6 Familia A (bootstrap / Monte-Carlo / DSR / PBO / what-if) is fully
implemented in the backend and already reachable over HTTP through
`backend_nautilus/api/robustness_routes.py` (POST `/api/robustness/run`,
GET `/status/{id}`, GET `/result/{id}`). Today the ONLY way to read the output
is opening the raw `robustness.json` — a dense dataclass with four nested blocks
(`bootstrap`, `montecarlo`, `overfit_stats`, `whatif`) and no verdict.

That raw JSON is not a decision surface. When Ramiro screens a strategy for
promotion (backtest -> screening -> paper), he has to eyeball scalar fields and
mentally apply thresholds. This is slow, error-prone, and does not scale to
comparing candidates.

**Product value:** turn that JSON into a glanceable decision surface —
a launch form, a live job status, a client-side verdict badge, DSR/PBO/PSR stat
cards with plain-language interpretation, and a distribution (CI-band) chart for
the Monte-Carlo null. The human decides promotion in seconds instead of parsing
numbers. We deliver this by REUSING the existing launch->poll pattern
(`CachePanel.tsx`) and the existing themed dashboard — zero backend change.

**Why now:** the backend (A1-A8) is merged to master and the API is live but has
no consumer. This is the missing front half of an already-paid-for capability.

## 2. Scope (in-scope)

All frontend-only, consuming the EXISTING robustness API:

- **RobustnessPanel** — launch form (`source_dir`, required `n_trials`, optional
  `seed` / `n_resamples` / `n_permutations` / `capital`) + launch->poll->render
  lifecycle. POST `/run` -> poll `/status/{id}` (~2s while running) -> GET
  `/result/{id}` -> render. Mirrors the `CachePanel.tsx` job pattern
  (`useState` + `useEffect` + `useRef` interval cleanup). Handles the 422
  `n_trials`-required honesty guard and the 400 `source_dir` validation.
- **OverfitStatsCard** — renders `overfit_stats`: DSR (0..1 probability, `null`
  if `n_trials<3`), PSR benchmark, PBO (with `pbo_status`
  `computed | insufficient_data`), plus `sharpe / skew / kurtosis / n_trials`,
  each with a short plain-language interpretation line.
- **VerdictBadge** — CLIENT-SIDE heuristic ROBUST / CAUTION / REJECT computed
  from the report against reference thresholds (DSR>0.6, PBO<0.5). CLEARLY
  LABELED in-UI as a UI-side heuristic (tooltip/footnote) because
  `RobustnessReport` has no `verdict`/`promotion_gate` field. Documented so it
  cannot silently diverge from a future backend verdict.
- **MonteCarloFanChart** — a CI-BAND / distribution chart (Recharts), NOT a
  per-path fan. The `montecarlo` block is SCALARS only
  (`null_sharpe_mean/std`, `observed_sharpe`, `percentile_rank`, `p_value`,
  `maxdd_p95/p99`) — there are no per-permutation equity arrays. Renders the null
  Sharpe band (mean +/- std), the observed Sharpe marker, and surfaces
  `p_value` + `percentile_rank`.
- **RobustnessPage + route** — new thin page wrapper with an error boundary,
  mirroring `NautilusPage.tsx`, wired into `App.tsx` flat routes.
- **Vitest tests** for each component, colocated `*.test.jsx`, mirroring
  `CachePanel.test.jsx` (fetch-mock: launch -> poll -> result; empty/loading/
  error states; verdict thresholds; number formatting).

## 3. Non-goals (explicit)

- **WfoFoldsTable + ScenarioStressTable** — WFO (`run_wfo_nautilus.py`) and
  scenarios (`run_scenarios_nautilus.py`) are CLI-ONLY; no `/api/wfo/*` or
  `/api/scenarios/*` routes exist. These panels need new backend routes first —
  DEFERRED to a scoped follow-up change.
- **SensitivityHeatmap** — no backend stability grid exists (`candidate_params`
  is raw trial data, not an aggregated grid). Not backed — DEFERRED.
- **NO backend changes of any kind** in this change — no new routes, no new
  `promotion_gate`/`verdict` field on `RobustnessReport`, no worker changes.
- **NO WFO/scenarios API routes** this round.

## 4. Conventions (first-class, non-negotiable)

- **es-AR number formatting** — reuse `frontend/src/utils/formatNumber.js`
  (`formatNumber`, `formatPnl`, `formatPct`, `formatPrice`). MANDATORY; no ad-hoc
  `toLocaleString` or `toFixed` in these components.
- **Dark trading theme** — follow `docs/FRONTEND_STYLE_GUIDE.md`; match the
  inline-style token palette already used in `CachePanel.tsx`.
- **Launch->poll pattern** — copy the `CachePanel.tsx` lifecycle (fetch POST job,
  `setInterval`/`useRef` at ~2s while running, cleanup on unmount/terminal).
- **Colocated Vitest tests** with fetch-mock — mirror `CachePanel.test.jsx`.
  Tests are Vitest (`cd frontend && npm test`), NOT pytest.
- **Stale / disconnected states** — degrade gracefully (reduced opacity / clear
  error banner) per project frontend rules; surface the 422/400/500 API errors
  and the `error`/`returncode` job fields instead of failing silently.
- **Consistency > novelty** — this extends an existing themed dashboard; reuse
  `EquityCurveChart.tsx`'s Recharts idioms where they fit.

## 5. Success criteria (measurable)

1. RobustnessPanel POSTs `/api/robustness/run` with a required `n_trials`, polls
   `/status/{id}`, and renders the `/result/{id}` report on `done`; surfaces
   `error` on failure and the 422 when `n_trials` is missing.
2. OverfitStatsCard shows DSR / PBO / PSR (plus sharpe/skew/kurtosis/n_trials)
   with interpretation text, correctly handling `null` DSR (`n<3`) and
   `pbo_status = insufficient_data`.
3. VerdictBadge shows a CLEARLY-LABELED client-side ROBUST/CAUTION/REJECT derived
   from DSR>0.6 / PBO<0.5, with a visible "UI-side heuristic" disclaimer.
4. MonteCarloFanChart renders the CI band (null mean +/- std) with the observed
   marker and shows `p_value` + `percentile_rank`.
5. All components have GREEN Vitest tests (fetch mocked): launch/poll/result,
   loading/empty/error, verdict thresholds, number formatting.
6. es-AR number format throughout (via `formatNumber.js`).
7. NO backend change — diff is confined to `frontend/`.

## 6. Approach & rationale

Slice the delivery as a single frontend-only PR that adds five components + a
page + route, all behind the existing API. Rationale: the exploration confirmed
Familia A is the ONLY robustness surface reachable today without new backend
work; WFO/scenarios/sensitivity all require backend routes or aggregation that do
not exist yet. Building the reachable slice now delivers real promotion-decision
value with a bounded, low-risk, frontend-only diff, and establishes the panel
conventions the deferred panels will reuse once their routes land.

The one semantic risk — the missing backend verdict — is handled by an
explicitly-labeled client-side heuristic rather than a silent backend field, so
the UI never pretends to speak for a backend decision it does not have.

## 7. Risks & open questions

- **Verdict drift:** the client-side ROBUST/CAUTION/REJECT thresholds
  (DSR>0.6, PBO<0.5) are a UI heuristic. If a backend `promotion_gate` is added
  later, the two must be reconciled. Mitigation: label + document the heuristic;
  keep thresholds in one constant.
- **Monte-Carlo chart honesty:** the CI-band must not read as a per-path fan
  (the data is scalar). Mitigation: label the axis/legend as a null-distribution
  band, not equity paths.
- **`source_dir` UX:** the run needs an absolute results dir path; there is no
  browse/pick affordance in scope (free-text input). Acceptable for Ramiro's
  solo workflow; note as a possible follow-up.
- **Job store is in-memory** (max 30 jobs, lost on backend restart) — the UI must
  tolerate a 404 on `/status` after a restart.

## Proposal question round (async — no live channel in this executor)

Locked decisions came from the task brief; these are the only product questions
that could still refine the proposal. Assumptions in brackets are what the
proposal currently commits to — flag any to change:

1. Verdict thresholds — keep DSR>0.6 / PBO<0.5 as the ROBUST cutoffs, and what
   defines CAUTION vs REJECT? [Assumption: ROBUST = DSR>0.6 AND PBO<0.5;
   REJECT = DSR<=0.6 AND PBO>=0.5; CAUTION = mixed.]
2. Page placement — standalone `RobustnessPage` + top-level route.
   [Assumption: yes, mirroring NautilusPage; not a tab inside NautilusPage.]
3. `source_dir` entry — free-text absolute path input is acceptable for now.
   [Assumption: yes; no directory picker this round.]
4. What-if block — render it as a fifth stat card in this slice, or defer the
   what-if visualization? [Assumption: include a compact what-if summary
   (baseline vs ex-worst/ex-best/high-fee/missed) since the data is already in
   the report.]
