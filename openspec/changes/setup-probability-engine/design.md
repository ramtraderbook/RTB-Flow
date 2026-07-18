# Design: Setup Probability Engine (SPE) — Phase 1

Sections are numbered (§N) so code/tests/tasks can cite them, mirroring the
Paso 6 convention (`design.md §N`).

## §1 Technical Approach

One additive Python package, `backend/probability/`, importable from BOTH venvs,
with a hard internal import boundary: the **miner path** (runner + CLI) may
touch the Cribado Nautilus cache on `.venv-nautilus`; the **presenter path**
(FastAPI router + live context) reads only finished JSON books and the Legacy
live registry on the default venv, and MUST NOT transitively import
`nautilus_trader`. Books are immutable JSON artifacts + a SQLite metadata index.
The UI clones the proven RobustnessPanel composition. Zero new VP math, zero
touches to indicators/replay/signal_engine.

> Refinement vs proposal: the proposal placed the engine in
> `backend_nautilus/research/`. Design moves it to `backend/probability/`
> (Decision A) — the isolation guarantee is enforced by an import boundary +
> guard test, not by directory tree. Frontend naming is also refined:
> `pages/SetupProbabilityPage.tsx` + `components/setupProbability/*`.

**Nautilus integration precision (config rule):** SPE instantiates NO actors,
no instruments, no `BacktestEngine`, no `SimulatedExchange`. Its only Nautilus
contact is deserializing finished `DayCache` pickles via
`backend_nautilus/backtest/cache.py` inside the runner code path.

### Component diagram

    ┌────────────────────── .venv-nautilus (offline) ──────────────────────┐
    │ scripts/build_probability_book.py (CLI)                              │
    │   └─ probability/runner.py ── lazy import ──► features/volume_profile│
    │        │                                        ├─ CacheStorage.load │
    │        │                                        └─ klines fallback   │
    │        ├─ events/ ─ outcomes/ ─ studies/{registry + A..F}            │
    │        └─ stats/ ─ calendar.py ─► book_store.py (write JSON+SQLite)  │
    └──────────────────────────────────────────────────────────────────────┘
                     │ immutable JSON books (data/probability_books/)
    ┌────────────────▼───────────── default venv (live) ───────────────────┐
    │ backend/api/research_routes.py (/api/research)                       │
    │   ├─ book_store.py (read-only, stdlib/pandas)                        │
    │   ├─ live_context.py ◄── Legacy registry snapshot (app state)        │
    │   └─ build job: subprocess spawn of the CLI on .venv-nautilus        │
    │ frontend: SetupProbabilityPage ─ Scenario Board / Study Explorer     │
    └──────────────────────────────────────────────────────────────────────┘

## §2 Architecture Decisions

| # | Decision | Choice | Rejected | Rationale |
|---|----------|--------|----------|-----------|
| A | Package location + venv split | Single `backend/probability/` package; nautilus-touching code (`features/volume_profile.py` cache path) imported ONLY by `runner.py`/CLI via **lazy import inside the runner code path**; `book_store.py` + `live_context.py` + `stats/` stay pure stdlib/pandas; import-guard test asserts `research_routes` module graph is nautilus-free | (a) `backend_nautilus/research/` per proposal; (b) two packages split across trees | Presenter needs shared types/book_store on the default venv; a package under `backend_nautilus/` would force duplication or cross-tree imports. Boundary-by-test beats boundary-by-directory and keeps one source of truth |
| B | Data source | **REVISED (Batch 8, owner-approved pivot):** `klines_1m` is the PRIMARY spine (`backend/probability/features/klines_spine.py`), default `source="klines"` in `runner.build_book()`. `klines_to_5m_snapshots()` aggregates 1m klines into close-stamped 5m OHLC `Snapshot`s (drops any incomplete tail bucket — never fabricates); prior-day VP = `VolumeProfileCalculator.seed_trade_based`+`get_vp_levels("1D")` over klines, merged onto the day's LAST bar (mirrors the Cribado convention so `resolve_prior_day_vp` needs zero changes). The Cribado tick cache (`CacheStorage.load(date)→DayCache`, `resolve_nautilus_cache_context`+`CacheKey.from_context`, unchanged mechanics) is now OPTIONAL order-flow ENRICHMENT — `source="klines+flow"` layers tick-exact VAH/VAL/VPOC + `volume_z`/`delta_z` confirmation onto matching klines bars (`merge_cache_flow_onto_klines`) only where a day is ALSO cached; `source="cache"` (legacy pre-pivot) keeps the original cache-first-klines-fallback path for backward compatibility. Neither klines nor cache available for a day → `INSUFFICIENT_DATA`, never fabricated. `source` folds into `code_hash`/`book_id` (mirrors the `calendar_config` fold-in) so different sources over the same range never silently collide. Rationale: the reference author computes intraday level/structure probabilities from OHLC (prior-day + session/overnight H/L/O/C) over a multi-year sample, NOT tick order-flow — klines gives years of cheap, fast-refreshing history; order-flow is only needed for the optional confirmation stratum. | (Original, pre-pivot) Cribado cache as the primary source with klines as fallback only for VP; forking VP math into SPE; rebuilding cache on demand | Cache-primary meant a full book needed the ~20-30min tick-cache to be current for freshness; klines-primary gives years of history + seconds-fast daily refresh + larger N, matching the reference method. Cribado snapshots still carry tick-exact `vah_1D/val_1D/vpoc_1D` + cvd/delta per 5m — retained as OPTIONAL enrichment, never forked, never required. Read-only: never rebuilds/locks the cache |
| C | Stats | Wilson score interval net-new in `stats/proportion.py`, using stdlib `_norm_cdf`/`_norm_ppf` ported/imported from `backend_nautilus/analysis/stats/dsr.py` (no scipy). Wilson default for binary outcomes; bootstrap CI optional toggle. Add-one smoothing for event p-values (pattern `montecarlo.py:143`) so p is never exactly 0/1 | scipy dependency; Wald interval | No new deps in either venv; Wald misbehaves at small N/extreme p̂ — exactly SPE's regime; smoothing prevents fabricated certainty |
| D | Determinism | `np.random.SeedSequence(seed).spawn` per study, mirroring `backend_nautilus/analysis/runner.py:122` `_RNG_STREAM_INDEX`; bit-stable sorts; `code_hash` stamped into `book_id` | Global `np.random.seed` | Per-study streams keep results stable when studies are added/reordered; rebuild must be byte-identical (success criterion) |
| E | No-look-ahead | Event timestamps = sim-time / snapshot `timestamp_ms`; UTC day boundary = `now_ms // 86_400_000`; features freeze strictly ≤ event ts. Reference impl: `backend/ai_analysis/percentiles.py` (self-exclusion + warmup guard). `volume_{tf}_zscore` is a published registry key (reuse); delta z-score has NO registry key **by design** → derive read-only from `delta_history_{tf}` in `features/flow_volatility.py` | New `delta_zscore` registry key; local-tz sessions | Adding a registry key would touch the indicator pipeline (non-goal, fidelity). UTC-day is the locked product default (session windows config-driven) |
| F | Book storage | Immutable JSON under `data/probability_books/{study_id}/{book_id}.json` (gitignored); `book_id = f"{study_id}__{data_range}__{code_hash[:8]}"`; SQLite metadata index in `backend/storage/database.py` mirroring `ai_analysis_history` (add `CREATE_PROBABILITY_BOOKS` constant, register in `_create_tables` loop, save/load/prune methods). Manual on-demand builds; previous books kept | Books inside SQLite blobs only; auto-refresh | JSON artifacts are the venv-neutral contract between miner and presenter; index gives cheap list/latest queries; keeping old books = comparability across data ranges/code versions (locked product decision) |
| G | API | `APIRouter(prefix="/api/research", tags=["research"])`; module-global `_app_state` + `set_research_components()` injector (mirror `generator_routes.py:154`); registered `backend/main.py` ~:1864, injected in lifespan ~:1634. `POST /books/build` uses the `_CacheJob`+`_JOBS`+async `_watch()` pattern (`backend/api/cache_routes.py:42-113,479-535`), **spawning `build_probability_book.py` on `.venv-nautilus` via subprocess** so the default-venv API never imports nautilus. Pydantic bodies for POSTs, plain dicts for GETs | In-process build; Celery/queue | Subprocess is the already-hardened repo pattern for exactly this venv split; in-process is impossible (wrong venv) |
| H | Live context | `live_context.py` reads today's `vah_1D/val_1D/vpoc_1D` + `volume_{tf}_zscore` + delta from the Legacy live registry via app state / scheduler snapshot; classifies opening context; matches open cells from the **latest book per study**; returns scenarios with `confirmation-pending`/`confirmed` flags; degrades honestly on stale snapshot (staleness surfaced, never guessed) | Presenter recomputing features from raw data | Registry values are the same ones a human sees live — no second code path, no fidelity surface |
| I | Frontend | Mirror `frontend/src/components/robustness/RobustnessPanel.tsx` composition (tablist, mounted-hidden tabpanels, `JobLifecyclePanel` for build jobs, `WfoFoldsTable`/`VerdictBadge` patterns for tables/badges). Page wrapper like `RobustnessPage.tsx`; route in `App.tsx`; nav in `Header.tsx` (fresh accent hex, unused); `setupProbabilityTheme.ts` copying `robustnessTheme.ts`; numbers via `utils/format.ts`; hook `useSetupProbability` (fetch via `API_BASE`; clone `useRobustnessJob` only for the build job) | New UI framework/patterns | Proven, tested composition; style-guide compliant; European format mandatory |
| J | Extensibility | `StudyDefinition` dataclass (`id, family, version, description, required_features, event_spec, outcome_specs, strata, min_n, lookback_policy, no_lookahead_rules`) + `studies/registry.py`; Study F (seasonal) is the plug-in proof — no core runner edits to add a study | Hardcoded per-study runners | Phase 1 ships 6 study families; the registry is what keeps A–F uniform and future studies cheap |

Locked product decisions carried from proposal (not re-decided here): UTC-day
default session with config-driven windows; `min_n` default **50**; manual
on-demand builds keeping previous books; Study F honest under thin data; live
board degrades honestly.

## §3 Module Layout & Import Boundary (venv safety)

`backend/probability/`: `__init__.py`, `calendar.py` (UTC day/session
boundaries), `stats/proportion.py` (Wilson + bootstrap), `stats/descriptives.py`
(mean/std/percentiles), `features/base.py`, `features/klines_spine.py`
(Batch 8 — PRIMARY klines-only spine: 5m OHLC aggregation, klines-VP,
optional cache-flow merge), `features/volume_profile.py` (thin
cache-first-klines-fallback wrapper, legacy `source="cache"` path + delegates
its klines math to `klines_spine.py`), `features/session_structure.py`
(ON/IB/gap), `features/flow_volatility.py` (vol/delta z), `events/detector.py`,
`events/specs_phase1.py`, `outcomes/labels.py`, `studies/registry.py`,
`studies/vp_prior_day.py`, `studies/overnight.py`, `studies/initial_balance.py`,
`studies/gap.py`, `studies/volatility_regime.py`, `studies/seasonal.py`,
`runner.py`, `book_store.py`, `live_context.py`.

Import rules (enforced by test):

    ALLOWED  runner.py / CLI ──(lazy, inside function body)──► features/volume_profile.py cache path ──► backend_nautilus.backtest.cache
    FORBIDDEN research_routes.py │ live_context.py │ book_store.py │ stats/* ──► anything importing nautilus_trader

How the leak is avoided: `features/volume_profile.py` performs its
`backend_nautilus` imports **inside the cache-adapter function body** (lazy),
so importing the module itself is safe; `runner.py` is the only caller of that
code path and is itself only imported by the CLI. `research_routes.py` and
`live_context.py` import only `book_store`, `stats`, `calendar`. Guard test:
import `backend.api.research_routes`, then assert no `sys.modules` key starts
with `nautilus_trader`.

## §4 Data Flow

**Offline mine → book:**

    CLI --study B --from D1 --to D2 --seed S
      → runner: for day D in range:
          CacheStorage.load(D-1) → last snapshot → prior-day VAH/VAL/VPOC
          CacheStorage.load(D)   → 5m snapshots (ohlcv, cvd/delta, volume_z)
          (miss → klines fallback via DataLoader+VolumeProfileCalculator;
           miss → day marked INSUFFICIENT_DATA, never fabricated)
          events/detector (specs_phase1) → outcomes/labels (freeze ≤ event ts)
      → stats (Wilson, N, optional bootstrap; SeedSequence(S).spawn per study)
      → book_store.write: data/probability_books/{study_id}/{book_id}.json
        + SQLite index row (range, code_hash, config, created_at)

**Serve → UI:** `GET /api/research/books` (index) → `GET /books/{book_id}`
(JSON passthrough) → Study Explorer tables (P̂ + N + CI always together;
`INSUFFICIENT_DATA` cells render as honest empty state, never a number).

**Build job:** `POST /books/build` → `_CacheJob` spawns
`.venv-nautilus/Scripts/python.exe scripts/build_probability_book.py …` →
async `_watch()` polls → `GET /jobs/{id}` → UI `JobLifecyclePanel`.

**Live path:** `GET /api/research/scenarios` → `live_context.py` reads registry
snapshot → classify opening context (inside VA / above VAH / below VAL / gap
type / vol regime) → match open cells in latest book per study → scenarios with
`confirmation-pending|confirmed` + freshness; stale snapshot → explicit
`degraded: true`, matching cells withheld.

## §5 File Changes

| File | Action | Description |
|------|--------|-------------|
| `backend/probability/**` (§3 list) | Create | Engine package, boundary per §3 |
| `scripts/build_probability_book.py` | Create | CLI, `.venv-nautilus`, read-only mining |
| `backend/api/research_routes.py` | Create | `/api/research` router (Decision G) |
| `backend/main.py` | Modify | `include_router` ~:1864 + lifespan injection ~:1634 |
| `backend/storage/database.py` | Modify | `CREATE_PROBABILITY_BOOKS` + save/load/prune |
| `.gitignore` | Modify | `data/probability_books/` |
| `frontend/src/pages/SetupProbabilityPage.tsx` | Create | Page wrapper (RobustnessPage pattern) |
| `frontend/src/components/setupProbability/*` | Create | Scenario Board, Study Explorer, theme, hook `useSetupProbability` (+ co-located tests) |
| `frontend/src/App.tsx`, `Header.tsx` | Modify | Route + nav link (fresh accent hex) |
| `backend/tests/test_probability_*.py`, `test_research_routes.py` | Create | See §6 |
| `docs/SETUP_PROBABILITY_ENGINE.md` | Create | Operating doc + honesty rules |

## §6 Testing Strategy

| Layer | What | Approach |
|-------|------|----------|
| Unit (default venv) | Wilson/bootstrap/smoothing vs known values; calendar UTC boundaries; labels freeze ≤ event ts | Pure pytest, no data files |
| No-look-ahead | Prior-day VP = D-1 last snapshot only; feature-freeze | Synthetic DayCache-shaped fixtures (dict-level, no nautilus import) |
| Determinism | Same range+config+seed → byte-identical book | Build twice on fixture data, compare bytes |
| Import guard | `research_routes` graph nautilus-free | `sys.modules` assertion (§3) |
| Isolation | No import path SPE → `signals/`/`backend_nautilus/signals/` | Static import-graph assertion |
| Router contract | books list/get 404s, build-job lifecycle (stubbed subprocess), scenarios degraded state | pytest + TestClient, cache_routes test pattern |
| Nautilus venv | Cache adapter against a real/fixture DayCache pickle | nautilus-venv pytest |
| Frontend | Board/Explorer render, INSUFFICIENT_DATA empty state, European format, job panel | Vitest + RTL + `npm run typecheck` |

Strict TDD applies (config): RED tests per row before implementation.

## §7 Threat Matrix

Subprocess boundary exists (build job). Matrix rows: Documentation-like paths —
N/A (no file-classification/execution of user paths); Git repository selection /
Commit state / Push state / PR commands — N/A (no VCS automation). Additional
applicable case beyond the standard rows: **subprocess argument composition** —
CLI spawned as an argument list (no shell), interpreter path resolved like
`cache_routes._resolve_nautilus_python`, output scoped to
`data/probability_books/`; RED test asserts the assembled cmd is list-form,
contains the expected script path, and no user-controlled string reaches a
shell.

## §8 Migration / Rollout / Rollback

No migration. Fully additive rollback: remove router include + lifespan hunk in
`backend/main.py`, nav link + route, skip building books; SQLite table is
additive `CREATE TABLE IF NOT EXISTS`; gitignored artifacts deletable at will.
No pipeline changes → no cache rebuild on revert.

## §9 FIDELITY IMPACT STATEMENT

SPE is **read-only over published indicators and finished cache artifacts**. It
changes ZERO lines in the indicator pipeline, replay, cache build, or
signal_engine; it registers no actors and opens the cache read-only. Fidelity
backtest↔live is **unaffected**; the determinism obligation applies solely to
the book builder itself (Decision D). No code path exists from
`backend/probability/` or `/api/research` into `signals/` (tested, §6).

## §10 Open Questions

- [ ] Exact registry access point for `live_context.py` (app-state registry vs
      scheduler snapshot object) — resolve during apply against
      `backend/main.py` lifespan wiring; both are already available in-process.
- [ ] Size forecast is far beyond the 400-line budget → tasks phase MUST plan
      chained PR slices (core+stats → Study B MVP vertical → A/C/D/E → docs).
