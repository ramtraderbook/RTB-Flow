# Funding Reference Data Specification

## Purpose

Define the BTCUSDT USDT-M funding-rate reference table used by the
funding-settlement accrual (`backtest-funding-settlement`): the owner-run
downloader that fetches Binance `/fapi/v1/fundingRate`, the on-disk table
contract (8h UTC grid keys), and the loader's validation and fail-soft
posture. Unlike the committed maintenance-margin tier table, this is
historical market data (like aggTrades): gitignored, owner-fetched, and
legitimately ABSENT on a fresh clone.

## Requirements

### Requirement: Downloader Snaps fundingTime to the 8h UTC Grid

The downloader (`scripts/download_funding_history.py`) MUST fetch rows from
Binance `/fapi/v1/fundingRate` and snap each returned `fundingTime` to the
NEAREST 8h UTC grid point using pure integer arithmetic —
`snap = ((t + 14_400_000) // 28_800_000) * 28_800_000` — never float
rounding. It MUST validate the snap distance (`abs(t − snap)`) is at most
5 000 ms, MUST reject and flag any row beyond that tolerance (never silently
keep or silently snap a far-away timestamp), and MUST reject distinct rows
that snap to the same grid point (after deduping identical rows in the
idempotent merge). The SNAPPED grid timestamp is what is stored, under
`data/btcusdt/funding_rate/`. This is an owner-run network step (this
environment has no Binance network access — same class as the aggTrades
downloader).

#### Scenario: Jittered fundingTime is snapped to the grid

- GIVEN a raw API row with `fundingTime = …28800007` (millisecond jitter off
  the exact 8h multiple)
- WHEN the downloader processes the row
- THEN the stored `funding_time_ms` MUST be the exact 8h grid multiple
  computed by the integer snap formula, and the rate value MUST be stored
  verbatim

#### Scenario: Snap distance beyond tolerance is rejected

- GIVEN a row whose `fundingTime` is more than 5 000 ms from the nearest 8h
  grid point (indicating a Binance schedule change or corrupt data)
- WHEN the downloader validates the row
- THEN the row MUST be rejected and flagged in the script output, never
  silently kept nor silently snapped

#### Scenario: Duplicate rows snapping to the same grid point are an error

- GIVEN two non-identical rows whose timestamps snap to the same 8h grid
  point
- WHEN the downloader merges them
- THEN it MUST error rather than pick one silently (identical duplicate rows
  MAY be deduped first)

### Requirement: Snapping Is Not Interpolation

Snapping a timestamp MUST only normalize the KEY to the grid Binance itself
intends ("the 8h settlement at 00:00/08:00/16:00 UTC"); the rate VALUE MUST
be stored verbatim. The system MUST NOT fabricate a rate for any window that
has no source row (no interpolation, no default 0.0).

#### Scenario: No rate fabricated for an uncovered window

- GIVEN a table whose source data has a gap at one 8h grid point
- WHEN the table is built and later queried for that grid point
- THEN no row MUST exist for it and the lookup MUST return no rate (the
  consumer's missing-window policy applies), never a fabricated 0.0

### Requirement: Loader Hard-Validates the 8h Grid

The loader (`backend_nautilus/backtest/funding_rates.py`) MUST validate that
EVERY row's `funding_time_ms` satisfies `funding_time_ms % 28_800_000 == 0`
and MUST raise `FundingTableError` on any off-grid row. This both catches a
hand-edited or stale unsnapped table and fail-safes a future Binance
funding-interval change (e.g. 4h windows would land off the 8h grid → loud
disable, never silent half-modeling). Rate lookup MUST be exact-match on the
snapped grid keys (no tolerance logic in the hot path).

#### Scenario: Off-grid row raises FundingTableError

- GIVEN a provisioned table containing one row whose `funding_time_ms` is not
  an exact multiple of 28 800 000
- WHEN `load_table` runs
- THEN it MUST raise `FundingTableError`

#### Scenario: Exact-match lookup on a valid table

- GIVEN a valid snapped table containing a rate at grid point `b`
- WHEN `get_rate(b)` is called
- THEN it MUST return that rate exactly; a query for an uncovered grid point
  MUST return no rate (None)

### Requirement: Fail-Soft Posture — Absent vs Invalid

Both failure paths MUST be non-crashing (the consumer catches once and
disables funding accrual only — the run continues). The log posture MUST
distinguish the two states: file-not-found → INFO ("funding table not
provisioned; funding_modeled=False") because the gitignored table is
legitimately absent on a fresh clone; schema/sanity violation
(non-monotonic times, off-grid rows, implausible rate magnitude,
unparsable content) → CRITICAL via `FundingTableError`, because a
provisioned-but-broken table is genuine corruption.

#### Scenario: Missing file degrades at INFO, run continues

- GIVEN a fresh clone with no `data/btcusdt/funding_rate/` table
- WHEN a backtest with funding settlement enabled starts
- THEN the loader path MUST log at INFO (not CRITICAL), the run MUST NOT
  crash, and the run MUST report `funding_modeled = False`

#### Scenario: Invalid table degrades at CRITICAL, run continues

- GIVEN a provisioned table that fails schema/sanity/grid validation
- WHEN the strategy attempts to load it
- THEN `FundingTableError` MUST be raised, caught once, logged at CRITICAL,
  funding accrual disabled for the run (`funding_modeled = False`), and the
  backtest MUST otherwise complete normally
