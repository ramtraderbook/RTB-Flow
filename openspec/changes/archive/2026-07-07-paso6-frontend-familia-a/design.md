# Design: Paso 6 Frontend — Familia A Robustness UI

## Technical Approach

Frontend-only slice consuming the EXISTING `/api/robustness/*` routes. Copy the
`CachePanel.tsx` launch→poll lifecycle (fetch POST + `setInterval` + `useRef`
cleanup) and the themed inline-style palette. Five components under
`frontend/src/components/robustness/`, one thin page (`RobustnessPage`) mirroring
`NautilusPage`'s error boundary, one flat route in `App.tsx`, and a
`robustnessVerdict.js` util holding the single-source verdict thresholds. All
numbers go through `formatNumber.js` (es-AR). Zero backend change.

## Architecture Decisions

| Decision | Choice | Alternatives rejected | Rationale |
|---|---|---|---|
| Poll transport | Copy CachePanel `useEffect`+`setInterval(2s)`+`useRef` timer, cleanup on unmount/terminal | WebSocket; SWR/react-query | Backend has no WS for robustness; matches existing proven pattern; no new dep |
| API base | `const API_BASE = ''` (same origin), identical to CachePanel | env var / config module | CachePanel already resolves same-origin; consistency > novelty |
| Verdict source | Client-side pure fn in `robustnessVerdict.js`, UI-labeled "client-side estimate" | Add backend `promotion_gate` | Proposal §3 forbids backend change; `RobustnessReport` has no verdict field |
| MC chart shape | CI-band from scalars (null mean±std) + `ReferenceLine` observed marker | Per-path fan | `montecarlo` block is SCALARS only — no per-permutation arrays exist |
| What-if | Compact 5th card (baseline vs ex-worst/ex-best/high-fee/missed) | Defer | Data already in report; cheap glance value |

## Data Flow

    RobustnessPanel(form) ──POST /run──> {job_id,status:"running"}
         │  setInterval(2s)
         └──GET /status/{job_id}──> status: running|done|error|404
                 │ done → GET /result/{job_id} ──> RobustnessReport
                 ▼
         ┌─ VerdictBadge (verdict(report) → ROBUST|CAUTION|REJECT)
         ├─ OverfitStatsCard (report.overfit_stats)
         ├─ MonteCarloFanChart (report.montecarlo scalars → CI band)
         └─ WhatIf summary card (report.whatif)

## File Changes

| File | Action | Description |
|---|---|---|
| `frontend/src/components/robustness/RobustnessPanel.tsx` | Create | Launch form + launch→poll→render state machine, hosts child cards |
| `frontend/src/components/robustness/OverfitStatsCard.tsx` | Create | DSR/PBO/PSR + sharpe/skew/kurtosis/n_trials with interpretation lines |
| `frontend/src/components/robustness/VerdictBadge.tsx` | Create | Client-side verdict badge, "estimate" disclaimer |
| `frontend/src/components/robustness/MonteCarloFanChart.tsx` | Create | Recharts CI-band of null Sharpe + observed marker |
| `frontend/src/utils/robustnessVerdict.js` | Create | `verdict()` + named threshold constants (single source) |
| `frontend/src/pages/RobustnessPage.tsx` | Create | Thin wrapper + error boundary (mirror NautilusPage) |
| `frontend/src/App.tsx` | Modify | Import + `<Route path="/robustness" element={<RobustnessPage/>} />` |
| `.../robustness/*.test.jsx` (×4) | Create | Colocated Vitest fetch-mock tests |
| `.../utils/robustnessVerdict.test.js` | Create | Boundary tests for verdict fn |

## Interfaces / Contracts

TS shapes mirror `contracts.py`. Request body (POST `/run`):
`{ source_dir:string; n_trials:number; seed?:number; n_resamples?:number; n_permutations?:number; capital?:number|null }`.
Responses: `/status` → `{job_id,status:"running"|"done"|"error",returncode?,error?}`;
`/result` → `RobustnessReport` with `run{observed_sharpe,observed_pnl_net,n_trades,...}`,
`overfit_stats{n_trials,sharpe,skew,kurtosis,dsr:number|null,psr_benchmark:number|null,pbo:number|null,pbo_status:"computed"|"insufficient_data",pbo_n_splits:number|null}`,
`montecarlo{null_sharpe_mean,null_sharpe_std,observed_sharpe,percentile_rank,p_value,maxdd_p95,maxdd_p99}`,
`bootstrap{...}`, `whatif{baseline_pnl_net,ex_worst_trade_pnl,ex_best_trade_pnl,high_fee_pnl,missed_signal_pnl,...}`.

Verdict fn (`robustnessVerdict.js`):
```
DSR_MIN = 0.6, PBO_MAX = 0.5
verdict({dsr, pbo}):
  degenerate = dsr == null || pbo == null || Number.isNaN
  if degenerate → REJECT
  dsrOk = dsr > DSR_MIN; pboOk = pbo < PBO_MAX
  both → ROBUST; neither → REJECT; one → CAUTION
```
Colors (dark theme): ROBUST `#16a34a`/text `#34d399`, CAUTION `#fbbf24`, REJECT `#dc2626`/text `#f87171`.

**State machine (RobustnessPanel):** `idle → launching → running(polling) → done | error | not_found`.
`422` on launch → inline form error "n_trials required". `400` → surface `detail`.
Non-200 `/status` → error banner. `404` on `/status` (in-memory job store lost on
restart) → clear "job expired — relaunch" message, stop timer. Unmount →
`clearInterval`. Terminal (`done`/`error`) → stop polling.

**OverfitStatsCard interpretations:** DSR `>0.6` "likely genuine (>60%)", `≤0.6`
"weak after deflation", `null` "n_trials<3 — not computable". PBO `<0.5` "low
overfit prob.", `≥0.5` "high overfit prob.", `insufficient_data` "not enough
splits". All values via `formatNumber`/`formatPct`.

**MonteCarloFanChart:** Recharts `ComposedChart`; `Area`/band spanning
`null_sharpe_mean ± null_sharpe_std`, `ReferenceLine x=observed_sharpe` labeled
"OBSERVED", caption "null-distribution summary (not equity paths)", footer shows
`p_value` + `percentile_rank`. Reuse EquityCurveChart's `CustomTooltip` + es-AR.

## Testing Strategy

| Layer | What | Approach |
|---|---|---|
| Unit | `verdict()` boundaries: exactly 0.6/0.5, null/NaN → REJECT | `robustnessVerdict.test.js` |
| Component | POST body has `n_trials`; running→done→render; error + 404 handling; 422 form error | `RobustnessPanel.test.jsx`, mock `fetch` via `_mockFetch`/`_statusPayload`/`_resultPayload` helpers (mirror CachePanel.test.jsx) |
| Component | OverfitStatsCard interpretation text; null DSR + `insufficient_data` | `OverfitStatsCard.test.jsx` |
| Component | VerdictBadge label + color per verdict; disclaimer visible | `VerdictBadge.test.jsx` |
| Component | MC band + observed marker render | `MonteCarloFanChart.test.jsx` |

Test command: `cd frontend && npm test` (Vitest 4), NOT pytest.

## Ordering & Dependencies

1. `robustnessVerdict.js` (+ test) — no deps, unblocks VerdictBadge.
2. `formatNumber` reuse verified (exists).
3. Leaf components: `OverfitStatsCard`, `VerdictBadge`, `MonteCarloFanChart` (+ tests) — depend only on report shape + verdict.
4. `RobustnessPanel` (+ test) — composes leaves + poll machine.
5. `RobustnessPage` + `App.tsx` route.

## Migration / Rollout

No migration. Additive frontend route; no data/schema change.

## Risks

- **Verdict drift:** client thresholds may diverge from a future backend
  `promotion_gate`. Mitigation: single-source constants + visible "estimate" label.
- **MC honesty:** band must not read as per-path fan. Mitigation: caption/legend
  label the null distribution explicitly.
- **404-after-restart:** in-memory job store (max 30) lost on backend restart.
  Mitigation: explicit "job expired" branch, stop polling.
- **es-AR reuse:** no ad-hoc `toFixed`/`toLocaleString`. Mitigation: enforce via review + tests asserting formatted strings.

## Open Questions

None — proposal assumptions (verdict cutoffs, standalone page, free-text
`source_dir`, what-if as 5th card) are accepted.
