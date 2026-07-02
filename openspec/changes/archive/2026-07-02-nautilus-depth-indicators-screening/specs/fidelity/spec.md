# Delta for Fidelity

## ADDED Requirements

### Requirement: Depth Actor Same-Code-Path, Source-Dependent Coverage

`DepthSnapshotActor` (and any future Módulo 3.2 port) SHALL consume depth data through the identical code path (`on_data` handler) in both live and backtest; only the upstream data source differs — live: raw WS depth book (`btcusdt@depth@100ms`, all 11 DOM keys real); backtest: bucketed depth parquet (`BucketedDepthSnapshot`, 8 real keys + 3 `None`). No `if backtest_mode:` branch SHALL exist in the DOM detector logic. Time/IO branching is permitted ONLY inside `_now_ms()`-style sim-time helpers, per the project's inviolable fidelity rule.

#### Scenario: No backtest branch in detector logic

- GIVEN a code review of `DepthSnapshotActor` and its DOM transform
- WHEN the reviewer searches for `if backtest` / `if self._backtest_mode` in detector methods (excluding time/IO helpers)
- THEN no such branch exists outside the sim-time accessor pattern

#### Scenario: Same actor class runs in both live and backtest with different key coverage

- GIVEN a live TradingNode session and a backtest replay session
- WHEN both attach the same `DepthSnapshotActor` class
- THEN both produce DOM keys via the identical `on_data` handler code; live publishes all 11 keys as real values, backtest publishes 8 real values + 3 `None`, and the only structural difference is the upstream data source (raw WS book vs bucketed parquet)

### Requirement: No Silent Degradation for Unrecoverable or Excluded Depth Inputs

Any depth key that cannot be recovered from the backtest data source — either the 3 top-of-book DOM keys (`dom_best_bid`, `dom_spread`, `dom_spread_ticks`, unrecoverable from bucketed parquet) or a future detector's dependency on an excluded live-only input (`ob_depth` REST-polled deep OB, `wall_persistence`/`passive_level_tracker` 14-day SQLite history) — SHALL publish `None` for the affected keys in backtest, accompanied by a one-time visible coverage warning. Silent zero, default, stubbed, or bucket-floor-derived phantom values are prohibited, matching the OI under-seeding precedent.

#### Scenario: Unrecoverable DOM key yields None plus warning, not a phantom value

- GIVEN a backtest run over bucketed depth data
- WHEN `DepthSnapshotActor` publishes `dom_best_bid`, `dom_spread`, and `dom_spread_ticks`
- THEN each publishes `None`, a coverage warning fires once on the first snapshot, and none is derived from the collapsed mid-bucket price

#### Scenario: Excluded live-only input yields None plus warning, not a stub

- GIVEN a future detector that reads a value normally sourced from `ob_depth` or `wall_persistence`
- WHEN it runs in backtest where that live-only source is unavailable
- THEN the affected keys publish `None` and a coverage warning is emitted; no zero, default, or interpolated value is produced

### Requirement: Depth Structural Parity Gate (DOM), Real-Data Fixtures Only

The structural DOM parity test (legacy `DOMProcessor` vs Nautilus `DepthSnapshotActor` on an identical real bucketed depth parquet window) SHALL be added to the same enforceable fidelity gate set referenced by "CI Fidelity Gate Enforcement," so a structural mismatch on the 8 recoverable keys, or a non-`None` value on any of the 3 unrecoverable keys, blocks merge exactly as `wall_clock`/`determinism`/`signal_parity` do today. The gate's fixtures SHALL be real recorded parquet data, not synthetic — synthetic fixtures previously masked the raw-vs-bucketed data-model mismatch that produced garbage top-of-book values. PnL-style numeric divergence unrelated to structure remains diagnostic-only and MUST NOT fail this gate.

#### Scenario: DOM parity gate blocks on structural mismatch or phantom top-of-book value

- GIVEN the DOM parity test is registered in the fidelity gate runner
- WHEN it fails due to a bucket-aggregate mismatch among the 8 recoverable keys, OR any of the 3 unrecoverable keys is non-`None` in backtest
- THEN the same enforcement path used for existing fidelity gates (local pre-push hook / CI PR block) rejects the change

#### Scenario: DOM parity gate allows PnL-style divergence

- GIVEN legacy and Nautilus DOM structurally match (8 recoverable keys) and the 3 unrecoverable keys are correctly `None`, but a downstream PnL-style metric differs
- WHEN the gate evaluates the run
- THEN the gate passes; the PnL-style divergence is logged as diagnostic-only, not a failure
