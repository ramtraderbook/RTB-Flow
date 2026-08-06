# Proposal: Setup Probability Engine (SPE) — Phase 1

## Intent

Ramiro designs YAML strategies and reads market context by hand, but the system
has **no quantitative answer** to conditional auction-market questions like
"IF price opens inside the prior day's Value Area AND breaks VAH with confirmed
delta → what actually happened historically, with what sample size and
confidence interval?". Textbook numbers (e.g. Dalton's "80% rule") are folklore
until measured on OUR data. SPE closes that gap: a research layer that mines
historical BTCUSDT structure into versioned, deterministic **Probability Books**
(P̂ + N + Wilson CI per conditional scenario), plus a live presentation layer
that classifies the CURRENT session context and surfaces the matching book
entries. It is **research + human-read only** — it may later inform manual YAML
design, but it never feeds bots.

## Scope

### In Scope

- **Research engine package** (CANÓNICO side, `.venv-nautilus`):
  `backend_nautilus/research/` — event/feature types, UTC session calendar,
  Wilson-interval stats (net-new, stdlib `_norm_cdf`/`_norm_ppf` from
  `backend_nautilus/analysis/stats/dsr.py`; no scipy), extensible study
  registry, book builder, JSON book store.
- **Offline runner CLI** `scripts/build_probability_book.py` (`.venv-nautilus`):
  mines the Cribado Nautilus cache read-only (`CacheStorage.load(date)` →
  `DayCache.snapshots` values: `vah_1D/val_1D/vpoc_1D`, `ohlcv_5m_*`, `cvd_5m`,
  delta family). Never rebuilds or locks the cache; klines-VP fallback
  (`VolumeProfileCalculator.get_vp_levels("1D")`) for uncached days, else
  `INSUFFICIENT_DATA`.
- **Phase 1 study pack** (all end-to-end mine→book→API→UI):
  - **Study B (PRIMARY)** — prior-day Value Area: opening context (inside VA /
    above VAH / below VAL / inside prior range) → P(break one extreme),
    P(break both), P(VA walk end-to-end), optional volume_z/delta_z stratum.
  - **Study A** — overnight extremes ONH/ONL: break ≥1 / only one / both;
    failed-ONL→touch-ONH and symmetric.
  - **Study C** — Initial Balance (first 60m): P(break), P(extend 0.5×/1×/1.5×/2×)
    by direction.
  - **Study D** — gap / half-gap vs prior close: P(touch) by opening type.
  - **Study E** — dynamic volatility normality (14-session baseline of
    range/volume/delta) as confirmation filter for A–D.
  - **Study F** — seasonal/calendar template (October + any month/hour/weekday):
    mean return, hit-rate, year-by-year, CI — extensibility proof, non-VP.
- **FastAPI router** `backend/api/research_routes.py` (`/api/research`, DEFAULT
  venv, MUST NOT transitively import nautilus_trader): list/read book
  artifacts + live scenario classification from the Legacy registry snapshot
  (`vah_1D`, `volume_{tf}_zscore`; delta z derived read-only from
  `delta_history_{tf}` — no new registry key). Long builds via the
  `_CacheJob`+`_JOBS`+async `_watch()` pattern from `backend/api/cache_routes.py`.
- **Storage**: JSON books in `data/probability_books/` (gitignored) + metadata
  index table in `backend/storage/database.py` (mirror `ai_analysis_history`
  blob-in-column + prune pattern).
- **Frontend**: professional dark-theme research page (Scenario Board + Study
  Explorer) mirroring `RobustnessPanel.tsx` patterns; route in `App.tsx`, nav
  link in `Header.tsx` (fresh accent hex), European numbers via
  `frontend/src/utils/format.ts`, theme tokens like `robustnessTheme.ts`.
- Unit + contract tests (both venvs + Vitest) and `docs/SETUP_PROBABILITY_ENGINE.md`.

### Out of Scope (non-goals — merge-blocking constraints)

- **Any wiring into the Signal Engine, YAML auto-entry, bots, or
  AI-analysis→signals.** SPE is read-only research for a human. v1 never
  mutates bot decisions, silently or otherwise.
- **Hardcoded textbook probabilities.** All P̂ measured from our data; textbook
  figures appear only as post-measurement comparison footnotes.
- Ranking anything by Cribado PnL/WR — research P̂ is not Cribado PnL and not
  live edge; no promotion-ladder claims.
- Touching the indicator pipeline, replay, cache build, or signal_engine
  (fidelity backtest↔live stays untouched — SPE only READS published outputs).
- L2 book dependency (tape delta + volume z-scores suffice for Phase 1).
- Multi-symbol, intraday auto-refresh of books, alerting.

## Capabilities

### New Capabilities

- `setup-probability-engine`: conditional-probability research books (no
  look-ahead, deterministic rebuild, Wilson CI, INSUFFICIENT_DATA honesty),
  the `/api/research` read-only feed + live scenario classification, and the
  Scenario Board / Study Explorer UI surfacing rules — including the hard
  isolation guarantee from the Signal Engine.

### Modified Capabilities

- None. Additive; no existing spec's requirements change.

## Approach

Two-venv split is the backbone: the **miner** runs offline on `.venv-nautilus`
reading finished cache pickles (one `DayCache` per day; prior-day VP = last
snapshot of D-1, i.e. yesterday's FINALIZED profile — no forming-profile
look-ahead; every event freezes features strictly ≤ event timestamp; UTC day
boundary via `now_ms // 86_400_000`), and emits versioned JSON books stamped
with data range + config hash + code_hash, bit-stable sorts and
`np.random.SeedSequence(seed).spawn` seeding (mirroring
`backend_nautilus/analysis/runner.py`) so identical inputs rebuild identical
books. The **presenter** (Legacy FastAPI, default venv) never computes
research: it serves finished books and classifies the live context from
already-published registry keys. VP math is never forked — cache values first,
`VolumeProfileCalculator` fallback second, honest `INSUFFICIENT_DATA` third.
One shared study registry/runner/store/API/UI keeps studies A–F uniform and
extensible. Vertical slice first: core types/calendar/stats/book_store →
Study B end-to-end + live scenarios API + Scenario Board + Study F skeleton
(MVP) → then A/C/D/E → docs + tests green.

**Engine impact declaration (config rule):** research engine is CANÓNICO-side
(`backend_nautilus/research/`, offline only). LEGACY `backend/` is touched
only for the read-only presentation surface (router + `main.py` registration
~line 1864 / lifespan injection ~line 1634 + one SQLite index table) — the
documented necessity: Legacy FastAPI is the only live HTTP/registry surface.
**Fidelity impact: none** — no indicator, replay, cache-build, or signal code
path changes; determinism obligation applies to the book builder itself.

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend_nautilus/research/` | New | Engine package: types, calendar, Wilson stats, study registry, studies A–F, book builder/store |
| `scripts/build_probability_book.py` | New | Offline runner CLI (`.venv-nautilus`), read-only cache mining |
| `backend/api/research_routes.py` | New | `/api/research` router (default venv, zero nautilus imports): books, scenarios, build jobs |
| `backend/main.py` | Modified | Register router (~line 1864) + lifespan injection (~line 1634) |
| `backend/storage/database.py` | Modified | Probability-book metadata index table (+ prune) |
| `.gitignore` | Modified | `data/probability_books/` |
| `frontend/src/pages/` + `App.tsx` + `Header.tsx` | New/Modified | Research page, route, nav link (fresh accent hex) |
| `frontend/src/components/research/` | New | Scenario Board, Study Explorer, theme tokens (+ co-located tests) |
| `backend_nautilus/tests/` + `backend/tests/` + Vitest | New | Engine determinism/no-look-ahead/stats tests; router contract tests; UI tests |
| `docs/SETUP_PROBABILITY_ENGINE.md` | New | Operating doc: build, read, honesty rules |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| Look-ahead leaks in (prior-day VP, session windows) → inflated P̂ | Med | Feature-freeze rule ≤ event ts; prior-day VP = last D-1 snapshot only; dedicated no-look-ahead tests (pattern: `backend/ai_analysis/percentiles.py`) |
| Small-N cells presented as precise probabilities | Med | Wilson CI + N always shown together; min-N threshold → `INSUFFICIENT_DATA`, never fabricated precision |
| `research_routes.py` transitively imports nautilus_trader → breaks default-venv backend | Med | Router reads JSON artifacts only; import-guard test asserting no `nautilus_trader` in module graph |
| Runner collides with an in-flight cache build in another process | Med | Read-only open, skip-and-mark days that fail to load; never write/lock cache paths |
| SPE outputs creep into signal/bot decisions later | Low | Non-goal locked in spec; no code path from `backend_nautilus/research/` or `/api/research` into `signals/`; isolation test |
| Non-deterministic book rebuilds | Low | Seeded RNG (`SeedSequence.spawn`), bit-stable sorts, code_hash stamp; rebuild-twice determinism test |
| Scope explosion (6 studies + UI in one PR) | High | Vertical slice order fixed; chained PRs expected (core → Study B MVP → A/C/D/E → docs); tasks phase must forecast the 400-line budget |

## Rollback Plan

Fully additive. Revert removes the engine package, runner, router registration
(two localized `backend/main.py` hunks), the SQLite index table (additive
`CREATE TABLE IF NOT EXISTS` — legacy tables untouched), frontend page/route/
nav link, and gitignored artifacts (deletable at will). No indicator, cache,
replay, or signal code is touched, so no cache rebuild and zero fidelity
exposure on revert.

## Dependencies

- Cribado Nautilus cache coverage for the target range (aggTrades + klines_1m
  ~180 day files on disk NOW; a cache build may still be running — runner must
  tolerate partially built ranges via fallback/INSUFFICIENT_DATA).
- `.venv-nautilus` for the runner; default venv for the router (hard split).

## Success Criteria

- [ ] `build_probability_book.py` over a cached range emits a versioned JSON
      book; rebuilding with same range+config+code_hash is byte-identical.
- [ ] Study B answers its conditional questions with P̂ + N + Wilson CI;
      cells under min-N report `INSUFFICIENT_DATA` (no fabricated numbers).
- [ ] No-look-ahead test proves prior-day VP comes from D-1's finalized
      snapshot and features freeze ≤ event timestamp.
- [ ] `/api/research/*` serves books + live scenario classification on the
      DEFAULT venv; import-guard test shows zero `nautilus_trader` imports.
- [ ] Zero code path from SPE into `signals/`/`backend_nautilus/signals/`
      (isolation assertion) — Signal Engine behavior byte-identical.
- [ ] Scenario Board + Study Explorer render with European number format,
      dark theme tokens, honest empty/insufficient states; Vitest +
      `npm run typecheck` green.
- [ ] `pytest` (default scope) + nautilus-venv pytest for research tests green.
