# Spec — Paso 6 Frontend (Familia A robustness UI)

Change: `paso6-frontend-familia-a`
Project: rtb-flow-v1.0
Artifact store: hybrid (this file + engram `sdd/paso6-frontend-familia-a/spec`)
Status: draft

This spec describes WHAT must be true after the change is applied. It does
NOT prescribe implementation details beyond what is needed to make behavior
testable and unambiguous. No backend change is in scope; the following API
contract is a READ-ONLY dependency for the frontend work.

---

## 0. API contract this spec depends on (frozen, no backend change)

`backend_nautilus/api/robustness_routes.py` (verified, not aspirational):

- `POST /api/robustness/run`
  - Body: `{source_dir: string (required), n_trials: int (required, no default), seed?: int, n_resamples?: int, n_permutations?: int, capital?: number}`
  - Missing `n_trials` → HTTP 422 (pydantic validation, before the route body runs).
  - Empty/missing `source_dir` → HTTP 400 `"source_dir must not be empty"`.
  - Non-existent `source_dir` → HTTP 400 `"source_dir '<path>' does not exist"`.
  - Success → `{job_id: string, status: "running"}`.
- `GET /api/robustness/status/{job_id}`
  - `{job_id, status: "running" | "done" | "error", returncode?: int, error?: string}`.
  - Unknown `job_id` → HTTP 404 (job store is in-memory, max 30 jobs, lost on backend restart).
- `GET /api/robustness/result/{job_id}`
  - Returns parsed `robustness.json` (shape: `RobustnessReport`, see below) when `status == "done"`.
  - HTTP 404 if job unknown, still running, or errored without ever producing output.

`RobustnessReport` shape (from `backend_nautilus/analysis/contracts.py`, exact field names):

```
RobustnessReport:
  schema_version: string        # "familia_a/1"
  seed: int
  generated_at: string           # ISO8601, metadata only
  run: RunIdentity
  bootstrap: BootstrapBlock
    n_resamples, pnl_ci_low, pnl_ci_high, maxdd_ci_low, maxdd_ci_high,
    pnl_median, sharpe_ci_low, sharpe_ci_high
  montecarlo: MonteCarloBlock
    n_permutations, method, null_sharpe_mean, null_sharpe_std,
    observed_sharpe, percentile_rank (0..100), p_value, maxdd_p95, maxdd_p99
  overfit_stats: OverfitStats
    n_trials (echoed input), sharpe, skew, kurtosis,
    dsr: float|null (null if n_trials<3), psr_benchmark: float|null,
    pbo: float|null, pbo_status: "computed"|"insufficient_data",
    pbo_n_splits: int|null
  whatif: WhatIfBlock
    baseline_pnl_net, ex_worst_trade_pnl, ex_best_trade_pnl,
    ex_top3_winners_pnl, high_fee_pnl, high_fee_multiplier,
    missed_signal_pnl, missed_fraction
```

There is NO `verdict` or `promotion_gate` field on `RobustnessReport`. `montecarlo`
has NO per-permutation equity arrays — only the scalar fields listed above.

---

## 1. Requirement: Launch form (RobustnessPanel)

The system MUST provide a launch form that collects `source_dir` and `n_trials`
as required inputs, plus optional `seed`, `n_resamples`, `n_permutations`,
`capital`, and MUST reject submission client-side if `source_dir` or `n_trials`
is empty, mirroring the backend's honesty guard instead of relying on the
backend 422/400 alone.

**Scenario: submit without n_trials is blocked client-side**
- GIVEN the launch form has `source_dir` filled and `n_trials` empty
- WHEN the user clicks "Run"
- THEN no POST request is sent
- AND a validation message indicates `n_trials` is required

**Scenario: submit without source_dir is blocked client-side**
- GIVEN the launch form has `n_trials` filled and `source_dir` empty
- WHEN the user clicks "Run"
- THEN no POST request is sent
- AND a validation message indicates `source_dir` is required

**Scenario: valid submit posts to /run and starts polling**
- GIVEN `source_dir` and `n_trials` are filled (optional fields at defaults or user values)
- WHEN the user clicks "Run"
- THEN a `POST /api/robustness/run` request is sent with a body containing at least `source_dir` and `n_trials` (and any optional fields the user set)
- AND the response `job_id` is stored and status polling begins

**Scenario: backend 422 (n_trials missing, e.g. race condition) surfaces the error**
- GIVEN a `POST /api/robustness/run` response is HTTP 422
- WHEN the response is received
- THEN the panel shows an error state with the backend detail message
- AND does NOT start polling

**Scenario: backend 400 (invalid source_dir) surfaces the error**
- GIVEN a `POST /api/robustness/run` response is HTTP 400 with detail `"source_dir '<path>' does not exist"`
- WHEN the response is received
- THEN the panel shows an error state with that detail message

---

## 2. Requirement: Job polling state machine

The system MUST poll `GET /api/robustness/status/{job_id}` on an interval
(~2s, matching `CachePanel.tsx`'s cadence) after a successful launch, until
`status` is `done` or `error`, then either fetch the result or show the error,
and MUST clean up the interval on unmount or on reaching a terminal state.

**Scenario: running → done transitions to result fetch**
- GIVEN a job is polling and `GET /status/{job_id}` returns `{status: "running"}` on the first poll and `{status: "done", returncode: 0}` on a later poll
- WHEN the terminal poll resolves
- THEN polling stops
- AND `GET /api/robustness/result/{job_id}` is called
- AND the returned `RobustnessReport` is rendered

**Scenario: running → error shows the error and stops polling**
- GIVEN a job is polling and a later poll returns `{status: "error", returncode: 1, error: "Exit code 1. Last log:\n..."}`
- WHEN that poll resolves
- THEN polling stops
- AND the panel displays the `error` message
- AND `GET /result/{job_id}` is NOT called

**Scenario: status 404 after backend restart is handled gracefully**
- GIVEN a job was launched in a previous backend process lifetime and the in-memory job store has been reset
- WHEN `GET /status/{job_id}` returns HTTP 404
- THEN the panel shows a clear message (e.g. "Job not found — the backend may have restarted; please re-run.")
- AND does NOT crash or loop retrying indefinitely
- AND polling stops

**Scenario: unmount clears the polling interval**
- GIVEN a job is actively polling
- WHEN the component unmounts
- THEN no further poll requests are issued after unmount

---

## 3. Requirement: OverfitStatsCard

The system MUST render `overfit_stats` fields with a short plain-language
interpretation per metric, and MUST handle the `null`/`insufficient_data`
degenerate cases without throwing or rendering `"null"`/`"undefined"` as text.

**Scenario: DSR above threshold shows a positive interpretation**
- GIVEN `overfit_stats.dsr = 0.72`
- WHEN OverfitStatsCard renders
- THEN the DSR value is shown (es-AR formatted) with an interpretation line indicating it is distinguishable from luck (DSR>0.6 reference)

**Scenario: DSR is null (n_trials<3) shows a "not computable" state**
- GIVEN `overfit_stats.dsr = null` and `overfit_stats.n_trials = 2`
- WHEN OverfitStatsCard renders
- THEN the DSR field shows a "not enough trials" message instead of a numeric value or a blank/"null" string

**Scenario: PBO below threshold shows a low-overfit interpretation**
- GIVEN `overfit_stats.pbo = 0.31` and `overfit_stats.pbo_status = "computed"`
- WHEN OverfitStatsCard renders
- THEN the PBO value is shown with an interpretation indicating low overfit probability (PBO<0.5 reference)

**Scenario: pbo_status insufficient_data is surfaced explicitly**
- GIVEN `overfit_stats.pbo_status = "insufficient_data"` and `overfit_stats.pbo = null`
- WHEN OverfitStatsCard renders
- THEN the PBO field shows an explicit "insufficient data" label, not a numeric value

**Scenario: sharpe/skew/kurtosis/n_trials are always shown**
- GIVEN a fully populated `overfit_stats` block
- WHEN OverfitStatsCard renders
- THEN `sharpe`, `skew`, `kurtosis`, and `n_trials` are all visible, es-AR formatted where numeric

---

## 4. Requirement: VerdictBadge (client-side heuristic, clearly labeled)

The system MUST compute a client-side ROBUST/CAUTION/REJECT verdict from
`overfit_stats.dsr` and `overfit_stats.pbo` using single-source threshold
constants, and MUST visibly label the badge as a UI-side heuristic (not a
backend verdict), since `RobustnessReport` has no `verdict`/`promotion_gate`
field.

Threshold rule (single source of truth, one exported constants module/object):
- ROBUST: `dsr > 0.6 AND pbo < 0.5`
- REJECT: `dsr <= 0.6 AND pbo >= 0.5`
- CAUTION: any other combination (exactly one of the two conditions holds), OR either value is `null`/not computable

**Scenario: both thresholds pass → ROBUST**
- GIVEN `dsr = 0.75` and `pbo = 0.2`
- WHEN VerdictBadge renders
- THEN it shows "ROBUST"
- AND a visible disclaimer/tooltip identifies this as a client-side/UI-side heuristic

**Scenario: both thresholds fail → REJECT**
- GIVEN `dsr = 0.4` and `pbo = 0.8`
- WHEN VerdictBadge renders
- THEN it shows "REJECT"

**Scenario: boundary values are exclusive/inclusive per the rule**
- GIVEN `dsr = 0.6` (not `> 0.6`) and `pbo = 0.5` (not `< 0.5`)
- WHEN VerdictBadge renders
- THEN it shows "REJECT" (both conditions at the boundary fail their strict/inclusive tests per the rule above)

**Scenario: mixed result → CAUTION**
- GIVEN `dsr = 0.75` (passes) and `pbo = 0.6` (fails)
- WHEN VerdictBadge renders
- THEN it shows "CAUTION"

**Scenario: dsr is null → CAUTION, never a crash**
- GIVEN `dsr = null` (n_trials<3) and `pbo = 0.2`
- WHEN VerdictBadge renders
- THEN it shows "CAUTION" (not computable) rather than throwing or defaulting silently to ROBUST/REJECT

**Scenario: disclaimer text is always present regardless of verdict**
- GIVEN any valid `overfit_stats` input
- WHEN VerdictBadge renders
- THEN the "client-side estimate" / "UI-side heuristic" disclaimer is present in the DOM (not just in a tooltip that requires hover to exist)

---

## 5. Requirement: MonteCarloFanChart (CI-band, honest labeling)

The system MUST render the `montecarlo` block as a null-distribution CI band
(mean ± std) with the observed Sharpe marker, `p_value`, and
`percentile_rank`, and MUST NOT present it as a per-path equity fan chart,
because no per-permutation path data exists in the report.

**Scenario: renders the null Sharpe band and observed marker**
- GIVEN `montecarlo = {null_sharpe_mean: 0.5, null_sharpe_std: 0.2, observed_sharpe: 1.1, percentile_rank: 92.3, p_value: 0.02, maxdd_p95: -0.15, maxdd_p99: -0.22, n_permutations: 10000, method: "trade_order_permutation"}`
- WHEN MonteCarloFanChart renders
- THEN a band is shown spanning approximately `[mean - std, mean + std]`
- AND a distinct marker is shown at `observed_sharpe`
- AND `percentile_rank` and `p_value` are displayed as text (es-AR formatted where numeric)

**Scenario: chart is labeled as a null-distribution band, not per-path equity**
- GIVEN the chart is rendered
- WHEN inspecting its title/legend/axis labels
- THEN the labeling refers to "null distribution" / "permutation null" terminology
- AND does NOT use "equity path(s)" or "fan of trajectories" language

**Scenario: maxdd_p95/p99 are surfaced**
- GIVEN a populated `montecarlo` block
- WHEN MonteCarloFanChart renders
- THEN `maxdd_p95` and `maxdd_p99` are visible somewhere in the component (chart annotation or adjacent text)

---

## 6. Requirement: RobustnessPage + route

The system MUST provide a new `RobustnessPage` that composes RobustnessPanel
(which internally renders OverfitStatsCard, VerdictBadge, MonteCarloFanChart
once a result is available) inside an error boundary, mirroring
`NautilusPage.tsx`'s structure, and MUST register it as a route in `App.tsx`.

**Scenario: page renders without a result yet**
- GIVEN the user navigates to the Robustness route with no job launched
- WHEN RobustnessPage renders
- THEN the launch form (RobustnessPanel) is visible
- AND no stat cards/verdict/chart are rendered (no crash on absent data)

**Scenario: a runtime error in a child component is caught by the boundary**
- GIVEN a child component throws during render (e.g. malformed result payload)
- WHEN that error occurs
- THEN the error boundary displays a fallback message
- AND the rest of the app (navigation) remains usable

**Scenario: route is reachable from App.tsx**
- GIVEN the app's route table
- WHEN inspecting `App.tsx`
- THEN a route entry exists that renders `RobustnessPage`

---

## 7. Requirement: Conventions compliance

The system MUST format all numeric output using
`frontend/src/utils/formatNumber.js` (`formatNumber`/`formatPnl`/`formatPct`/
`formatPrice` as appropriate) — no ad-hoc `toLocaleString`/`toFixed` in these
components — and MUST follow the dark-trading theme token palette from
`docs/FRONTEND_STYLE_GUIDE.md`, matching `CachePanel.tsx`'s inline-style
conventions.

**Scenario: no ad-hoc number formatting in component source**
- GIVEN the source of RobustnessPanel/OverfitStatsCard/VerdictBadge/MonteCarloFanChart
- WHEN searching for `toFixed(` or `toLocaleString(` calls
- THEN none are found outside of `formatNumber.js` itself

**Scenario: numbers render in es-AR format**
- GIVEN `dsr = 0.7234`
- WHEN OverfitStatsCard renders it via `formatNumber`/equivalent
- THEN the displayed string uses comma as decimal separator per project convention

---

## 8. Requirement: Testability (Vitest, no real backend)

Each new component MUST have a colocated `*.test.jsx` file using a global
`fetch` mock (mirroring `CachePanel.test.jsx`), covering at minimum: launch
POST body shape, poll state transitions (running→done, running→error, 404),
OverfitStatsCard interpretation branches, VerdictBadge threshold boundaries,
and MonteCarloFanChart rendering of the scalar band. No test may depend on a
real running backend.

**Scenario: RobustnessPanel.test.jsx asserts POST body includes n_trials**
- GIVEN a mocked `fetch` for `POST /api/robustness/run`
- WHEN the test fills the form and submits
- THEN the assertion inspects the mocked fetch call's body and confirms `n_trials` is present and is the value entered

**Scenario: RobustnessPanel.test.jsx covers running→done→render**
- GIVEN mocked sequential responses for `/status/{id}` (running, then done) and `/result/{id}`
- WHEN the test advances fake timers past the poll interval
- THEN the test asserts the final rendered DOM includes report-derived content (e.g. a DSR value)

**Scenario: RobustnessPanel.test.jsx covers the 404 status case**
- GIVEN a mocked `/status/{id}` response of HTTP 404
- WHEN the test advances past the first poll
- THEN the test asserts the "job not found" message renders and no further fetch calls to `/status` occur after that point

**Scenario: VerdictBadge.test.jsx covers all four documented boundary cases**
- GIVEN the four cases from Requirement 4's scenarios (ROBUST, REJECT, CAUTION-mixed, CAUTION-null)
- WHEN each is rendered
- THEN the test asserts the exact verdict string shown for each case

**Scenario: OverfitStatsCard.test.jsx covers null/insufficient_data branches**
- GIVEN `dsr: null` and `pbo_status: "insufficient_data"` fixtures
- WHEN the component renders
- THEN the test asserts the "not enough trials"/"insufficient data" text appears and no numeric placeholder like `"null"` leaks into the DOM

---

## Non-goals (out of spec scope, per proposal §3)

- WfoFoldsTable, ScenarioStressTable, SensitivityHeatmap — not backed by an existing route/aggregation; deferred.
- Any backend change (new routes, new `verdict`/`promotion_gate` field, worker changes) — explicitly out of scope.
- `source_dir` directory picker UX — free-text input only, per proposal §7.
