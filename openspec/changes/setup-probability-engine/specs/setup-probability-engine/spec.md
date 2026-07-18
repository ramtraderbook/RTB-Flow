# Setup Probability Engine Specification

## Purpose

Read-only research layer that mines historical BTCUSDT structure (from the
Cribado Nautilus cache, klines fallback) into versioned, deterministic
Probability Books (P̂ + N + Wilson CI per conditional auction-market scenario)
and a live presentation layer classifying current session context. Never
feeds the Signal Engine, bots, or AI→signals.

## Requirements

### Requirement: Probability Book Schema

Every book MUST be a JSON artifact with: `book_id`, `study_id`,
`study_version`, `symbol`, `built_at`, `data_range`, `code_hash`,
`feature_hash`, `calendar_config`, `min_n`, `cells[]`, `global_notes`. Each
cell MUST carry `cell_key`, `filters`, `n`, `outcomes{p_hat, ci_low, ci_high,
method, n_success}`, `descriptives{mfe_bps, mae_bps, time_to_touch_min:
{mean, std, p50, p90}}`, `status` (`OK`|`INSUFFICIENT_DATA`|`DEGRADED`).

#### Scenario: Cell with sufficient sample renders full stats

- GIVEN a cell with `n >= min_n`
- WHEN the book is built
- THEN `status: "OK"` and `outcomes`/`descriptives` are fully populated

#### Scenario: Cell below minimum sample is marked honestly

- GIVEN a cell with `n < min_n`
- WHEN the book is built
- THEN `status: "INSUFFICIENT_DATA"` and no `p_hat` is fabricated

### Requirement: Wilson Score Confidence Intervals

The stats module MUST compute Wilson score intervals net-new via stdlib
normal helpers (mirroring `dsr.py`'s `_norm_cdf`/`_norm_ppf`); no `scipy`
dependency. `min_n` MUST be configurable (default 50). `n` MUST always
accompany `p_hat`.

#### Scenario: Wilson interval computed without scipy

- GIVEN `n_success=30`, `n=50`
- WHEN the CI is computed
- THEN `ci_low`/`ci_high` are returned using only stdlib math, `method:
  "wilson"`

#### Scenario: Below-threshold cell never shows false precision

- GIVEN `min_n=50` and a cell with `n=12`
- WHEN outcomes are serialized
- THEN `p_hat`/`ci_low`/`ci_high` are omitted or null and `status:
  "INSUFFICIENT_DATA"`

### Requirement: No-Look-Ahead Feature Freeze

Features and levels attached to an event at timestamp `ts` MUST use only data
with timestamp `<= ts`. Prior-day Value Area MUST resolve to D-1's last 5m
snapshot (finalized profile), never today's forming profile.

#### Scenario: Prior-day VP uses only finalized D-1 data

- GIVEN an event at `ts` on day D
- WHEN prior-day VAH/VAL/VPOC are attached
- THEN they equal D-1's last snapshot, independent of D's in-progress profile

#### Scenario: Feature freeze rejects future data

- GIVEN a candidate feature computed with data timestamped after `ts`
- WHEN a no-look-ahead test runs
- THEN it fails, proving the freeze boundary is enforced

### Requirement: Deterministic Book Rebuild

Rebuilding with the same data range, config, and `code_hash` MUST produce a
byte-identical book, using `SeedSequence.spawn` seeding and stable sorts.

#### Scenario: Two rebuilds are byte-identical

- GIVEN identical range/config/code_hash across two runs
- WHEN both books are diffed
- THEN they are byte-identical

### Requirement: Session and Calendar Configuration

The UTC calendar day (00:00 UTC) MUST be the default session boundary.
Overnight window, Initial Balance window (default first 60m), and gap
reference (prior UTC-day close) MUST be config-driven and user-editable — no
US-equities session hardcoded as universal truth.

#### Scenario: Default calendar uses UTC day boundary

- GIVEN no calendar override
- WHEN a book is built
- THEN session boundaries use `00:00 UTC` and IB defaults to the first 60m

#### Scenario: Calendar override changes windows

- GIVEN a `calendar_config` overriding IB length to 30m
- WHEN Study C runs
- THEN cells are keyed against the 30m IB, not the default

### Requirement: Study B — Prior-Day Value Area (Primary)

Study B MUST classify opening context (`INSIDE_PRIOR_VA`,
`ABOVE_PRIOR_VAH`, `BELOW_PRIOR_VAL`, `INSIDE_PRIOR_RANGE`) and measure
P(break one extreme), P(break both), P(VA walk end-to-end), with an optional
`volume_z`/`delta_z` confirmation stratum.

#### Scenario: Opening context maps to outcome cells

- GIVEN an open classified `ABOVE_PRIOR_VAH`
- WHEN Study B builds
- THEN cells report P̂/N/CI for break-one, break-both, and VA-walk outcomes

#### Scenario: Confirmation stratum narrows the cell

- GIVEN `volume_z` stratification enabled
- WHEN the book builds
- THEN separate cells exist per volume_z bucket for the same opening context

### Requirement: Secondary Study Pack (A, C, D, E)

| Study | Question |
|---|---|
| A | ONH/ONL: break ≥1 / only one / both; failed-ONL→touch-ONH (symmetric) |
| C | IB extension: P(break), P(extend 0.5×/1×/1.5×/2×) by direction |
| D | Gap/half-gap vs prior close: P(touch) by opening type |
| E | 14-session volatility-normality baseline as a confirmation filter for A–D |

Each MUST share the calendar, Wilson-CI, and schema requirements above.

#### Scenario: Study C reports IB extension probabilities

- GIVEN IB range computed for the session
- WHEN Study C builds
- THEN cells report P(break) and P(extend N×) per direction with N/CI

#### Scenario: Study E filters A–D cells

- GIVEN volatility classified normal/abnormal via the 14-session baseline
- WHEN Study E is applied to Study A/C/D cells
- THEN filtered cells report separate P̂/N/CI per volatility regime

### Requirement: Study F — Seasonal Template (Extensibility Proof)

Study F MUST read klines history directly (no look-ahead) and remain fully
functional under thin data: with ~180 days on disk, multi-year month studies
MAY mostly report `INSUFFICIENT_DATA`, but the study MUST compute correctly
as history accumulates, without code changes.

#### Scenario: Thin history yields honest INSUFFICIENT_DATA

- GIVEN ~180 days of klines and a multi-year October query
- WHEN Study F builds
- THEN most cells report `INSUFFICIENT_DATA` rather than a false P̂

#### Scenario: Study F is non-VP and generic

- GIVEN a month/hour/weekday configuration with no VA dependency
- WHEN Study F builds
- THEN it computes mean return/hit-rate/CI from klines alone

### Requirement: Manual On-Demand Book Builds

Book builds MUST be manual (CLI `scripts/build_probability_book.py` or
`POST /api/research/books/build` job), never intraday auto-refreshed.
Previous books MUST remain immutable and retrievable by `book_id`.

#### Scenario: Building a new book preserves prior books

- GIVEN an existing book `book_id=B1`
- WHEN a new build produces `B2`
- THEN `B1` remains unchanged and fetchable at `/books/B1`

#### Scenario: No auto-refresh occurs

- GIVEN the system is idle with no build request
- WHEN time passes
- THEN no new book is produced automatically

### Requirement: Research API Contract

`backend/api/research_routes.py` MUST expose `GET /api/research/studies`,
`/books`, `/books/{book_id}`, `/books/latest?study_id=`, `POST
/books/build`, `GET /live/context`, `/live/scenarios`,
`/cells/{study_id}/{cell_key}`. Every probability-bearing response MUST
include `p_hat`, `n`, `ci`, `status`, `study_version`, `data_range`,
`disclaimer`.

#### Scenario: Cell endpoint returns the full disclosure envelope

- GIVEN a valid `study_id`/`cell_key`
- WHEN `GET /cells/{study_id}/{cell_key}` is called
- THEN the response includes p_hat, n, ci, status, study_version,
  data_range, disclaimer

#### Scenario: Unknown book_id returns 404

- GIVEN a `book_id` with no matching artifact
- WHEN `GET /books/{book_id}` is called
- THEN it returns HTTP 404, not an empty/fabricated book

### Requirement: Signal Engine Isolation (Merge-Blocking)

SPE MUST NOT feed the Signal Engine, bots, or AI→signals through any code
path. `research_routes.py` MUST NOT transitively import `nautilus_trader`.
An import-guard test MUST enforce this.

#### Scenario: Import guard fails on a nautilus_trader leak

- GIVEN `research_routes.py`'s import graph
- WHEN the import-guard test inspects it
- THEN it fails if `nautilus_trader` appears anywhere in that graph

#### Scenario: No code path reaches signals/

- GIVEN the full SPE package and router
- WHEN an isolation test scans for imports of `signals/` or
  `backend_nautilus/signals/`
- THEN none are found

### Requirement: Live Scenario Classification and Freshness

`GET /live/context` and `/live/scenarios` MUST classify the current session
from the Legacy registry snapshot and MUST degrade honestly (stale badge or
no classification) when the snapshot is stale or WS reconnecting, mirroring
existing freshness UX.

#### Scenario: Fresh registry produces a live classification

- GIVEN a fresh registry snapshot
- WHEN `/live/scenarios` is called
- THEN it returns the matching book cells for the current context

#### Scenario: Stale registry degrades honestly

- GIVEN the registry snapshot is stale or WS is reconnecting
- WHEN `/live/context` is called
- THEN it returns a stale/no-classification state instead of a guess

### Requirement: Scenario Board and Study Explorer UI

The frontend MUST render a Scenario Board (cards with P̂/N/CI/status,
confirmation meters) and a Study Explorer (filter by study family, cell
detail with MFE/MAE histogram, year-by-year breakdown for seasonal cells),
an honesty footer, empty states, and European number format.

#### Scenario: Scenario card shows the full disclosure

- GIVEN a live-matched cell with `status: "OK"`
- WHEN the Scenario Board renders it
- THEN the card shows P̂, N, CI, and status using European number format

#### Scenario: INSUFFICIENT_DATA cell renders honestly

- GIVEN a cell with `status: "INSUFFICIENT_DATA"`
- WHEN Study Explorer renders its detail view
- THEN it shows an explicit insufficient-data state, never a fabricated P̂

### Requirement: Honest Data-Absence Handling

If a requested date range is not cached and no klines fallback exists, the
API MUST return an explicit error and the UI MUST show an empty state
instructing the user to run the download/cache scripts. The system MUST
NEVER invent numbers.

#### Scenario: Missing range returns an explicit API error

- GIVEN a build request for a range with no cache and no klines fallback
- WHEN `POST /books/build` runs
- THEN it returns an explicit error identifying the missing range

#### Scenario: UI shows actionable empty state

- GIVEN the API returned a missing-data error
- WHEN the Study Explorer renders
- THEN it shows an empty state naming `download_history.py`/
  `build_cache_nautilus.py` as next steps
