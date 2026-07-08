# Design: WFO + Scenario Robustness — HTTP Feed and Frontend UI

## Technical Approach

A vertical slice with zero new robustness math. Backend: two new routers
(`wfo_routes.py`, `scenarios_routes.py`), each a thin subprocess wrapper over an
existing CLI script, built on ONE shared subprocess-worker helper
(`_subprocess_job.py`) that factors the hardened job-store, async watcher,
pruning, and results-root path-scoping that Familia A earned across JD rounds
1-3. Frontend: a tab switch in `RobustnessPanel.tsx` (Familia A | WFO |
Scenarios), two new launch-form + poll loops cloned from the Familia A
state-machine, and three pure presentational components rendering the
`WfoReport` / `ScenarioReport` contracts null-safely. The `promotion_gate` is
surfaced as a read-only advisory badge — never a promotion control.

## Architecture Decisions

| # | Decision | Choice | Rejected | Rationale |
|---|----------|--------|----------|-----------|
| A | Endpoint layout | **Two new routers** with prefixes `/api/robustness/wfo` and `/api/robustness/scenarios`, registered next to the Familia A router | Extend the existing `robustness_routes.py` in place | Keeps the Familia A file (and its frozen contract) untouched; FastAPI dispatches disjoint full paths cleanly; each report type owns its request/response models without cross-contamination. |
| B | Job-store reuse | **Extract shared `_subprocess_job.py`** used by BOTH new routers | Hand-copy the ~200-line hardened Familia A store twice | Triplicating TOCTOU-safe path resolution, background-task GC anchoring, disk-orphan pruning, and results-root scoping invites silent drift. Write the hardening once. Familia A stays on its own copy (out-of-scope refactor) so its regression surface is zero. |
| C | Fidelity / cache | **No cache flag on either feed; `nautilus_trade_fill` only** | Add a "fast mode" cache toggle | CLAUDE.md: "Cribado NUNCA para PnL/WR." WFO/Scenario reports carry PnL used to validate strategies pre-paper — they MUST be fresh Replay Nautilus. The CLI scripts already reject `--use-nautilus-cache`; the endpoints add no flag that could re-open the hole. A test asserts the built cmd carries no cache flag. |
| D | `promotion_gate` integration | **Surface as read-only ADVISORY badge + interpretation line** | Server-side hard block on REJECT before paper/testnet/real | `docs/STRATEGY_PROMOTION_WORKFLOW.md` Step 2c is explicitly a *documented pre-paper advisory check, NOT server-enforced*. A hard block would contradict the documented ladder and hide the operator's judgment call. The honest integration shows the verdict and its meaning, and stops there. **Deliberate — do not "harden" this into a gate later without changing the workflow doc first.** |
| E | Sensitivity heatmap source | **Client-side 1D per-param stability grid from `WfoReport.folds[].candidate_params`** | Server-computed heatmap; reuse the what-if block | PLAN §7 intent is *param stability across folds/trials*, not a what-if cross-product. Deriving client-side keeps the contract frozen and the compute trivial (coefficient of variation per param → color scale). One row per param = 1D grid. |
| F | Fixed-param runs | **Honest empty-state** when `candidate_params` is empty/absent | Render a zero/blank grid | A fixed-param WFO run did no search; a blank grid would imply "perfectly stable". Show "no param search — fixed params" instead. |
| G | Verdict palette | **Reuse `VERDICT_COLORS`; add `INCONCLUSIVE` (neutral gray)** | Timeframe colors; a fresh palette | Style guide reserves TF colors for TF-grouped data; folds/scenarios are not TF-grouped. `INCONCLUSIVE` is "can't tell" (no trades / non-positive baseline), semantically like `INSUFFICIENT` → neutral gray, deliberately NOT red. |

## Data Flow

    [WFO tab]  POST /api/robustness/wfo/run {strategy, from, to, k_folds, is_days,
        oos_days, purge_days, embargo_days, n_trials, seed, capital, leverage, ...}
      → _subprocess_job.spawn(cmd=[nautilus_python, run_wfo_nautilus.py, --strategy…,
        --output <scratch>/wfo_<job_id>.json, --yes])   # NO cache flag
      → poll GET /status/{job_id} → done → GET /result/{job_id} → WfoReport JSON
      → WfoFoldsTable(folds, verdict, median_decay_pct, oos_profitable_count)
      → SensitivityHeatmap(folds[].candidate_params → per-param CV → color)

    [Scenarios tab] POST /api/robustness/scenarios/run {strategy, from, to,
        capital, leverage, fees_pct, slippage_pct, ...}
      → _subprocess_job.spawn(cmd=[…, run_scenarios_nautilus.py, --output
        <scratch>/scenarios_<job_id>.json, --yes])       # NO cache flag
      → poll → ScenarioReport JSON
      → ScenarioStressTable(scenarios[], passed_count, failed_count)
        + advisory badge(promotion_gate ∈ ROBUST|CAUTION|REJECT|INCONCLUSIVE)

Both feeds reuse the Familia A poll semantics: `setInterval(2000)` while
`status==='running'`, stop on `done`/`error`/404, unlock the form and surface a
re-runnable message on transient 5xx / network failure / job-not-found.

## Report Contracts (source-verified, consumed as-is)

**WfoReport** (`backend_nautilus/analysis/wfo/contracts.py`, schema
`familia_b_wfo/4`): `schema_version, generated_at, run(WfoRunIdentity),
decay_metric, fitness_metric, folds[FoldResult], oos_profitable_count:int,
median_decay_pct:float, verdict:"PASS"|"WARNING"|"FAIL", dsr:float|null,
dsr_incomplete:bool, decay_incomplete:bool`.

- **FoldResult**: `fold_id:int, is_metrics(SegmentMetrics),
  oos_metrics(SegmentMetrics), decay_pct:float, is_window:[str,str],
  oos_window:[str,str], gap_days:int, params:dict, candidate_params:list[dict],
  n_completed_trials:int, overfit_stats(OverfitStats|null), seed:int,
  decay_scoreable:bool`.
- **SegmentMetrics**: `total_pnl_pct, total_pnl, total_trades, win_rate,
  sharpe_ratio, execution_mode, validation_status, source_dir, profit_factor,
  calmar_ratio, max_drawdown_pct, exit_model`.
- **Verdict math** (`wfo/report.py`): `PASS` = `oos_profitable_count>=2 &&
  median_decay_pct>-0.40`; `WARNING` = `>=1 && >-0.60`; else `FAIL`;
  `PASS→WARNING` if `dsr<=0.6 or dsr_incomplete or decay_incomplete`.
  The UI RENDERS `verdict` — it does not recompute it.

**ScenarioReport** (`backend_nautilus/analysis/scenarios/contracts.py`, schema
`scenarios/2`): `schema_version, generated_at, run(ScenarioRunIdentity),
scenarios[ScenarioResult], passed_count:int, failed_count:int,
promotion_gate:str, inconclusive:bool, baseline_metrics(SegmentMetrics)`.

- **ScenarioResult**: `name:str, fees_multiplier:float,
  slippage_multiplier:float, baseline_metrics, stressed_metrics,
  degradation_pct:float, retention_pct:float, sign_flipped:bool, passed:bool`.
- **Gate math** (`scenarios/report.py:132`): any `sign_flipped` or
  `retention<0.50` → `REJECT`; all `retention>=0.80` → `ROBUST`; else `CAUTION`;
  non-positive baseline `total_pnl` / 0 trades / no scenarios → `INCONCLUSIVE`.
  The UI RENDERS `promotion_gate` — it does not recompute it.

## File Changes

| File | Action | Description |
|------|--------|-------------|
| `backend_nautilus/api/_subprocess_job.py` | Create | Shared job-store (`_Job`, `_JOBS`, `_BACKGROUND_TASKS`, `_prune_jobs`), `_resolve_nautilus_python`, results-root scoping, TOCTOU-safe realpath, async watcher. Generic over (cmd builder, output filename). |
| `backend_nautilus/api/wfo_routes.py` | Create | `APIRouter(prefix="/api/robustness/wfo")`; `RunBody` (strategy/from/to + fold + optuna params); builds `run_wfo_nautilus.py` cmd with `--output` scratch path + `--yes`, NO cache flag. |
| `backend_nautilus/api/scenarios_routes.py` | Create | `APIRouter(prefix="/api/robustness/scenarios")`; `RunBody` (strategy/from/to + capital/leverage/fees/slippage); builds `run_scenarios_nautilus.py` cmd, NO cache flag. |
| `backend/main.py` | Modify | Two import-guards mirroring `_NAUTILUS_ROBUSTNESS_AVAILABLE`; `include_router` both after Familia A (~line 1592). |
| `backend_nautilus/tests/test_wfo_routes.py` | Create | 422 on missing required field; job lifecycle; **cmd carries no cache flag**; result 404 until done. |
| `backend_nautilus/tests/test_scenarios_routes.py` | Create | Same shape; **cmd carries no cache flag**; promotion_gate passthrough. |
| `frontend/src/utils/robustnessVerdict.js` | Modify | Add `INCONCLUSIVE: { bg: '#4b5563', fg: '#f3f4f6' }` to `VERDICT_COLORS`. |
| `frontend/src/components/robustness/WfoFoldsTable.tsx` (+`.test.jsx`) | Create | Folds table + report verdict badge + median_decay/oos_profitable summary. |
| `frontend/src/components/robustness/SensitivityHeatmap.tsx` (+`.test.jsx`) | Create | Per-param CV stability grid + empty-state. |
| `frontend/src/components/robustness/ScenarioStressTable.tsx` (+`.test.jsx`) | Create | Scenario rows + advisory promotion_gate badge. |
| `frontend/src/components/robustness/RobustnessPanel.tsx` | Modify | Tab switch + two poll loops; Familia A path unchanged. |
| `frontend/src/components/robustness/RobustnessPanel.test.jsx` | Modify | Tab-switch + Familia A regression. |

## Interfaces / Contracts

- **Endpoint shape** (both feeds, mirroring Familia A): `POST …/run` →
  `{job_id, status:"running"}`; `GET …/status/{job_id}` →
  `{job_id, status: running|done|error, returncode?, error?}`;
  `GET …/result/{job_id}` → parsed report JSON (404 until `done`).
- **Frontend styling** (mirror existing robustness components): inline `styles`
  objects, hardcoded hex (border `#1f2937`, title `#9ca3af`, value `#e5e7eb`,
  label `#6b7280`, accent `#0ea5e9`); title pattern fontSize 11 / bold /
  letterSpacing 0.04em / uppercase / `#9ca3af`; Tailwind `bg-panel`,
  `bg-panel-alt`, `border border-border`, `text-fg-muted`.
- **Number format**: `formatNumber`/`formatPnl`/`formatPct` from
  `../../utils/formatNumber` (European `1.234,56`); null/NaN → `—`, never
  `"null"`.
- **Verdict colors**: `VERDICT_COLORS` from `../../utils/robustnessVerdict`
  (extended with `INCONCLUSIVE`). No timeframe colors.
- **Sensitivity math (client-side)**: per param key `p`, collect the chosen
  value across `folds[].params[p]` (and/or `candidate_params`), compute
  coefficient of variation `CV = std/|mean|`; low CV → stable (green), high CV →
  unstable (red). Non-numeric params → categorical mode share. Empty
  `candidate_params` across all folds → empty-state, no grid.

## Testing Strategy

| Layer | What | Approach |
|-------|------|----------|
| Endpoint (WFO/Scen) | run/status/result lifecycle | pytest with a stubbed subprocess; assert `{job_id,status}` and 404-until-done |
| Fidelity | no cache flag in built cmd | Assert the assembled `cmd` list contains no `--use-nautilus-cache` / cache token (the core inviolable guard) |
| Validation | required-field 422 | POST missing `strategy`/`from`/`to` → 422 |
| Component (WFO) | folds + verdict + summary, null-safe | RTL render with a `familia_b_wfo/4` fixture; assert verdict badge, decay/oos summary, `—` on nulls |
| Component (Heatmap) | CV grid + empty-state | Fixture with varying `candidate_params`; fixed-param fixture asserts empty-state copy |
| Component (Scenarios) | rows + advisory badge, no block | Fixture per gate value; assert badge text/color; assert NO promotion-control side effect |
| Panel | tab switch + Familia A regression | Assert switching tabs mounts the right form; Familia A launch/poll unchanged |
| Gate | typecheck | `npm run typecheck` clean (Vitest alone gives false green) |

## Migration / Rollout

No data migration, no contract change, no indicator code touched → **no Cribado
cache rebuild**. `git revert` fully restores the prior UI + API. The CLI scripts
keep working standalone. Router registration is import-guarded, so a missing
Nautilus venv degrades to "endpoints absent" rather than a boot failure, exactly
like the Familia A router.

## Size Forecast

~1,600-1,900 changed lines (shared helper ~180 + 2 routers ~200 + backend tests
~220 + 3 components ~400 + 3 component tests ~380 + panel rewiring ~150 + panel
test ~120 + verdict util ~5). **Well over the 400-line budget.** Single merge is
requested, so this stays ONE change; the review will use the full 4R lens set
(risk + resilience + readability + reliability) rather than a chained split.

## Open Questions

- [ ] None blocking. Confirm the exact `run_wfo_nautilus.py` / `run_scenarios_nautilus.py`
  non-interactive flag during apply (`--yes` observed in argparse) so the
  subprocess never blocks on a confirmation prompt.
