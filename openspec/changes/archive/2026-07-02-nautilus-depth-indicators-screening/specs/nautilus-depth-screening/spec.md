# Nautilus Depth Screening Specification

## Purpose

Define requirements for the first vertical slice porting Módulo 3.2 (Depth) to the canonical Nautilus engine, on the CORRECTED data model: `data/btcusdt/depth_snapshots/*.parquet` is $100-bucketed DOM aggregate data, not raw 20-level L2. Scope: a custom bucketed-depth data type, a converter, a depth loader, a single-stream DOM actor, and the DOM detector — proven via structural parity (on real data) and determinism, SCREENING-only.

## Requirements

### Requirement: Bucketed Depth Data Type and Conversion

The system SHALL provide a custom Nautilus data type `BucketedDepthSnapshot(Data)` (via `@customdataclass`, `from nautilus_trader.core.data import Data`) in `backend_nautilus/data/depth_data.py`, and a converter `bucketed_depth_from_df()` in `backend_nautilus/data/catalog_helpers.py` that builds one `BucketedDepthSnapshot` per parquet row from the RTB-owned depth parquet (82 columns: `timestamp, mark_price, bid_price_0..19, bid_qty_0..19, ask_price_0..19, ask_qty_0..19`). The system SHALL NOT use `OrderBookDepth10` for this data, and SHALL NOT truncate or drop any bucket: every bucket present in a row (up to 20/side) is carried into the object verbatim, since a "level" in this dataset is a $100 bucket, not a raw price rung.

#### Scenario: Snapshot converts with buckets carried verbatim

- GIVEN one depth parquet row with N bid buckets and M ask buckets (N, M ≤ 20)
- WHEN the converter builds a `BucketedDepthSnapshot`
- THEN the resulting object's `bid_prices`/`bid_qtys` and `ask_prices`/`ask_qtys` exactly match the row's bucket columns in order, with no bucket dropped, and `mark_price`/`ts_event` are populated from the row

#### Scenario: OrderBookDepth10 is never used for this data

- GIVEN a developer inspects `catalog_helpers.py` or the depth actor
- WHEN they check the data type on the depth path
- THEN they find `BucketedDepthSnapshot`, not `OrderBookDepth10`, and code/docs state the parquet source is bucketed DOM, not raw L2

### Requirement: Depth Loader Streaming

The system SHALL provide `load_depth`/`iter_depth` in `backend_nautilus/backtest/data_loader.py` that streams converted `BucketedDepthSnapshot` objects into the backtest engine (via `engine.add_data`) alongside the existing aggTrade replay, for the same symbol and date range.

#### Scenario: Depth and trades load for the same window

- GIVEN a date range with both aggTrades and depth parquet files present
- WHEN `iter_depth` and the existing trade loader both run for that range
- THEN both streams are available to the backtest engine for the same window, interleaved in simulation-time order via `ts_init` sort

#### Scenario: Missing depth data does not break trade replay

- GIVEN a date range with aggTrades but no depth parquet
- WHEN the backtest loads data for that range
- THEN trade-only actors continue to function; the depth actor receives no `BucketedDepthSnapshot` events and MUST NOT raise

### Requirement: Single-Stream DOM Actor

The system SHALL provide `DepthSnapshotActor` in `backend_nautilus/indicators/depth/depth_actor.py`, subscribing ONLY to `BucketedDepthSnapshot` via `subscribe_data(DataType(BucketedDepthSnapshot))` / `on_data`. This slice SHALL NOT introduce a dual-stream actor base, SHALL NOT subscribe the depth actor to `TradeTick`, and SHALL NOT introduce a `BookTracker`-style raw-book-change tracker. The DOM aggregate transform (ported from `dom.py`, aggregate path only) runs directly inside `DepthSnapshotActor.on_data`.

#### Scenario: Actor receives only depth events

- GIVEN a replay window with both `BucketedDepthSnapshot` and `TradeTick` events
- WHEN `DepthSnapshotActor` runs the replay
- THEN it receives and processes only `BucketedDepthSnapshot` callbacks; it is not subscribed to `TradeTick` and does not depend on trade activity to publish DOM keys

#### Scenario: No BookTracker dependency

- GIVEN the depth actor implementation
- WHEN a developer traces how `DepthSnapshotActor` obtains bid/ask bucket state
- THEN it reads directly from the current `BucketedDepthSnapshot` instance with no intermediate `BookTracker`/`register_listener` component

### Requirement: DOM Registry Publication — 8 Recoverable Keys, 3 None-with-Warning

The system SHALL port the DOM aggregate transform as part of `DepthSnapshotActor`, publishing to the Indicator Registry (`backend_nautilus/registry/`) the same 11 key names the legacy engine publishes, split by source-dependent recoverability:

- **Recoverable in backtest (8 keys, real values):** `dom_levels`, `dom_bid_total`, `dom_ask_total`, `dom_ratio`, `dom_imbalance_pct`, `dom_pressure`, `dom_mid_price` (sourced from the recorded `mark_price`, not a bucket-floor derivation), `dom_best_ask` (bucket-granular: nearest ask bucket price+qty — its price is the mid bucket floor, not a true best-ask price; its qty is a meaningful aggregate).
- **Unrecoverable in backtest (3 keys, `None` + coverage warning):** `dom_best_bid`, `dom_spread`, `dom_spread_ticks` — these require raw best-bid/best-ask price, which the bucketed source cannot provide.
- **In live** (raw WS book `btcusdt@depth@100ms`), the same actor SHALL publish all 11 keys as real values, matching legacy behavior exactly.

No key SHALL be renamed, added, or silently dropped relative to this 11-key list without a documented reason.

#### Scenario: Strategy YAML reads recoverable DOM keys in Cribado

- GIVEN a strategy YAML referencing `dom_imbalance_pct` and `dom_pressure`
- WHEN the strategy runs in Nautilus Cribado (cache) mode over backtest data
- THEN the Indicator Registry resolves both keys to real DOM-published values; the strategy is NOT quarantined for referencing them

#### Scenario: Strategy YAML resolves unrecoverable keys to None, not a phantom value

- GIVEN a strategy YAML referencing `dom_spread` in Cribado
- WHEN the strategy runs over backtest (bucketed-source) data
- THEN `dom_spread` resolves to `None` — never a fabricated or bucket-floor-derived number — and a one-time coverage warning was emitted on the first backtest snapshot

#### Scenario: Live session publishes all eleven keys

- GIVEN a live TradingNode session with the raw WS depth stream
- WHEN `DepthSnapshotActor` processes book events
- THEN all eleven DOM keys, including `dom_best_bid`, `dom_spread`, `dom_spread_ticks`, are published with real (non-`None`) values

### Requirement: Structural DOM Parity on Real Data (Hard-Blocking)

A parity test SHALL run legacy `DOMProcessor` and the Nautilus `DepthSnapshotActor` transform on the IDENTICAL bucketed depth parquet window, using REAL recorded data (not synthetic fixtures — synthetic fixtures previously hid the raw-vs-bucketed data-model mismatch). The test SHALL assert:

1. The 8 recoverable keys match legacy exactly at every timestamp (leveraging idempotent rebucketing: re-feeding already-$100-aligned prices through `_build_levels` is a no-op).
2. The 3 unrecoverable keys are `None` at every backtest timestamp, and the coverage warning fired at least once.

Structural mismatch on the 8 recoverable keys, or a non-`None` value on any of the 3 unrecoverable keys, SHALL fail the test and block the change. Any PnL-style numeric divergence unrelated to structure is diagnostic-only and MUST NOT fail the gate.

#### Scenario: Real-data window produces matching aggregates and correct None keys

- GIVEN a real depth parquet window (same symbol, same date range) fed to both legacy `DOMProcessor.update()`/`get_indicators()` and `DepthSnapshotActor.on_data()`
- WHEN both produce DOM output for each timestamp
- THEN the 8 recoverable keys match between the two outputs at every timestamp, and the 3 unrecoverable keys are `None` on the Nautilus side with the coverage warning having fired

#### Scenario: Structural mismatch fails the gate

- GIVEN an intentionally altered bucket-size config on the Nautilus side
- WHEN the parity test runs
- THEN the test fails and names the first timestamp/bucket where the recoverable-key structure diverges; the change is blocked from merge

#### Scenario: Synthetic-only fixtures are rejected

- GIVEN a reviewer inspects the parity test's fixture source
- WHEN they check whether the fixture is real recorded parquet data or synthetically generated
- THEN the fixture is real recorded data; a synthetic-only fixture does not satisfy this requirement, because it cannot surface data-model mismatches between the source and the assumed shape

### Requirement: Depth Determinism

Two identical backtest runs (same code, same data, same config) SHALL produce bit-identical DOM output for every published key (including the `None` values) at every timestamp, per the project's inviolable determinism rule.

#### Scenario: Repeat run produces identical DOM output

- GIVEN a fixed depth+trade replay window and a fixed strategy config
- WHEN the backtest runs twice with identical inputs
- THEN every DOM key's value (real or `None`) at every timestamp is bit-identical between the two runs

### Requirement: Screening-Only Trust Tier Documentation

`docs/BACKTEST_INDICATOR_TIERS.md` SHALL mark DOM (and this program's ported indicators generally) as SCREENING-only — not VALIDATED-promotable — until P1.3 (book-aware fills) exists. The doc SHALL state: the bucketed (not raw-L2) nature of the historical source, the 8-recoverable/3-`None` key split with the `dom_best_ask` bucket-granularity caveat, and the fallback contract for excluded live-only components (`ob_depth`, `wall_persistence`, `passive_level_tracker`).

#### Scenario: Docs state SCREENING-only tier and the 8/3 key split

- GIVEN a strategy author reading `docs/BACKTEST_INDICATOR_TIERS.md`
- WHEN they look up `dom_*` keys
- THEN the doc states these keys are SCREENING-only, usable in Cribado, NOT valid for VALIDATED/paper/testnet/real promotion until P1.3 lands, and lists which 3 keys are `None` in backtest and why

#### Scenario: Excluded components documented with fallback

- GIVEN `ob_depth`, `wall_persistence`, and `passive_level_tracker` are out of scope for this slice
- WHEN the docs are read
- THEN each is listed as excluded with its live-only dependency named (REST polling / 14-day SQLite history) and the stated fallback contract (`None` + visible coverage warning) for any future detector depending on them
