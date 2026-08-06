# Tasks: Setup Probability Engine (SPE) — Phase 1

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~4,000-5,500 (backend package ~15 files ~1,500 + CLI ~150 + API router ~500 + `main.py`/`database.py` mods ~190 + backend tests ~1,200 + frontend ~10 files ~1,800 + frontend tests ~600 + docs ~300) |
| 400-line budget risk | High — far over budget by design (additive subsystem) |
| Chained PRs recommended | No — delivery strategy is LOCKED to a single feature branch |
| Suggested split | NOT chained PRs. Single branch `feat/setup-probability-engine`, organized into 7 ORDERED IMPLEMENTATION BATCHES (0-6), each independently applicable + verifiable, vertical-slice first (Study B before A/C/D/E/F) |
| Delivery strategy | exception-ok (locked by user) |
| Chain strategy | size:exception |

Decision needed before apply: No
Chained PRs recommended: No
Chain strategy: size-exception
400-line budget risk: High

**`size:exception` explicitly recorded**: this is an additive, isolated subsystem
(zero touches to indicators/replay/signal_engine, enforced by an import-guard
test — Requirement "Signal Engine Isolation"). Splitting it across chained PRs
would fragment the venv-boundary and no-look-ahead invariants across multiple
review contexts. Single-branch, single-merge is intentional and accepted.

### Suggested Work Units

| Unit | Goal | Focused test command | Runtime harness | Rollback boundary |
|------|------|----------------------|------------------|--------------------|
| 0 | RED tests: import guard, Wilson CI, no-look-ahead, determinism | `pytest backend/tests/test_research_routes_import_guard.py backend/tests/test_probability_stats_wilson.py backend/tests/test_probability_no_lookahead.py backend/tests/test_probability_determinism.py` | N/A — tests intentionally fail (RED), no runtime yet | Delete the 4 test files + empty package skeleton |
| 1 | Core: types, calendar, stats, book_store, SQLite index, registry | `pytest backend/tests/test_probability_stats_wilson.py backend/tests/test_probability_calendar.py backend/tests/test_probability_book_store.py` | N/A — pure stdlib, no live data needed | Revert `backend/probability/{calendar,book_store,types}.py`, `stats/`, `studies/registry.py`; revert `database.py`/`.gitignore` hunks |
| 2 | Study B vertical slice (primary) + CLI | `pytest backend/tests/test_probability_no_lookahead.py backend/tests/test_probability_determinism.py backend/tests/test_probability_study_b.py` | `scripts/build_probability_book.py --study B --from <fixture> --to <fixture> --seed 1` on `.venv-nautilus` against fixture cache | Delete `features/`, `events/`, `outcomes/`, `runner.py`, `studies/vp_prior_day.py`, CLI script |
| 3 | API router + live context + build job | `pytest backend/tests/test_research_routes_import_guard.py backend/tests/test_research_routes.py` | Manual: start backend, `curl /api/research/studies`, `/books`, `/live/context` | Remove `include_router`/lifespan hunk in `main.py`; delete `research_routes.py`, `live_context.py` |
| 4 | Frontend Scenario Board + Study Explorer | `cd frontend && npm test && npm run typecheck` | Manual: `npm run dev`, navigate to `/setup-probability` | Remove route + nav link + `components/setupProbability/*`, `pages/SetupProbabilityPage.tsx` |
| 5 | Remaining studies A, C, D, E, F | `pytest backend/tests/test_probability_study_a.py backend/tests/test_probability_study_c.py backend/tests/test_probability_study_d.py backend/tests/test_probability_study_e.py backend/tests/test_probability_study_f.py` | `scripts/build_probability_book.py --study F --from <thin-fixture> --to <thin-fixture> --seed 1` (asserts honest `INSUFFICIENT_DATA`) | Delete `studies/{overnight,initial_balance,gap,volatility_regime,seasonal}.py` + their specs; registry keeps working with Study B alone |
| 6 | Docs | N/A — doc review | N/A | Delete `docs/SETUP_PROBABILITY_ENGINE.md` |

All units land on ONE branch, merged to master in ONE step (locked delivery
strategy). The table documents independent apply/verify seams, not separate
merges.

STRICT TDD (per `openspec/config.yaml` `apply.tdd: true`) applies to the four
core invariants: import-guard, Wilson-CI known values, no-look-ahead, and
determinism — each MUST exist as a failing (RED) test in Batch 0 before its
implementation lands in later batches.

## Batch 0: Scaffolding + RED Tests (TDD)

- [x] 0.1 Create `backend/probability/` skeleton: `__init__.py` + empty
      subpackages `stats/`, `features/`, `events/`, `outcomes/`, `studies/`
      (Design §3).
- [x] 0.2 RED `backend/tests/test_research_routes_import_guard.py`: import
      `backend.api.research_routes` and assert no `sys.modules` key starts
      with `nautilus_trader` (Requirement "Signal Engine Isolation"). Fails
      until Batch 3 creates the router.
- [x] 0.3 RED `backend/tests/test_probability_stats_wilson.py`: known values
      for `n_success=30, n=50` → expected `ci_low`/`ci_high`, `method:
      "wilson"` (Requirement "Wilson Score CI"). Fails until Batch 1.
- [x] 0.4 RED `backend/tests/test_probability_no_lookahead.py`: synthetic
      dict-shaped snapshot fixtures assert prior-day VP resolves only to
      D-1's last 5m snapshot and a future-timestamped feature is rejected
      (Requirement "No-Look-Ahead Feature Freeze"). Fails until Batch 2.
- [x] 0.5 RED `backend/tests/test_probability_determinism.py`: build twice
      on fixture data with same range/config/seed, assert byte-identical
      output (Requirement "Deterministic Book Rebuild"). Fails until Batch 2.
- [x] 0.6 Test gate (all RED, confirm intentional failures): `pytest
      backend/tests/test_research_routes_import_guard.py
      backend/tests/test_probability_stats_wilson.py
      backend/tests/test_probability_no_lookahead.py
      backend/tests/test_probability_determinism.py`

## Batch 1: Core

- [x] 1.1 `backend/probability/calendar.py`: UTC day boundary
      (`now_ms // 86_400_000`), config-driven overnight/IB(default 60m)/gap
      windows (Requirement "Session and Calendar Configuration", Decision H).
- [x] 1.2 `backend/probability/stats/proportion.py`: port `_norm_cdf`/
      `_norm_ppf` from `backend_nautilus/analysis/stats/dsr.py`; Wilson score
      interval + optional bootstrap + add-one smoothing
      (`montecarlo.py:143` pattern). GREENs 0.3 (Decision C).
- [x] 1.3 `backend/probability/stats/descriptives.py`: mean/std/percentile
      helpers for `mfe_bps`, `mae_bps`, `time_to_touch_min`.
- [x] 1.4 `backend/probability/types.py`: `StudyDefinition`, `ProbabilityBook`,
      `Cell` dataclasses matching the full schema (`book_id, study_id,
      study_version, symbol, built_at, data_range, code_hash, feature_hash,
      calendar_config, min_n, cells[], global_notes`; cell `cell_key,
      filters, n, outcomes, descriptives, status`) (Requirement "Probability
      Book Schema", Decision J).
- [x] 1.5 `backend/probability/book_store.py`: write/read immutable JSON
      `data/probability_books/{study_id}/{book_id}.json`,
      `book_id = f"{study_id}__{data_range}__{code_hash[:8]}"` (Decision F).
- [x] 1.6 Modify `backend/storage/database.py`: add `CREATE_PROBABILITY_BOOKS`
      DDL mirroring `ai_analysis_history`, register in `_create_tables`,
      add save/load/prune methods (Decision F).
- [x] 1.7 Modify `.gitignore`: add `data/probability_books/`.
- [x] 1.8 `backend/probability/studies/registry.py`: `StudyDefinition`
      registry keyed by `study_id` — adding a study requires zero core-runner
      edits (Decision J).
- [x] 1.9 Test gate: GREEN 0.3; new `test_probability_calendar.py`,
      `test_probability_book_store.py` (round-trip write/read, immutability
      of a prior `book_id`).

## Batch 2: Study B Vertical Slice (Primary)

- [x] 2.1 `backend/probability/features/volume_profile.py`: Cribado-cache
      adapter — `CacheStorage.load(date)` via
      `resolve_nautilus_cache_context(...)` + `CacheKey.from_context`,
      **lazy `backend_nautilus.backtest.cache` import inside the function
      body**; klines fallback via `DataLoader` +
      `VolumeProfileCalculator.get_vp_levels("1D")`; neither → never fabricate
      (Decision B, §3 import boundary).
- [x] 2.2 `backend/probability/features/flow_volatility.py`: reuse published
      `volume_{tf}_zscore`; derive delta z-score read-only from
      `delta_history_{tf}` (no new registry key) (Decision E).
- [x] 2.3 `backend/probability/events/detector.py` +
      `events/specs_phase1.py`: Study B event spec classifying
      `INSIDE_PRIOR_VA`/`ABOVE_PRIOR_VAH`/`BELOW_PRIOR_VAL`/
      `INSIDE_PRIOR_RANGE`; feature freeze strictly ≤ event ts; prior-day VP
      = D-1 last snapshot only (Requirement "No-Look-Ahead", "Study B").
- [x] 2.4 `backend/probability/outcomes/labels.py`: break-one-extreme,
      break-both, VA-walk end-to-end labels.
- [x] 2.5 `backend/probability/studies/vp_prior_day.py`: Study B
      `StudyDefinition` wiring features + event_spec + outcome_specs +
      optional `volume_z`/`delta_z` confirmation stratum into the registry
      (Requirement "Confirmation stratum narrows the cell").
- [x] 2.6 `backend/probability/runner.py`: offline mine loop,
      `np.random.SeedSequence(seed).spawn` per study
      (mirror `analysis/runner.py:122`), day-by-day
      `CacheStorage.load(D-1)`/`load(D)` → events → outcomes → stats,
      `code_hash` stamped into `book_id` (Decision D).
- [x] 2.7 `scripts/build_probability_book.py`: `.venv-nautilus` CLI,
      `--study --from --to --seed`, subprocess-safe argument-list
      composition (no shell), output scoped to `data/probability_books/`
      (Threat Matrix §7).
- [x] 2.8 Test gate: GREEN 0.4, 0.5 against Study B fixtures; new
      `test_probability_study_b.py` covering the "opening context maps to
      outcome cells" scenario; manual smoke of 2.7 on `.venv-nautilus`.

## Batch 3: API

- [x] 3.1 `backend/api/research_routes.py`: `APIRouter(prefix="/api/research")`,
      `_app_state` + `set_research_components()` injector (mirror
      `generator_routes.py:154`); `GET /studies`, `/books`,
      `/books/{book_id}` (404 unknown), `/books/latest?study_id=`,
      `POST /books/build`, `GET /live/context`, `/live/scenarios`,
      `/cells/{study_id}/{cell_key}`; every probability response includes
      `p_hat, n, ci, status, study_version, data_range, disclaimer`
      (Requirement "Research API Contract"). GREENs 0.2.
- [x] 3.2 `backend/probability/live_context.py`: read today's
      `vah_1D/val_1D/vpoc_1D` + `volume_{tf}_zscore` + delta from the Legacy
      live registry snapshot; classify opening context; match open cells
      from the latest book per study; `confirmation-pending|confirmed`;
      honest `degraded: true` on stale/WS-reconnecting (Decision H,
      Requirement "Live Scenario Classification and Freshness").
- [x] 3.3 `POST /books/build` job using the `_CacheJob`+`_JOBS`+async
      `_watch()` pattern (`backend/api/cache_routes.py:42-113,479-535`),
      spawning `build_probability_book.py` on `.venv-nautilus` (Decision G).
- [x] 3.4 Modify `backend/main.py`: `include_router` (~:1864) + lifespan
      injection (~:1634).
- [x] 3.5 `backend/tests/test_research_routes_contract.py`: books list/get/404,
      `/books/latest`, `/cells/{study_id}/{cell_key}` full disclosure
      envelope, build-job lifecycle (stubbed subprocess, assert list-form
      cmd/no shell), `/live/context` fresh vs stale/degraded. (Named
      `test_research_routes_contract.py`, not `test_research_routes.py`, per
      the sdd-apply Batch 3 executor's explicit SCOPE — a static
      `signals/`/`backend_nautilus/signals/` import-graph scan is deferred
      to Phase 7.4's full-package sweep, not duplicated here.)
- [x] 3.6 Test gate: `pytest backend/tests/test_research_routes_import_guard.py
      backend/tests/test_research_routes_contract.py` — 23/23 GREEN, import
      guard GREEN (was RED since Batch 0).

## Batch 4: Frontend

- [x] 4.1 `frontend/src/pages/SetupProbabilityPage.tsx` (RobustnessPage
      pattern).
- [x] 4.2 `frontend/src/components/setupProbability/SetupProbabilityPanel.tsx`
      mirroring `RobustnessPanel.tsx` (tablist, mounted-hidden tabpanels,
      `JobLifecyclePanel`-style chrome for build jobs — implemented as
      `BooksBuildTab.tsx`'s own inline job chrome, since `useBookBuildJob`'s
      status vocabulary/endpoints diverge from `useRobustnessJob`'s
      `/run`+`/status`+`/result`+`/cancel` convention — see 4.6 note).
- [x] 4.3 `ScenarioBoard.tsx`: cards with P̂/N/CI/status, confirmation
      meters, European number format (Requirement "Scenario Board and Study
      Explorer UI"). Live-context strip (opening_context, prior VAH/VAL/
      VPOC, volume_z/delta_z buckets) + honest stale badge from
      `LiveContext.degraded`.
- [x] 4.4 `StudyExplorer.tsx` (filterable table by study/family, click a row
      -> `CellDetail.tsx` with MFE/MAE bps + time-to-touch descriptives
      mean/std/p50/p90, seasonal year-by-year placeholder honestly deferred
      to Study F/Batch 5), `InsufficientDataBadge.tsx` (+ `StatusPill`,
      `DegradedNote`), `BookMeta.tsx` (study/version/data_range/built_at/
      code_hash strip + the daily-close-freshness vintage line + staleness
      badge).
- [x] 4.5 `setupProbabilityTheme.ts` (copied `robustnessTheme.ts` tokens;
      fresh accent `#a78bfa` violet, unused by any other nav tab; added
      `cellStatusChrome`/`jobStatusChrome` mirroring `robustnessTheme.
      statusChrome`/`utils/robustnessVerdict.ts`'s color-map pattern: OK
      green, INSUFFICIENT_DATA neutral, DEGRADED amber).
- [x] 4.6 `useSetupProbability.ts` hook (fetch via `API_BASE`; `useStudies`/
      `useLiveScenarios`/`useBooks`/`useBookDetail`/`useCellDetail` plain
      GET hooks + `normalizeCell()` unifying the two cell wire shapes —
      book cells carry `outcomes{p_hat,ci_low,ci_high,method}`, `/cells/...`
      and `/live/scenarios` entries carry flat `p_hat`+`ci{low,high,
      method}` — into one `NormalizedCell`. `useBookBuildJob` clones ONLY
      the STATE-MACHINE SHAPE of `useRobustnessJob` (settled latch,
      active-job-id cross-race guard, reattach-after-F5 via localStorage,
      poll-while-running, cancel) — its URL paths are adapted to
      `research_routes.py`'s actual job endpoints (`POST /books/build`,
      `GET /jobs/{id}`, `POST /jobs/{id}/cancel`, `GET /jobs`; no separate
      `/result` endpoint — the job dict itself carries `book_id` once
      `status==='completed'`), which do NOT match useRobustnessJob's
      `/run`+`/status/{id}`+`/result/{id}`+`/cancel/{id}` convention —
      documented as a deviation in the hook's module docstring.
- [x] 4.7 Modified `App.tsx` (route `/setup-probability` ->
      `SetupProbabilityPage`) and `Header.tsx` (NavLink "PROBABILIDAD",
      accent `#a78bfa`, placed after ROBUSTNESS/before FLEET).
- [x] 4.8 Numbers via `utils/format.ts`/`utils/formatNumber.ts` throughout
      (`formatNumber`/`formatTimestamp`/`formatDuration`); P̂/CI use a
      local `formatProbability()` wrapper around `formatNumber` (fraction
      -> "62,0%", never a hand-rolled `toFixed`/`toLocaleString`).
- [x] 4.9 Colocated `*.test.jsx`: `ScenarioBoard.test.jsx` (OK cell renders
      P̂+N+CI in European format; INSUFFICIENT_DATA renders the explicit
      badge and asserts NO fabricated `\d+,\d%` text; stale live context
      renders the stale badge instead of a guessed classification) +
      `SetupProbabilityPanel.test.jsx` (tablist a11y, mounted-hidden
      tabpanels survive a tab switch, always-visible honesty footer, Study
      Explorer's actionable empty state naming `download_history.py`/
      `build_cache_nautilus.py`/Books-Build).
- [x] 4.10 Test gate: `cd frontend && npm test && npm run typecheck` — BOTH
      green (811/811 tests across all 76 files, incl. the 2 new SPE test
      files; `tsc --noEmit` exit 0, no errors).

## Batch 5: Remaining Studies (A, C, D, E, F)

- [x] 5.1 `backend/probability/features/session_structure.py`: ON/IB/gap
      windows shared by A/C/D. (Also `backend/probability/snapshot_utils.py`
      — Snapshot type + OHLC read helpers split out of `events/detector.py`
      so session_structure.py can share them without a circular import.)
- [x] 5.2 `backend/probability/studies/overnight.py` (Study A): ONH/ONL
      break≥1/only-one/both, failed-ONL→touch-ONH (symmetric).
- [x] 5.3 `backend/probability/studies/initial_balance.py` (Study C):
      P(break) + P(extend 0.5×/1×/1.5×/2×) by direction; verify calendar
      override (IB=30m) re-keys cells (Requirement "Calendar override
      changes windows") — `runner.build_book()` gained a `calendar_config`
      kwarg; `code_hash`/`book_id` now fold in `calendar_config` so an
      override never silently collides with the default-window book.
- [x] 5.4 `backend/probability/studies/gap.py` (Study D): gap/half-gap vs
      prior close, P(touch) by opening type.
- [x] 5.5 `backend/probability/studies/volatility_regime.py` (Study E):
      14-session volatility-normality baseline (`classify_volatility_regime`,
      reusable/study-agnostic) applied as an extra `vol_regime` stratum on
      top of Study A's overnight-break pipeline (documented Phase 1
      simplification — the "filters A-D cells" scenario is demonstrated
      concretely for Study A; C/D wiring is a natural follow-up, function
      itself has zero A-specific assumptions).
- [x] 5.6 `backend/probability/studies/seasonal.py` (Study F): reads klines
      directly (no look-ahead) via `DataLoader.load_klines_1m` (no lazy
      import needed — pandas/pyarrow only, no nautilus dependency),
      month/weekday (daily resample) + hour (hourly resample, pooled across
      days) buckets, non-VP/generic, honest `INSUFFICIENT_DATA` under thin
      history (tested: hour bucket reaches OK at 60 samples while
      month/weekday stay INSUFFICIENT_DATA in the SAME run — "fills in as
      history grows" proven, not just asserted), zero core-runner edits
      (Decision J extensibility proof — only a `runner.py` dispatch-table
      entry, no core logic changes).
- [x] 5.7 Extended `events/specs_phase1.py` (opening-context/outcome-key
      constants + EventSpecs for A/C/D; F's `hit_rate_positive` outcome key)
      and `outcomes/labels.py` (per-study label dataclasses/functions +
      shared `_mfe_mae_bps_from_reference`/`_time_to_first_touch_min_generic`
      engines, Study B's own `_mfe_mae_bps`/`_time_to_first_touch_min`
      refactored to delegate to them with IDENTICAL output — zero behavior
      change, verified by the full Study B test suite staying green).
      New `backend/probability/stats/aggregation.py`: generic
      `aggregate_boolean_cells()` generalizing Study B's own `aggregate_cells`
      (left untouched in `runner.py`) for base-filter shapes beyond a single
      `opening_context` key and N-dimensional strata beyond `volume_z_bucket`.
      `runner.py` gained a per-study MINER dispatch (`_STUDY_MINERS`) — the
      outer shell (date-range plumbing, RNG seeding, code/feature hashing,
      book assembly) stays one generic `build_book()` entry point; only the
      per-day/per-record mining differs by study (`_mine_study_{a,c,d,e,f}`).
      `_load_day_snapshots` (already lazy-nautilus-import, module-level) is
      reused by every new study's day-loop and is what test files monkeypatch
      directly for determinism/end-to-end tests.
      `live_context.py` extended: `onh`/`onl`/`opening_vs_on` populate live
      from the already-published `price_prev_high_daily`/`price_prev_low_daily`
      registry keys (disclosed via `on_basis="prior_full_utc_day"` — a
      documented superset of the offline miner's configurable overnight
      window); `ib_high`/`ib_low`/`gap`/`gap_price`/`half_gap_price`/
      `opening_type` are honestly `None` with `ib_basis`/`gap_basis=
      "unavailable_live"` — Phase 1 has NO live registry key isolating a
      first-60-minutes-only IB window or a retained prior-day close, and
      spec.md "Honest Data-Absence Handling" forbids fabricating an
      approximation for numbers this precise (documented follow-up hook,
      same field names ready for a future live indicator).
- [x] 5.8 `test_probability_study_a.py`, `_c.py`, `_d.py`, `_e.py`, `_f.py`
      covering each spec scenario, incl. Study E filtering and Study F thin
      history honesty. 53 new tests, all GREEN on first run.
- [x] 5.9 Test gate: `pytest backend/tests/test_probability_study_a.py
      backend/tests/test_probability_study_c.py
      backend/tests/test_probability_study_d.py
      backend/tests/test_probability_study_e.py
      backend/tests/test_probability_study_f.py` — 53/53 GREEN.
      `pytest backend/tests/test_probability_*.py` — 96/96 GREEN (zero
      regression on Batches 0-2's 43 tests). `pytest
      backend/tests/test_probability_*.py backend/tests/test_research_routes*.py`
      — 119/119 GREEN (zero regression on Batch 3's 23). Per-study
      determinism (byte-identical two-rebuild) verified end-to-end for A, C,
      D, E, F (this batch) in addition to B (0.5, unchanged, still green).

## Batch 5.5: Freshness + guard hardening

Implements the freshness decision (Engram "SPE book freshness: daily-close
refresh, cache+klines two-tier, not cache-dependent") + hardens the import
guard against `sys.modules` pollution in the full suite.

- [x] 5.5.1 `scripts/refresh_probability_books.py`: `.venv-nautilus` daily-
      close refresh orchestrator, idempotent. `compute_window()` resolves
      `date_to` = YESTERDAY (UTC), `date_from` = `--from` override or
      `--window-days` (default 180) back inclusive. `parse_studies_arg()`
      supports `all`/`B`/`A,C,D`. B1 (primary): `extend_cache()` invokes the
      EXISTING `scripts/build_cache_nautilus.py --allow-partial` as a
      subprocess (list-form argv, never a shell string, never `--force`) —
      idempotent/read-only for already-cached days, so it never locks or
      deletes cache files and is safe alongside a concurrently running
      cache build. ANY extend failure (non-zero exit, subprocess
      exception/timeout, or a race) is caught, logged as a WARNING, and
      NEVER aborts the refresh — falls through to B2. B2 (fallback): no new
      code — reuses each study's ALREADY-HONEST per-day degrade already
      built into `runner.build_book()` (Study B's klines-VP synthetic
      snapshot for an uncached D-1; Studies A/C/D/E's honest day-skip;
      Study F's direct klines read, no cache at all). `refresh_study()`
      does a FULL deterministic rebuild per study over `[date_from,
      date_to]` (Decision D — never an incremental append-merge) and
      writes via the existing immutable `book_store.save_book()` (previous
      books kept, re-save of identical content is a no-op — idempotent
      end-to-end). `--dry-run` prints the resolved plan (window, studies,
      cache-extend decision) and performs ZERO subprocess calls / book
      builds / writes. Prints a JSON summary per study: `book_id`,
      `data_range`, `built_at`, `n_cells` (OK vs INSUFFICIENT_DATA), and a
      best-effort READ-ONLY `cache_days`/`non_cache_days` diagnostic
      (reuses `runner._load_day_snapshots` directly — no new cache-reading
      code path; `None`/`None` for Study F, which never touches the cache).
- [x] 5.5.2 Import-guard hardening:
      `backend/tests/test_research_routes_import_guard.py` rewritten to run
      the import + `sys.modules` assertion in a CLEAN SUBPROCESS
      (`subprocess.run([sys.executable, "-c", <snippet>], cwd=<repo root>,
      env={PYTHONPATH: <repo root>})`) instead of inline. Root cause fixed:
      the assertion inspects PROCESS-GLOBAL `sys.modules`, so running it
      inline made the result depend on test ORDER within the whole
      `backend/tests/` suite — an unrelated file that imports
      `nautilus_trader` earlier in the SAME pytest session (documented in
      Batch 5 apply-progress: `test_publisher_snapshot.py` triggers
      `scripts.run_live_nautilus`'s module-level `nautilus_trader` import
      before failing on an unrelated pre-existing bug) permanently
      pollutes `sys.modules` for the rest of that process. A subprocess
      gets a fresh interpreter with an empty `sys.modules`, so the result
      depends ONLY on `backend.api.research_routes`'s own import graph —
      deterministic in isolation AND inside a full-suite run. Confirmed:
      passes alone, passes combined with `test_publisher_snapshot.py`
      (which still errors on its own unrelated pre-existing
      `ModuleNotFoundError: backend_nautilus.live` bug — untouched by this
      batch), and passes in the full `pytest backend/tests` run.
- [x] 5.5.3 Vintage helper: confirmed `book_store`/`runner.build_book()`
      already stamp `data_range` (`"{date_from}_{date_to}"`) and `built_at`
      (`f"{date_to}T23:59:59+00:00"`, no wall-clock) on every
      `ProbabilityBook` (Batch 1/2). `frontend/src/components/
      setupProbability/BookMeta.tsx` (Batch 4) already derives
      `last_data_date` client-side from `data_range`'s trailing component
      (`parts[parts.length - 1]`) for its vintage badge — no backend schema
      change needed; a dedicated `last_data_date` field would be redundant
      with `data_range`'s already-unambiguous `YYYY-MM-DD_YYYY-MM-DD`
      format (documented in `BookMeta.tsx`'s own module docstring). No
      files changed for this task — verification-only.
- [x] 5.5.4 New `backend/tests/test_refresh_probability_books.py`: window/
      yesterday-boundary math (today→yesterday, `--from` override, month
      boundary, degenerate `window_days`/`--from` rejects),
      `--studies` parsing (`all`/single/comma-list), B1
      success/nonzero-exit/subprocess-exception/timeout (all degrade
      without raising, never pass `--force`), B2 honest fallback
      (`_load_day_snapshots` mocked to `[]` — Study B still produces a
      valid all-`INSUFFICIENT_DATA` book; Study F's cache probe correctly
      reports `None`/`None`), book-write + summary fields, idempotent
      re-run (same `book_id`/path, no error), `--dry-run` (zero subprocess/
      build calls, JSON plan on stdout), and an end-to-end `main()` run
      where B1 fails but the refresh still completes (exit 0) for all 6
      studies. 23/23 GREEN on first run. NO real cache/`.venv-nautilus`
      subprocess is ever spawned by this test file (`subprocess.run`
      monkeypatched throughout).
- [x] 5.5.5 Test gate: `pytest backend/tests/test_refresh_probability_books.py`
      — 23/23 GREEN. `pytest backend/tests/test_research_routes_import_guard.py`
      — GREEN in isolation. `pytest backend/tests/test_publisher_snapshot.py
      backend/tests/test_research_routes_import_guard.py` (deliberately
      combined with the file documented to pollute `sys.modules`) — import
      guard still GREEN (the 5 pre-existing `test_publisher_snapshot.py`
      failures are unchanged/unrelated). `pytest backend/tests -k
      "import_guard or refresh or probability"` — 122/122 GREEN. Full
      `pytest backend/tests` (1798 tests, +23 vs Batch 5's 1775) — **1794
      passed, 4 failed** — the import guard is now GREEN in this run (was
      the 5th red test in Batch 5's full-suite run; fixed by this batch).
      The remaining 4 failures are the SAME pre-existing, unrelated bugs
      documented in Batch 5 apply-progress (`test_exit_policy_enforcement.py`
      x3 + `test_publisher_snapshot.py::test_snapshot_keys_present`, all
      traced to `scripts/run_live_nautilus.py:2951`'s pre-existing
      `_PublisherThread` object has no attribute `_node` bug) — confirmed
      untouched by this batch, zero new regressions.

## Batch 6: Docs

- [x] 6.1 `docs/SETUP_PROBABILITY_ENGINE.md`: what SPE is/is not (never
      feeds Signal Engine/bots/AI→signals), prior-day VP→`vah_1D` mapping,
      session defaults (UTC day, IB 60m), how to build books (CLI + API
      job), how to read P̂/N/CI/status, how to add a study (registry
      pattern via Study F), Dalton-80%-is-measured note (no hardcoded
      folklore stat). Also documents the daily-close refresh runbook
      (`scripts/refresh_probability_books.py`, Windows Task Scheduler
      ~00:15 UTC, B1/B2 two-tier, vintage/staleness badge) and adds one
      table row to the project root `CLAUDE.md` docs index.

## Batch 8 — klines-primary pivot (owner-approved design pivot, post-JD-Round-1)

Owner-approved DESIGN PIVOT: klines_1m becomes the PRIMARY data spine
(mirrors the reference author's OHLC-only method — prior-day + session/
overnight High/Low/Open/Close over a multi-year sample); the Cribado tick
cache is demoted to an OPTIONAL order-flow enrichment layer, opt-in via
`source="klines+flow"`/`--enrich-flow`, never the default. Rationale + full
scope: `design.md` §2 Decision B (REVISED below). All JD Round 1 fixes
(live_prior_day_vp sourcing, path sanitization, DEGRADED, window filter, gap
epsilon, tie-break) preserved unchanged — zero regression on the 168
pre-Batch-8 tests.

- [x] 8.1 New `backend/probability/features/klines_spine.py`: owns
      klines-only logic — `klines_to_5m_snapshots()` (aggregates 1m klines
      into close-stamped 5m OHLC `Snapshot`s, drops any incomplete tail
      bucket, never fabricates from partial coverage),
      `resolve_vp_levels_from_klines()` (VP purely from klines via
      `VolumeProfileCalculator.seed_trade_based`+`get_vp_levels("1D")`,
      REUSED not forked), `load_day_snapshots_from_klines()` (full-day
      bar-level spine + VP merged onto the LAST bar, mirroring the Cribado
      convention so `events/detector.py::resolve_prior_day_vp` works
      UNCHANGED), `merge_cache_flow_onto_klines()` (optional enrichment:
      klines stays the spine, cache fields layered onto matching
      timestamps only). `features/volume_profile.py`'s
      `_resolve_from_klines_fallback` refactored into a thin delegating
      wrapper (zero behavior change, DRY).
- [x] 8.2 `runner.py`: `_resolve_day_snapshots()` new single dispatch point
      (`source="klines"|"cache"|"klines+flow"`); `_resolve_d_minus_1_snapshots`
      gained a `source` param (default `"cache"` for direct-caller backward
      compat — `build_book()` always passes its own resolved `source`
      explicitly); `_build_day_event`/`_build_overnight_event`/
      `_build_ib_event`/`_build_gap_event`/`_resolve_vol_regime_bucket`/
      `_resolve_live_prior_day_vp` all source-aware now, threading through
      every `_mine_study_{b,a,c,d,e}` (Study F unaffected — always
      klines-direct, Decision J). `build_book(source="klines")` is the NEW
      DEFAULT (was implicitly cache-first before). `source` folded into
      `_compute_code_hash` (Study F pinned to a fixed label — `source` has
      zero effect on its mining) so a klines-only and a klines+flow book
      over the identical range never silently collide under one `book_id`.
      Honest `global_notes` entry per `source` (klines-derived VP labeled
      as an APPROXIMATION vs cache tick-exact, confirmation stratum
      labeled unavailable without enrichment).
- [x] 8.3 `scripts/build_probability_book.py`: `--source`
      (`klines`/`cache`/`klines+flow`, default `klines`) + `--enrich-flow`
      shorthand for `--source klines+flow`.
- [x] 8.4 `scripts/refresh_probability_books.py`: new `refresh_klines()`
      (B0, NEW DEFAULT primary — invokes the EXISTING
      `scripts/download_history.py --mode fast` as a list-form subprocess,
      never raises, degrades to B2 on any failure); `extend_cache()` (the
      old B1) demoted to OPTIONAL, only attempted with `--enrich-flow`;
      `refresh_study()` gained a `source` param; `--no-cache-extend`
      replaced by `--no-klines-refresh` (skip B0) + `--enrich-flow` (opt
      into B1 + `source="klines+flow"`); dry-run plan JSON reports
      `source`/`klines_refresh_planned`/`enrich_flow_planned`.
- [x] 8.5 Preserved ALL JD Round 1 fixes unchanged: verified via the full
      168-test pre-Batch-8 suite staying green (with `source="cache"`
      explicitly added to the ~10 call sites that monkeypatch
      `_load_day_snapshots` to exercise the legacy cache path — the
      DEFAULT changed, the cache path itself did not).
- [x] 8.6 Tests: updated `test_probability_study_{b,a,c,d,e}.py` +
      `test_probability_determinism.py`'s cache-path call sites (`source=
      "cache"` added where `_load_day_snapshots` is monkeypatched); new
      `backend/tests/test_probability_klines_primary.py` (10 tests) —
      Study B AND Study C (structure study) build valid books from klines
      ALONE (no cache), confirmation stratum honestly unavailable without
      enrichment and present WITH `source="klines+flow"`, `source` changes
      `book_id`, determinism holds on the klines path, no-look-ahead holds
      (incomplete tail bucket dropped, VP resolver only ever requests ONE
      day, D-1's VP never touches D's bars); rewrote/extended
      `test_refresh_probability_books.py`'s B0/B1 sections (5 new
      `TestRefreshKlines` tests + updated dry-run/end-to-end assertions
      for the new default).
- [x] 8.7 Docs: `design.md` §2 Decision B updated in place (klines-primary,
      cache-optional) with a "REVISED (Batch 8)" note; `docs/
      SETUP_PROBABILITY_ENGINE.md` §2 rewritten (data-tier table, honesty
      labeling), §5 CLI flags (`--source`/`--enrich-flow`), §6 runbook
      (B0 klines refresh default, B1 opt-in enrichment).
- [x] 8.8 Test gate: `pytest backend/tests -k "probability or research or
      refresh or import_guard"` — **185/185 GREEN** (168 pre-Batch-8 +
      17 new/changed, zero regression). Import-guard GREEN (subprocess
      isolation unaffected — `klines_spine.py`/`data_loader.py` confirmed
      nautilus-free at import time). No-look-ahead GREEN. Determinism
      GREEN (both the pre-existing cache-path test — now implicitly
      exercising the klines default — and the new klines-explicit test).
      **A full Probability Book can now be built from klines_1m ALONE —
      no tick cache required — for every study.**

## Phase 7: Full Gate (blocking, final task before merge)

> Gate run executed 2026-08-06 from an isolated worktree on `origin/master`.
> The worktree has no `.env` (gitignored), and `backend/config.py::Settings`
> requires `BINANCE_API_KEY`/`BINANCE_API_SECRET` at IMPORT time, so the backend
> rows below were run with dummy placeholder credentials. No network is touched
> by these tests; no real secret was copied into the worktree.

- [x] 7.1 `pytest backend/tests/test_probability_*.py
      backend/tests/test_research_routes*.py` — all green (default venv).
      **252 passed** in 4.02s.
- [x] 7.2 Nautilus-venv pytest for the `features/volume_profile.py` cache
      adapter (§6 "Nautilus venv" row) — green. `test_volume_profile.py` +
      `test_probability_features_volume_profile.py`: **10 passed**.
- [x] 7.3 `cd frontend && npm test && npm run typecheck` — all green.
      **98 test files / 976 tests passed**; `tsc --noEmit` clean.
      NOTE: `npm run lint` is NOT part of this gate and is **red on master**
      (80 problems / 55 errors), pre-existing and unrelated to this change.
- [x] 7.4 Static import-graph scan confirms zero `signals/`/
      `backend_nautilus/signals/` imports from `backend/probability/` or
      `research_routes.py`. Scan returned no matches — isolation from the
      Motor de Señales holds.
- [x] 7.5 Merge `feat/setup-probability-engine` → `master` in one step
      (`size:exception`, locked delivery strategy). Already on `master`:
      `backend/probability/` is present and the SPE commits landed
      (`a76414b`, `90e8af3`, `9752f27`). The gate rows above were therefore
      run retroactively to confirm the merged state, not to authorize it.
