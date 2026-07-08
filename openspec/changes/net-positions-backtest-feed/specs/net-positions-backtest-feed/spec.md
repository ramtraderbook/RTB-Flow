# Net Positions Backtest Feed Specification

## Purpose

Define how recorded top-trader position-ratio data is fed into `NetPositionsActor` during a
Nautilus backtest, and the contract for un-gating the 8 `net_*` indicators so they become
usable by the generator/catalog while `funding_*` stays removed. Scope: Nautilus backtest only.

## Requirements

### Requirement: Downloader For Top-Trader Position-Ratio History

The system MUST provide a downloader that fetches top-trader position-ratio history via
`rest_client.get_top_position_ratio_history` and writes it to
`data/{symbol}/net_positions/*.parquet`, wired into the existing history download CLI. The
downloader inherits Binance's ~30-day retention window for this endpoint; this is a documented
limitation, not a defect (same as the OI history feed).

#### Scenario: Downloader writes parquet files

- GIVEN a valid symbol and date range within the retention window
- WHEN the downloader runs
- THEN top-trader position-ratio rows are written to `data/{symbol}/net_positions/*.parquet`

### Requirement: As-Of Ordered Feed (No Lookahead)

The backtest MUST feed net-ratio rows to `NetPositionsCalculator` ordered by row timestamp. At
any given sim-time, ONLY rows with `timestamp <= current sim-time` MUST influence any published
`net_*` value. No row with a future timestamp (relative to current sim-time) may affect the
current output.

#### Scenario: Only past-and-present rows influence output

- GIVEN recorded net-ratio rows at `t1 < t2 < t3`
- WHEN the backtest advances sim-time to `t2`
- THEN `net_*` values published at `t2` reflect `t1` and `t2` only
- AND the row at `t3` does NOT influence the value published at `t2`

#### Scenario: Future row later becomes visible

- GIVEN the same rows at `t1 < t2 < t3`
- WHEN the backtest advances sim-time to `t3` or later
- THEN `net_*` values published from that point on MAY reflect `t3`

### Requirement: Incremental Cursor Draining

Rows MUST be drained incrementally via a monotonic cursor as sim-time advances, NOT
bulk-loaded up front into the calculator. Bulk loading (e.g. `seed_events()`) MUST be
restricted to test-only usage. The cursor MUST never re-process an already-drained row and
MUST never skip a row whose timestamp has been reached.

#### Scenario: Cursor advances monotonically

- GIVEN a loaded, timestamp-ordered sequence of net-ratio rows
- WHEN sim-time advances across multiple ticks
- THEN each row is drained into the calculator exactly once, in timestamp order
- AND no row is drained more than once
- AND no row whose timestamp has been reached is left undrained

### Requirement: Replay-Start Scoping (Cold Start)

Rows with `timestamp < replay_start_ms` MUST be dropped at load time so `net_*` starts cold
at the beginning of the replay window, matching live behavior. A row whose `timestamp` is
exactly equal to `replay_start_ms` MUST be kept (inclusive boundary).

#### Scenario: Pre-replay-start rows dropped

- GIVEN recorded rows both before and after `replay_start_ms`
- WHEN the backtest loads data for a replay window starting at `replay_start_ms`
- THEN rows with `timestamp < replay_start_ms` are excluded from the feed
- AND `net_*` values published at the start of the replay reflect a cold state, not
  pre-window history

#### Scenario: Boundary row kept

- GIVEN a recorded row with `timestamp == replay_start_ms`
- WHEN the backtest loads data for that replay window
- THEN that row IS included in the feed

### Requirement: Graceful Behavior With No Data

When no net-position data exists for the backtest date range, all `net_*` keys MUST publish
`None` (unchanged from current behavior). The backtest MUST NOT error or halt due to missing
net-position data.

#### Scenario: Empty net-position data

- GIVEN a backtest date range with no recorded net-position rows
- WHEN the backtest runs to completion
- THEN every `net_*` key publishes `None` for the entire run

### Requirement: Deterministic Output

Given the same net-position data and the same backtest date range, `net_*` outputs MUST be
bit-identical across repeated runs. No wall-clock-derived state may influence the feed or the
published values.

#### Scenario: Repeat run produces identical output

- GIVEN a fixed net-position dataset and a fixed backtest date range
- WHEN the backtest is run twice with identical configuration
- THEN all published `net_*` values are bit-identical across both runs

### Requirement: Generator Un-Gating Consistency (net_ Only)

The 8 `net_*` keys MUST be un-removed from the generator catalog (`combinator.py`,
`semantic_catalog.yaml`) so strategies can reference them. `funding_*` and `next_funding_*`
keys MUST remain removed/absent from the catalog — this change does not affect them. The
existing combined removal test MUST be split so `net_` presence and `funding_`/
`next_funding_` absence are asserted independently.

#### Scenario: net_ indicators available in catalog

- GIVEN the generator catalog after this change
- WHEN a strategy YAML references a `net_*` indicator
- THEN the reference is accepted, not flagged as unsupported

#### Scenario: funding_ indicators stay absent

- GIVEN the generator catalog after this change
- WHEN a strategy YAML references a `funding_*` or `next_funding_*` indicator
- THEN the reference is still rejected/flagged as unsupported

## Non-Goals

- `funding_*` feed — blocked on a separate data-source decision (markPrice recorder vs 8h
  downloader).
- Live recording of net-position data — data is downloadable via REST; no recorder needed.
- Backtests beyond the ~30-day net-history retention window — inherent data limitation,
  documented, not solved by this change.
