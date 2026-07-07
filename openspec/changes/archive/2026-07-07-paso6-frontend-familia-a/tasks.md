# Tasks: Paso 6 Frontend — Familia A Robustness UI

Source: `spec.md` (8 requirements) + `design.md` (component tree, state machine, verdict fn, chart composition).
All work is frontend-only (`frontend/src/`). No backend changes, no pytest. Test command: `cd frontend && npm test`.

Conventions confirmed by source read before writing tasks:
- `frontend/src/utils/formatNumber.js` exports `formatNumber`, `formatPrice`, `formatPnl`, `formatPct`, `formatTimestamp`, `formatDuration`.
- `frontend/src/components/generator/CachePanel.tsx` + colocated `CachePanel.test.jsx` are the canonical launch→poll pattern (`useState`/`useEffect`/`useRef` for the poll timer, `API_BASE = ''`, fetch mock via `_mockFetch(routes)` keyed by URL substring).
- `frontend/src/pages/NautilusPage.tsx` is the canonical thin-wrapper + class-based error boundary pattern.
- `frontend/src/components/generator/EquityCurveChart.tsx` is the canonical Recharts composition (`ResponsiveContainer` > chart > `CartesianGrid`/`XAxis`/`YAxis`/`Tooltip`/`ReferenceLine`, `CustomTooltip` component, es-AR tick formatting).
- `frontend/src/App.tsx` registers routes as flat `<Route path="..." element={<Page/>} />` inside `<Routes>`; `frontend/src/components/Header.tsx` registers nav links as `<NavLink to="..." style={({isActive}) => ({...})}>LABEL</NavLink>` (see NAUTILUS/LIVE examples, lines ~171-219).

---

## Task Group 1 — `robustnessVerdict.js` (pure verdict function, foundation)

**Satisfies:** Requirement 4 (VerdictBadge thresholds), spec boundary case (dsr==0.6/pbo==0.5 → REJECT).
**Depends on:** nothing (pure JS, first task).
**Parallelizable with:** none (everything downstream imports this).

Files:
- CREATE `frontend/src/utils/robustnessVerdict.js`
- CREATE `frontend/src/utils/robustnessVerdict.test.js`

Sub-tasks:
- [ ] Export `DSR_MIN = 0.6` and `PBO_MAX = 0.5` as named constants (single source of truth — no magic numbers duplicated in VerdictBadge or elsewhere).
- [ ] Export `verdict(dsr, pbo)` returning one of `'ROBUST' | 'CAUTION' | 'REJECT'`:
  - `dsr == null || pbo == null || Number.isNaN(dsr) || Number.isNaN(pbo)` → `'REJECT'` (degenerate).
  - `dsrOk = dsr > DSR_MIN`, `pboOk = pbo < PBO_MAX`.
  - both ok → `'ROBUST'`; neither ok → `'REJECT'`; exactly one ok → `'CAUTION'`.
- [ ] Export a `VERDICT_COLORS` map: `ROBUST: { bg: '#16a34a', fg: '#34d399' }`, `CAUTION: { bg: '#fbbf24', fg: '#fbbf24' }`, `REJECT: { bg: '#dc2626', fg: '#f87171' }` (exact design.md hex values — no ad-hoc colors in VerdictBadge).

Tests (Vitest, `robustnessVerdict.test.js`):
- [ ] `verdict(0.6, 0.4)` → `'REJECT'` (dsr boundary — NOT strictly greater than 0.6).
- [ ] `verdict(0.7, 0.5)` → `'REJECT'` (pbo boundary — NOT strictly less than 0.5).
- [ ] `verdict(0.6, 0.5)` → `'REJECT'` (both boundaries simultaneously, the spec's fixed test case).
- [ ] `verdict(0.7, 0.4)` → `'ROBUST'`.
- [ ] `verdict(0.7, 0.6)` → `'CAUTION'` (only dsr ok).
- [ ] `verdict(0.5, 0.4)` → `'CAUTION'` (only pbo ok).
- [ ] `verdict(null, 0.4)` → `'REJECT'`; `verdict(0.7, null)` → `'REJECT'`; `verdict(NaN, 0.4)` → `'REJECT'`.

Acceptance: all 8+ test cases pass; `DSR_MIN`/`PBO_MAX`/`VERDICT_COLORS` are the ONLY place these numbers/colors are defined (grep confirms no duplicate literals in components created in later groups).

---

## Task Group 2 — `VerdictBadge.tsx`

**Satisfies:** Requirement 4 (VerdictBadge — client-side verdict, always-visible disclaimer).
**Depends on:** Task Group 1 (`robustnessVerdict.js`).
**Parallelizable with:** Task Group 3 (OverfitStatsCard) — different files, no shared state.

Files:
- CREATE `frontend/src/components/robustness/VerdictBadge.tsx`
- CREATE `frontend/src/components/robustness/VerdictBadge.test.jsx`

Sub-tasks:
- [ ] Props: `{ dsr: number|null, pbo: number|null }`.
- [ ] Compute `label = verdict(dsr, pbo)` via imported `verdict()` from `robustnessVerdict.js` — do NOT reimplement the threshold logic locally.
- [ ] Render badge with background/color from `VERDICT_COLORS[label]`, text = `label` (`ROBUST`/`CAUTION`/`REJECT`).
- [ ] Render a disclaimer line ALWAYS in the DOM (not `title=` attribute, not tooltip-only) — exact text must contain "client-side" (e.g. "client-side estimate, not a backend promotion gate").

Tests (`VerdictBadge.test.jsx`, mirror CachePanel.test.jsx render/query style):
- [ ] `dsr=0.7, pbo=0.4` → renders `ROBUST` badge with green tokens.
- [ ] `dsr=0.5, pbo=0.4` → renders `CAUTION`.
- [ ] `dsr=0.6, pbo=0.5` → renders `REJECT` (boundary case).
- [ ] `dsr=null, pbo=0.4` → renders `REJECT`.
- [ ] Disclaimer text is present in the DOM via `screen.getByText(/client-side/i)` in every case above (not conditionally hidden).

Acceptance: 5 tests pass; disclaimer assertion is NOT skipped in any test case; no hardcoded 0.6/0.5 literals in this file (imported from robustnessVerdict.js only).

---

## Task Group 3 — `OverfitStatsCard.tsx`

**Satisfies:** Requirement 3 (OverfitStatsCard — dsr/psr_benchmark/pbo/pbo_status/pbo_n_splits/sharpe/skew/kurtosis/n_trials + plain-language interpretation, null-safe).
**Depends on:** `formatNumber.js`/`formatPct` (exists, reused as-is).
**Parallelizable with:** Task Group 2, Task Group 4.

Files:
- CREATE `frontend/src/components/robustness/OverfitStatsCard.tsx`
- CREATE `frontend/src/components/robustness/OverfitStatsCard.test.jsx`

Sub-tasks:
- [ ] Props: `{ overfitStats }` matching the `overfit_stats` block from `RobustnessReport` (`n_trials, sharpe, skew, kurtosis, dsr, psr_benchmark, pbo, pbo_status, pbo_n_splits`).
- [ ] Render `n_trials`, `sharpe`, `skew`, `kurtosis` via `formatNumber` (NO ad-hoc `.toFixed()`/`.toLocaleString()`).
- [ ] Render `dsr` + interpretation: `dsr > 0.6` → "likely genuine"; `dsr <= 0.6` (non-null) → "weak after deflation"; `dsr == null` → "not computable (n_trials < 3)" — must NOT render the literal string `null`/`undefined` anywhere.
- [ ] Render `pbo` + `psr_benchmark` via `formatPct`/`formatNumber`; interpretation: `pbo_status === 'insufficient_data'` → "not enough splits" (do not read pbo value in this branch); else `pbo < 0.5` → "low overfit probability"; `pbo >= 0.5` → "high overfit probability".
- [ ] Render `pbo_n_splits` as plain count.

Tests (`OverfitStatsCard.test.jsx`):
- [ ] Full populated `overfit_stats` → all fields render with formatted values (assert formatted strings, e.g. es-AR decimal comma, not raw floats).
- [ ] `dsr: null` (n_trials < 3 case) → renders "not computable" text, no literal "null"/"undefined" in DOM (`expect(container.textContent).not.toMatch(/null|undefined/i)`).
- [ ] `pbo_status: 'insufficient_data'` → renders "not enough splits" text, does not throw when `pbo` is also null.
- [ ] `dsr <= 0.6` non-null → renders "weak after deflation".

Acceptance: 4+ tests pass; no `null`/`undefined` string leakage in any rendered branch; all numeric output goes through `formatNumber`/`formatPct` (verified by test assertions on comma-decimal format).

---

## Task Group 4 — `MonteCarloFanChart.tsx`

**Satisfies:** Requirement 5 (CI-band from scalars + observed marker, honest "null distribution" labeling, MUST NOT imply per-path fan).
**Depends on:** Recharts (already a project dep, used by `EquityCurveChart.tsx`).
**Parallelizable with:** Task Group 2, Task Group 3.

Files:
- CREATE `frontend/src/components/robustness/MonteCarloFanChart.tsx`
- CREATE `frontend/src/components/robustness/MonteCarloFanChart.test.jsx`

Sub-tasks:
- [ ] Props: `{ montecarlo }` matching `{ null_sharpe_mean, null_sharpe_std, observed_sharpe, percentile_rank, p_value, maxdd_p95, maxdd_p99 }`.
- [ ] Compose with Recharts `ComposedChart`/`ResponsiveContainer` mirroring `EquityCurveChart.tsx` idioms (`CartesianGrid`, `XAxis`/`YAxis`, `CustomTooltip`, es-AR tick formatting via `formatNumber`).
- [ ] Render a CI band as an `Area` (or two `ReferenceArea`/lines) spanning `[null_sharpe_mean - null_sharpe_std, null_sharpe_mean + null_sharpe_std]`.
- [ ] Render `observed_sharpe` as a `ReferenceLine` labeled "OBSERVED".
- [ ] Render a footer/caption row with `percentile_rank`, `p_value`, `maxdd_p95`, `maxdd_p99` (via `formatNumber`/`formatPct`).
- [ ] Render an ALWAYS-VISIBLE caption containing the phrase "null distribution" or "null-distribution summary" — and explicitly must NOT use the words "equity path" or "fan of trajectories" anywhere in this component's static strings (verify by reading the file post-write, not just testing).
- [ ] Handle missing/null `montecarlo` gracefully (empty-state message, no crash) — same defensive pattern as `EquityCurveChart`'s `if (!curve...)` guard.

Tests (`MonteCarloFanChart.test.jsx`):
- [ ] Renders with a full `montecarlo` payload → caption text matches `/null distribution/i`.
- [ ] Renders `percentile_rank`/`p_value` formatted values in the DOM.
- [ ] Renders "OBSERVED" reference label.
- [ ] Empty/null `montecarlo` prop → renders empty-state, no throw.
- [ ] Static-string check: `expect(component source or rendered text).not.toMatch(/equity path|fan of trajector/i)` (grep-based or DOM-based assertion).

Acceptance: 5 tests pass; the forbidden phrases are verifiably absent (not just untested).

---

## Task Group 5 — `RobustnessPanel.tsx` (launch → poll state machine, largest task)

**Satisfies:** Requirements 1, 2 (launch form + polling state machine incl. 404-after-restart), composes Groups 2-4.
**Depends on:** Task Groups 1-4 (imports `VerdictBadge`, `OverfitStatsCard`, `MonteCarloFanChart`).
**Parallelizable with:** none (sequential — depends on all leaves).

Files:
- CREATE `frontend/src/components/robustness/RobustnessPanel.tsx`
- CREATE `frontend/src/components/robustness/RobustnessPanel.test.jsx`

Sub-tasks:
- [x] State: `sourceDir`, `nTrials`, `seed`, `nResamples`, `nPermutations`, `capital` (form inputs) + `job` (`{job_id, status}`) + `result` (RobustnessReport) + `error` + `busy`, mirroring `CachePanel`'s `useState`/`useRef` shape.
- [x] `API_BASE = ''` constant, identical convention to `CachePanel.tsx`.
- [x] Client-side validation before POST: `source_dir` non-empty AND `n_trials` present/numeric — inline form error if missing (do not rely on backend 422 alone, though 422 must still be surfaced if it happens).
- [x] `handleLaunch()`: `POST /api/robustness/run` with JSON body `{source_dir, n_trials, seed?, n_resamples?, n_permutations?, capital?}`; on non-2xx, parse `detail` from body and surface as form/banner error (422 → inline; other → banner), mirroring `CachePanel.handleBuild` error handling.
- [x] Poll effect: on `job.job_id` present and `status === 'running'`, `setInterval(2000, ...)` calling `GET /api/robustness/status/{job_id}`; on `status: 'done'` → stop polling, fetch `GET /api/robustness/result/{job_id}` → set `result`; on `status: 'error'` → stop polling, show error banner; on HTTP 404 → stop polling AND show a distinct "job expired, relaunch" message (do not conflate with generic error).
- [x] `useRef` for the interval id; `useEffect` cleanup calls `clearInterval` on unmount AND whenever polling reaches a terminal state (done/error/404) — mirror `CachePanel`'s `pollTimer.current` pattern exactly.
- [x] Compose result render: `VerdictBadge` (from `result.overfit_stats.dsr/pbo`) + `OverfitStatsCard` (`result.overfit_stats`) + `MonteCarloFanChart` (`result.montecarlo`) + a compact what-if summary (baseline vs ex-worst/ex-best/high-fee/missed from `result.whatif`, plain rows, no dedicated sub-component required per design "5th card" note — can be inline JSX block within RobustnessPanel).

Tests (`RobustnessPanel.test.jsx`, mirror `CachePanel.test.jsx` `_mockFetch`/helper style):
- [x] Submitting the form without `source_dir` → shows inline validation error, does NOT call `fetch('/api/robustness/run', ...)`.
- [x] Submitting with `source_dir` + `n_trials` → `POST /api/robustness/run` body contains both fields (assert via `JSON.parse(init.body)`).
- [x] `status: running` → poll → `status: done` → fetches `/result/{id}` → renders `VerdictBadge`/`OverfitStatsCard` (implemented via a `setInterval`-spy that captures the poll callback, filtered by the 2000ms delay to avoid `waitFor`'s own internal `setInterval` clobbering the capture — see NautilusPanel.test.jsx precedent; `vi.useFakeTimers()` was rejected as it breaks `waitFor`/`findByText`).
- [x] `status: running` → poll → `status: error` → renders error banner, stops polling (assert no further status fetch after another `advanceTimersByTime`).
- [x] `status` poll returns HTTP 404 → renders "job expired, relaunch" message, stops polling.
- [x] 422 response from `/run` → renders `detail` from body as inline form error.
- [x] Unmount while polling → `clearInterval` called (assert via spy on `global.clearInterval` or by asserting no fetch calls occur after unmount + timer advance).

Acceptance: 7 tests pass; no interval leak after unmount or after any terminal state (spot-checked via fake timers + fetch call count). DONE — 20/20 tests green in `frontend/src/components/robustness/`.

---

## Task Group 6 — `RobustnessPage.tsx` + route + nav wiring

**Satisfies:** Requirement 6 (RobustnessPage + route registration).
**Depends on:** Task Group 5 (`RobustnessPanel`).
**Parallelizable with:** none (last integration step before smoke).

Files:
- CREATE `frontend/src/pages/RobustnessPage.tsx`
- MODIFY `frontend/src/App.tsx` (import + `<Route path="/robustness" element={<RobustnessPage />} />`)
- MODIFY `frontend/src/components/Header.tsx` (add `<NavLink to="/robustness">ROBUSTNESS</NavLink>` following the exact `NAUTILUS`/`LIVE` NavLink pattern, lines ~171-219, so the page is reachable from the UI)

Sub-tasks:
- [x] `RobustnessPage.tsx`: copy `NautilusPage.tsx`'s class-based `ErrorBoundary` + thin functional wrapper pattern exactly (rename to `RobustnessErrorBoundary`, wraps `<RobustnessPanel />`, same outer layout div `{height:'100%', overflowY:'auto', padding:'8px', display:'flex', flexDirection:'column', gap:'8px'}`).
- [x] `App.tsx`: add `import RobustnessPage from './pages/RobustnessPage'` and one `<Route path="/robustness" element={<RobustnessPage />} />` inside the existing `<Routes>` block, following the flat pattern of the other 6 routes.
- [x] `Header.tsx`: add one `NavLink` entry (copy the NAUTILUS block's inline `style={({isActive}) => ({...})}` shape verbatim, swap color token and label to `ROBUSTNESS`, `to="/robustness"`).

Tests: none required for this group in isolation (covered by Task Group 7 smoke test) — no `Header.test.jsx`/`App.test.jsx` exists in this codebase, so no nav-link list to update.

Acceptance: `/robustness` route renders `RobustnessPage` → `RobustnessPanel` without crash; nav link visible and highlights when active. DONE — verified via `RobustnessPage.test.jsx` smoke test (Group 7) rendering the full page and driving launch->done.

---

## Task Group 7 — Integration / smoke pass

**Satisfies:** Requirement 7 (conventions — no ad-hoc formatting, style guide tokens), Requirement 8 (testability — full suite green, no backend calls in tests).
**Depends on:** Task Groups 1-6 (all files must exist).
**Parallelizable with:** none (final gate).

Sub-tasks:
- [x] Run `cd frontend && npm test` — full suite green, including all new `*.test.jsx`/`*.test.js` files from Groups 1-5, and no regression in pre-existing tests (e.g. `CachePanel.test.jsx`). Result: 357/357 passed (53 test files).
- [x] Grep all 4 new components + `robustnessVerdict.js` for `toFixed(` / `toLocaleString(` — must find ZERO occurrences outside `formatNumber.js` itself (Requirement 7 conformance). Result: zero occurrences.
- [x] Grep `MonteCarloFanChart.tsx` for forbidden phrases `equity path`/`fan of trajector` — must find ZERO occurrences (Requirement 5 hard constraint). Result: zero occurrences.
- [x] Confirm no test file makes a real network call (all `global.fetch` assignments are mocked per-test, mirroring `CachePanel.test.jsx`'s `beforeEach`/`afterEach` reset pattern). Confirmed by code review of all robustness test files.
- [ ] Manual/visual: `npm run dev`, navigate to `/robustness`, confirm dark-theme tokens match `FRONTEND_STYLE_GUIDE.md` (no unstyled/white-background flashes). NOT performed by this automated agent — recommend a manual pass before merge.

Acceptance: `npm test` exits 0 (357/357 green); both grep checks return empty. Manual visual navigation check still pending (see sub-task above).

---

## Review Workload Forecast

- **Estimated LOC**: ~950-1200 changed lines total — `robustnessVerdict.js` (~40) + `VerdictBadge.tsx` (~50) + `OverfitStatsCard.tsx` (~90) + `MonteCarloFanChart.tsx` (~140) + `RobustnessPanel.tsx` (~280) + `RobustnessPage.tsx` (~55) + `App.tsx`/`Header.tsx` diffs (~15) + 6 test files (~450-550 combined, tests are typically ≥ component LOC in this codebase per `CachePanel.test.jsx` precedent at 341 lines vs 380-line component).
- **Chained-PR recommendation**: No. Single PR is appropriate — frontend-only, one cohesive feature slice, no backend touch, follows an established local pattern (CachePanel) with low architectural risk. Splitting would fragment a single reviewable unit (leaves + composer + page are tightly coupled by the same data contract).
- **400-line budget risk**: High if measured as raw diff (~950-1200 > 400), but this is a **single self-contained feature addition with zero backend risk and zero cross-cutting changes** — the 400-line soft budget is a proxy for review complexity, not raw size, and every file here is either a small pure leaf (easy to review in isolation) or closely mirrors an existing reviewed pattern (CachePanel/EquityCurveChart/NautilusPage). Recommend `size:exception` rather than chaining, per `ask-on-risk` default — orchestrator should confirm with the user.
- **Decision needed before apply**: Yes — orchestrator must apply the cached `delivery_strategy` (ask-on-risk / auto-chain / single-pr / exception-ok) given the LOC estimate exceeds 400.

---

## Task Order Summary

1. Task Group 1 — `robustnessVerdict.js` (foundation, blocks everything).
2. Task Group 2 + Task Group 3 + Task Group 4 — parallelizable leaves (VerdictBadge, OverfitStatsCard, MonteCarloFanChart), each only depends on Group 1 (or nothing, for Group 3/4).
3. Task Group 5 — `RobustnessPanel` (sequential, depends on 1-4).
4. Task Group 6 — `RobustnessPage` + route + nav (sequential, depends on 5).
5. Task Group 7 — integration/smoke (sequential, depends on all).
