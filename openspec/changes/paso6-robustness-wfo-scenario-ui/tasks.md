# Tasks: WFO + Scenario Robustness — HTTP Feed and Frontend UI

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~1,600-1,900 (helper ~180 + 2 routers ~200 + backend tests ~220 + 3 components ~400 + 3 component tests ~380 + panel rewiring ~150 + panel test ~120 + verdict util ~5) |
| 400-line budget risk | High (well over budget) |
| Chained PRs recommended | No — user wants a single merge |
| Suggested split | Single change; NOT split into chained PRs |
| Delivery strategy | ask-on-risk (default) |
| Chain strategy | single-change / full-4R review |

Decision needed before apply: No (single-merge decision already made)
Chained PRs recommended: No
Chain strategy: single change reviewed under full 4R
400-line budget risk: High → review MUST use the full 4R lens set
(`review-risk`, `review-resilience`, `review-readability`, `review-reliability`),
because the diff exceeds 400 lines and touches an API feed + fidelity guard.

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | Shared subprocess helper + WFO + Scenario endpoints + backend tests | PR 1 | Backend feed; the fidelity no-cache guard lives here |
| 2 | Verdict util + 3 components + their tests | PR 1 | Presentational, depends on Unit 1 contracts |
| 3 | RobustnessPanel tab switch + panel test + full gate | PR 1 | Wiring; Familia A regression + typecheck gate |

All three units land in ONE PR (single merge requested). The table documents the
natural review seams, not separate merges.

## Phase 1: Backend — Shared Subprocess Helper

- [ ] 1.1 Create `backend_nautilus/api/_subprocess_job.py` factoring the Familia A hardening: a generic job class (`running -> done|error`), `_JOBS` store with `_JOBS_MAX_KEEP` pruning that deletes orphaned output/log files, `_BACKGROUND_TASKS` strong-ref set for the async watcher, `_resolve_nautilus_python()` (env `RTB_NAUTILUS_PYTHON` → `.venv-nautilus` → `sys.executable`), results-root scoping, and TOCTOU-safe realpath resolution. Parametrize by (cmd builder, per-job output filename).
- [ ] 1.2 Provide a `spawn(cmd, cwd, log_path)` + async `_watch` that mirrors `robustness_routes.py` exactly (win32 `CREATE_NEW_PROCESS_GROUP`, `asyncio.to_thread(proc.wait)`, last-5-log-lines on non-zero exit, `fh.close()` on the Popen-failure path).

## Phase 2: Backend — WFO Endpoints

- [ ] 2.1 Create `backend_nautilus/api/wfo_routes.py` with `APIRouter(prefix="/api/robustness/wfo")` and a `RunBody` requiring `strategy`, `from`, `to` (422 on absence) plus optional `k_folds`, `is_days`, `oos_days`, `purge_days`, `embargo_days`, `n_trials`, `seed`, `capital`, `leverage`, `fees_pct`, `slippage_pct`.
- [ ] 2.2 Build the subprocess cmd for `scripts/run_wfo_nautilus.py` with `--strategy/--from/--to/...`, a per-job `--output <scratch>/wfo_<job_id>.json`, and `--yes` (non-interactive). **Include NO cache flag.**
- [ ] 2.3 Implement `/run`, `/status/{job_id}`, `/result/{job_id}` on the shared helper; `/result` 404s until `done`, then serves the parsed `WfoReport` JSON.

## Phase 3: Backend — Scenario Endpoints

- [ ] 3.1 Create `backend_nautilus/api/scenarios_routes.py` with `APIRouter(prefix="/api/robustness/scenarios")` and a `RunBody` requiring `strategy`, `from`, `to` plus optional `capital`, `leverage`, `fees_pct`, `slippage_pct`.
- [ ] 3.2 Build the subprocess cmd for `scripts/run_scenarios_nautilus.py` with a per-job `--output <scratch>/scenarios_<job_id>.json` and `--yes`. **Include NO cache flag.**
- [ ] 3.3 Implement `/run`, `/status`, `/result`; `/result` serves the parsed `ScenarioReport` JSON (including `promotion_gate`).

## Phase 4: Backend — Registration

- [ ] 4.1 In `backend/main.py`, add two import-guards mirroring `_NAUTILUS_ROBUSTNESS_AVAILABLE` for the WFO and Scenario routers.
- [ ] 4.2 `include_router(...)` both, guarded, immediately after the Familia A router registration (~line 1592).

## Phase 5: Backend — Tests (fidelity FIRST)

- [ ] 5.1 Create `backend_nautilus/tests/test_wfo_routes.py`: (a) **fidelity — the built cmd contains NO `--use-nautilus-cache` / cache token**; (b) 422 on missing `strategy`/`from`/`to`; (c) `/run` returns `{job_id, status:"running"}` (stubbed subprocess); (d) `/result` 404s until `done`.
- [ ] 5.2 Create `backend_nautilus/tests/test_scenarios_routes.py`: same shape, plus `promotion_gate` passthrough from a fixture `ScenarioReport`.
- [ ] 5.3 Run the two new tests under the Nautilus venv pytest scope — green.

## Phase 6: Frontend — Verdict Util Extension

- [ ] 6.1 In `frontend/src/utils/robustnessVerdict.js`, add `INCONCLUSIVE: { bg: '#4b5563', fg: '#f3f4f6' }` to `VERDICT_COLORS` (neutral gray, distinct from REJECT red). Do not change existing entries.

## Phase 7: Frontend — WfoFoldsTable

- [ ] 7.1 Create `frontend/src/components/robustness/WfoFoldsTable.tsx`: one row per `folds[]` with `fold_id`, `is_window`/`oos_window`, IS+OOS (`total_pnl_pct`, `sharpe_ratio`, `win_rate`, `max_drawdown_pct`), `decay_pct`, per-fold `dsr`; report-level verdict badge (render `verdict` verbatim via `VERDICT_COLORS`) + `median_decay_pct` / `oos_profitable_count` summary. Inline `styles`, European numbers, null/NaN → `—`.
- [ ] 7.2 Create `WfoFoldsTable.test.jsx`: verdict badge rendered from the report (not recomputed); null metric → `—`; multi-fold render.

## Phase 8: Frontend — SensitivityHeatmap

- [ ] 8.1 Create `SensitivityHeatmap.tsx`: aggregate per param from `folds[].candidate_params` (and/or `params`), compute coefficient of variation → color scale, one row per param (1D grid). Non-numeric params → categorical mode share. Honest empty-state when `candidate_params` empty/absent across all folds.
- [ ] 8.2 Create `SensitivityHeatmap.test.jsx`: stable param reads green / unstable reads red; fixed-param fixture asserts the empty-state copy (no grid).

## Phase 9: Frontend — ScenarioStressTable

- [ ] 9.1 Create `ScenarioStressTable.tsx`: one row per `scenarios[]` (`name`, `fees_multiplier`, `slippage_multiplier`, `retention_pct`, `degradation_pct`, `sign_flipped`, `passed`); header advisory badge for `promotion_gate` (via `VERDICT_COLORS`, incl. `INCONCLUSIVE`) + `passed_count`/`failed_count` + an interpretation line. NO promotion-blocking behavior.
- [ ] 9.2 Create `ScenarioStressTable.test.jsx`: badge per gate value; INCONCLUSIVE uses neutral color; assert the component blocks/disables nothing (advisory only).

## Phase 10: Frontend — RobustnessPanel Wiring

- [ ] 10.1 In `RobustnessPanel.tsx`, add a tab switch (Familia A | WFO | Scenarios). Keep the existing Familia A form + poll loop untouched under its tab.
- [ ] 10.2 Add a WFO tab: launch form (strategy/from/to + fold/optuna params) + poll loop cloned from the Familia A state-machine, targeting `/api/robustness/wfo/*`; on `done` render `WfoFoldsTable` + `SensitivityHeatmap`.
- [ ] 10.3 Add a Scenarios tab: launch form (strategy/from/to + capital/leverage/fees/slippage) + poll loop targeting `/api/robustness/scenarios/*`; on `done` render `ScenarioStressTable`.
- [ ] 10.4 Update `RobustnessPanel.test.jsx`: tab switch mounts the right feed; Familia A launch/poll regression stays green.

## Phase 11: Full Gate (blocking, final task)

- [ ] 11.1 Run the backend pytest scope for the two new route tests (`test_wfo_routes.py`, `test_scenarios_routes.py`) — all green.
- [ ] 11.2 `cd frontend && npm test` — all green (existing + new component/panel tests).
- [ ] 11.3 `cd frontend && npm run typecheck` (`tsc --noEmit`) — clean. This is a HARD gate: Vitest passes even when TS does not compile (known project gotcha), so a green `npm test` alone is insufficient.
