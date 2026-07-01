# Nautilus OrderFlow Actors Specification

## Purpose

Define the requirements for porting LiquidationActor (145 keys), FundingActor (10 keys), and NetPositionsActor (8 keys) to the Nautilus actor framework with exact key compatibility, absent-data fidelity contracts, and parity validation against legacy implementations.

## Requirements

### Requirement: Actor Port Parity

Each ported actor SHALL publish the exact same indicator keys, value types, and semantics as its legacy counterpart. No key renames, no value transformations, no behavioral deviations are permitted. A dedicated parity test per actor SHALL validate byte-exact equivalence on synthetic and real data fixtures.

#### Scenario: LiquidationActor parity on synthetic events

- GIVEN a synthetic liquidation event set with known cascading liquidations and clawbacks
- WHEN LiquidationActor processes the events via Nautilus replay
- THEN all 145 published keys match the legacy LiquidationModule output byte-exact; any divergence fails the test with the first differing key named

#### Scenario: FundingActor parity on mark price stream

- GIVEN a synthetic mark price and funding rate stream
- WHEN FundingActor processes the stream via Nautilus replay
- THEN all 10 published keys match the legacy FundingModule output byte-exact

#### Scenario: NetPositionsActor parity on OI + trade data

- GIVEN synthetic OI polling data and aggTrades
- WHEN NetPositionsActor processes the data via Nautilus replay
- THEN all 8 published keys match the legacy NetPositionsModule output byte-exact

### Requirement: Absent-Data Fidelity Contract

When a data source is unavailable in backtest (no Parquet for liquidations, no REST history for net positions, no funding rate history), the actor SHALL publish `None` for ALL its keys. The system MUST NOT fabricate zero values, default values, or interpolated signals. This contract is inviolable — fabricated signals in backtest produce false edge detection.

#### Scenario: LiquidationActor with no Parquet data

- GIVEN a backtest run where no liquidation Parquet files exist for the date range
- WHEN LiquidationActor initializes and processes trades
- THEN all 145 `liq_*` keys publish `None`; no zero or default values appear; YAML conditions referencing `liq_*` evaluate as non-triggering

#### Scenario: NetPositionsActor with no REST history

- GIVEN a backtest run where net positions REST data is unavailable (beyond ~30-day Binance limit)
- WHEN NetPositionsActor initializes
- THEN all 8 `net_*` keys publish `None`; no fabricated positions appear

#### Scenario: FundingActor with partial funding history

- GIVEN a backtest where funding rate data exists for some periods but not others
- WHEN FundingActor processes periods without data
- THEN keys publish `None` for absent periods; real values for available periods; no interpolation between gaps

### Requirement: Sim-Time Compliance

All ported actors SHALL use simulation time exclusively for timestamping, throttling, and window calculations. Wall-clock access (`time.time()`, `datetime.now()`, `time.monotonic()`) in indicator logic is prohibited. Actors SHALL use the `BaseIndicatorModule._now_ms()` pattern or equivalent sim-time accessor. A `MissingSimTimeError` guard SHALL fire if sim-time is unavailable.

#### Scenario: Actor uses sim-time in backtest

- GIVEN LiquidationActor processing a replayed trade at sim-time T
- WHEN the actor timestamps a published value
- THEN the timestamp equals T (sim-time); no wall-clock value leaks into the indicator stream

#### Scenario: Missing sim-time guard fires

- GIVEN an actor that attempts to publish before receiving any trade with a timestamp
- WHEN the publish method executes
- THEN `MissingSimTimeError` is raised; no value is published; the error names the actor

### Requirement: Cribado Gate Unblock

Once LiquidationActor is ported and its parity test passes, the `liq_*` prefix SHALL be removed from the quarantine list in `nautilus_indicator_gate.py`. Strategies referencing `liq_*` indicators SHALL enter Cribado screening. The gate SHALL emit a one-time INFO log confirming the unblock.

#### Scenario: liq_* strategy enters Cribado after port

- GIVEN LiquidationActor parity test passes and gate unblock is committed
- WHEN a YAML strategy referencing `liq_*` indicators is submitted to Cribado
- THEN the strategy is NOT quarantined; screening proceeds normally; entry_times are produced if signals fire

#### Scenario: Gate unblock confirmation log

- GIVEN the first backtest run after liq_* unblock
- WHEN the gate evaluates a strategy with liq_* indicators
- THEN an INFO log is emitted: "liq_* prefix unblocked — LiquidationActor ported"; subsequent runs do NOT repeat the log

### Requirement: Semantics Redesign Deferral

The canonical definitions for sweep, trapped, absorption, and imbalance indicators ARE the current implementations (parity-proven, working). A deep semantics redesign is explicitly deferred to a separate SDD change (`canonical-orderflow-semantics-redesign`). This deferral SHALL be documented in `docs/ORDERFLOW_COVERAGE_MATRIX.md` and the change proposal. No silent behavior changes to these indicators are permitted under this change.

#### Scenario: Current definitions declared canonical

- GIVEN the completion of this change
- WHEN `docs/ORDERFLOW_COVERAGE_MATRIX.md` documents sweep/trapped/absorption/imbalance
- THEN each indicator's current definition is marked as CANONICAL; a "Future redesign" column references `canonical-orderflow-semantics-redesign`

#### Scenario: No silent semantics changes

- GIVEN this change's scope
- WHEN any code modifies sweep/trapped/absorption/imbalance calculation logic
- THEN the modification is rejected unless it belongs to the separate `canonical-orderflow-semantics-redesign` change
