# Fidelity Gates Specification

## Purpose

Deterministic, reproducible, and parity-verified backtesting. Every optimization or mode change MUST prove it doesn't alter signals, trades, or PnL before becoming canonical.
## Requirements
### Requirement: Determinism Gate

Same config + same data MUST produce bit-exact identical trades, metrics, and PnL across repeated runs. No wall-clock dependency in any decision path.

(Previously: Determinism applied to general replay; now it MUST also gate any changes to replay startup, warmup loading, or bar conversion paths)

#### Scenario: Triple-run determinism

- GIVEN a backtest config with fixed data and parameters
- WHEN the backtest runs three times sequentially
- THEN all three runs produce identical trade lists, PnL values, and aggregate metrics

#### Scenario: No wall-clock leak

- GIVEN indicator or signal code that uses timestamps
- WHEN backtest mode is active
- THEN all time references resolve to sim-time (`trade["timestamp"]`); `time.monotonic()` or `datetime.now()` MUST NOT appear in decision paths

#### Scenario: Determinism after optimization changes

- GIVEN a backtest run with shared klines cache, bounded warmup, and vectorized conversion all active
- WHEN compared against a baseline run without these optimizations (same data/strategy/config)
- THEN trade lists, PnL values, and aggregate metrics are bit-exact identical

### Requirement: CI Fidelity Gate Enforcement

Active Phase 2 fidelity gates (`wall_clock`, `determinism`, and `signal_parity`) MUST be enforceable as local and CI blockers. Future gates (trade parity, cache parity, paper/replay parity, event sanity expansions) MUST be added to the same gate runner when their phases introduce them. A failing active gate MUST prevent promotion or merge. Gate tests that cannot find data MUST fail explicitly rather than skip silently; GATE_PASS MUST NOT be produced when any selected test is skipped or exits with no trades.

#### Scenario: Pre-push hook blocks on gate failure

- GIVEN a developer pushes code to a monitored branch
- WHEN any fidelity gate test (`wall_clock`, `determinism`, or `signal_parity`) fails locally
- THEN the pre-push hook MUST reject the push with a message listing the failed gate(s)

#### Scenario: CI workflow blocks PR on gate failure

- GIVEN a PR targeting the main branch
- WHEN CI runs fidelity gate tests and any gate fails
- THEN the PR MUST be blocked from merge and the CI report MUST list which gate(s) failed

#### Scenario: All gates pass allows merge

- GIVEN a PR targeting the main branch
- WHEN all fidelity gate tests pass in CI
- THEN CI reports green and the PR MAY proceed to merge

#### Scenario: Skipped test produces GATE_FAIL

- GIVEN a CI run where a fidelity gate test cannot locate its data directory (neither local `data/` nor fixture)
- WHEN the test skips or exits with zero trades
- THEN the gate runner MUST report `GATE_FAIL` for that gate, not `GATE_PASS`

### Requirement: CI Fixture Data Provisioning

Fidelity gate tests MUST have access to a deterministic, versioned fixture dataset so that all active gates execute without local `data/`. Tests MUST prefer local full data when available and fall back to the committed fixture only when local data is absent. Fixture size and schema MUST be bounded and documented.

#### Scenario: Fixture provides data when local absent

- GIVEN a CI environment where `PROJECT_ROOT / "data"` does not exist
- WHEN a fidelity gate test resolves its data directory
- THEN the test MUST use `backend_nautilus/tests/fixtures/data/` as fallback and proceed without skips

#### Scenario: Local data preferred over fixture

- GIVEN a local environment where `PROJECT_ROOT / "data"` contains the required parquet files
- WHEN a fidelity gate test resolves its data directory
- THEN the test MUST use the local `data/` directory, not the fixture directory

#### Scenario: Gate fails on skip, not false-green

- GIVEN a fidelity gate runner executing with fixture data
- WHEN any gate test is skipped or produces zero trades due to missing data
- THEN the runner MUST report `GATE_FAIL`; skips MUST NOT produce GATE_PASS

#### Scenario: Fixture regeneration is reproducible

- GIVEN local `data/btcusdt/` with 2026-03-10 data
- WHEN `scripts/regenerate_ci_fixtures.py` is executed
- THEN fixture files under `backend_nautilus/tests/fixtures/data/btcusdt/` are reproduced byte-exact (parquet content, not file metadata) from local data

#### Scenario: Fixture size bounded

- GIVEN the committed fixture directory
- WHEN total fixture size is measured
- THEN it MUST NOT exceed 1 MB

#### Scenario: Fixture schema documented

- GIVEN the fixture directory
- THEN a `README.md` MUST document origin date (2026-03-10), row counts per file, schema columns, and the regeneration command

### Requirement: Signal Parity Gate

The dependency-aware actor planner MUST produce signals identical to the full actor plan for the same strategy and data. No indicator dependency may be dropped implicitly.

#### Scenario: Dependency plan matches full plan

- GIVEN a representative set of YAML strategies
- WHEN dependency-plan and full-plan backtests run on same data
- THEN signal lists (type, timestamp, convergence) are identical

#### Scenario: Missing dependency detected

- GIVEN a YAML strategy that references an indicator whose actor is not in the dependency plan
- WHEN the planner resolves dependencies
- THEN an error is raised before replay starts, listing the missing actor/key

### Requirement: Trade Parity Gate

Compatibility mode (`compat_fixed_slippage`) MUST reproduce the current `TradeSimulator` trade history within declared tolerances. This gate MUST pass before any other mode promotion.

#### Scenario: Compat trade parity

- GIVEN same strategy, data, config
- WHEN `compat_fixed_slippage` and legacy `TradeSimulator` runs are compared
- THEN entry/exit times match within 1 bar, prices within 0.01%, PnL within 0.1%, trade count exact match

### Requirement: Cache-vs-Full Parity Gate

Indicator stream cache MUST be an acceleration layer, not a replacement for execution truth. Cached indicator values for any timestamp MUST match values produced by a full replay within floating-point tolerance.

#### Scenario: Cache indicator value parity

- GIVEN a day with cached indicator snapshots
- WHEN cached values are compared against a fresh full replay of the same day
- THEN every registry value at every 5s tick matches within 1e-10 absolute tolerance

#### Scenario: Cache key invalidation on code change

- GIVEN a cache built with code hash H1
- WHEN indicator actor code changes (new hash H2)
- THEN the cache MUST emit a warning and MUST NOT be used without explicit rebuild

### Requirement: Performance Benchmark Gate

Performance benchmarks MUST be recorded for 1d, 4d, 30d, and projected 100d runs. No optimization that alters signals/trades is acceptable regardless of speed gain.

#### Scenario: Benchmark report produced

- GIVEN a standard hardware reference
- WHEN a benchmark run completes for each duration
- THEN a report lists wall-time, CPU-time, memory peak, trade count, and final PnL for each duration

#### Scenario: Optimization preserves fidelity

- GIVEN an optimization that changes actor plan or cache behavior
- WHEN benchmarked against canonical full plan
- THEN signals and trades MUST be identical; speedup alone does not justify promotion

### Requirement: Native Execution Determinism Gate

In `nautilus_trade_fill` mode, the system MUST pass a triple-run determinism test producing bit-exact trades, metrics, and equity curve. Any wall-clock or non-deterministic dependency in the native execution path constitutes a gate failure.

#### Scenario: Native triple-run determinism

- GIVEN a `nautilus_trade_fill` backtest with fixed data and config
- WHEN the backtest runs three times sequentially with identical parameters
- THEN all three runs produce identical trade lists, PnL values, equity curves, and aggregate metrics — including fees and fill timestamps

#### Scenario: No wall-clock leak in native execution path

- GIVEN indicator, signal, or exit code that could reference wall-clock time
- WHEN `nautilus_trade_fill` mode is active
- THEN all time references in the order/fill/position/lifecycle path resolve to Nautilus sim-time; `time.monotonic()` or `datetime.now()` MUST NOT appear in any decision path that affects order submission, fill handling, or PnL computation

### Requirement: Native-Compat Trade Parity Gate

`nautilus_trade_fill` mode MUST reproduce `compat_fixed_slippage` trade history within declared tolerances for the same strategy and data. This gate MUST pass before `nautilus_trade_fill` can be promoted as default.

#### Scenario: Native trade parity within tolerance

- GIVEN a strategy run in both `nautilus_trade_fill` and `compat_fixed_slippage` on identical data
- WHEN trade lists are compared
- THEN trade count is exactly equal; entry/exit times match within 1 bar; PnL per trade matches within 1%; win rate matches within 0.5 percentage points

#### Scenario: L2 queue modeling not required

- GIVEN the current change scope
- WHEN fidelity gates are evaluated
- THEN `nautilus_l2_fill` execution mode and depth-based fill modeling are explicitly excluded from parity requirements; only `nautilus_trade_fill` and `compat_fixed_slippage` are compared

### Requirement: Four-Gate Suite — trade_parity Is an Enforced Gate

The active fidelity gate suite for `nautilus_trade_fill` MUST include exactly four gates: `wall_clock`, `determinism`, `signal_parity`, and `trade_parity`. All four MUST appear in `DEFAULT_ARGS` for `run_fidelity_gates.py` and in `EXPECTED_FIDELITY_GATES` in `run_backtest_nautilus.py`. A gate that is known but absent from the suite is treated as a configuration error.

`trade_parity` gate assertion MUST require `gate_status == "passed"`. Accepting `"warning"` as a passing state for `trade_parity` is prohibited. This tightens the previous tolerance that allowed the gate to be skipped or treated as non-blocking.

(Previously: `trade_parity` existed as a test file but was NOT included in `DEFAULT_ARGS` or `EXPECTED_FIDELITY_GATES`, making it a dead gate; and the assertion accepted `status in {"pass", "warning"}` rather than requiring `status == "pass"`.)

#### Scenario: trade_parity gate is in the default gate runner

- GIVEN `run_fidelity_gates.py` is invoked without explicit gate overrides
- WHEN the runner collects its DEFAULT_ARGS
- THEN `test_native_parity.py` (or its gate key `trade_parity`) appears in the default gate list alongside `wall_clock`, `determinism`, and `signal_parity`

#### Scenario: trade_parity must pass — warning is not sufficient

- GIVEN `run_fidelity_gates.py` completes and `test_native_parity.py` reports `gate_status: "warning"`
- WHEN the runner evaluates overall gate result
- THEN the overall result is NOT `"passed"`; the gate runner reports `trade_parity` as a blocking failure

#### Scenario: trade_parity pass propagates to EXPECTED_FIDELITY_GATES

- GIVEN `run_backtest_nautilus.py` loads its `EXPECTED_FIDELITY_GATES` constant
- WHEN the list is inspected
- THEN it contains `"trade_parity"` alongside `"wall_clock"`, `"determinism"`, `"signal_parity"`

### Requirement: signal_parity Gate Confirmed with Real aggTrades Data and Persisted

The `signal_parity` gate MUST be executed against a real aggTrades parquet file (not mocked or synthetic data) using the nautilus venv. Its result MUST be written to `fidelity_gates_summary.json` so that the `result_class` logic can read it. A `signal_parity` result that is never persisted does not satisfy this requirement.

(Previously: `signal_parity` was defined but its confirmation run against real data was not required; the gate result may have been absent from `fidelity_gates_summary.json`.)

#### Scenario: signal_parity run against real parquet file

- GIVEN an aggTrades parquet file exists on disk for a verified date (e.g., `data/btcusdt/aggTrades/2026-03-10.parquet`)
- WHEN `run_fidelity_gates.py` is executed with the nautilus venv
- THEN `signal_parity` runs its 50K-tick dependency-plan vs full-plan replay on that real file; it does NOT fall back to synthetic data

#### Scenario: signal_parity result persisted to fidelity_gates_summary.json

- GIVEN `run_fidelity_gates.py` completes a full four-gate run
- WHEN `fidelity_gates_summary.json` is written
- THEN the file contains a `signal_parity` entry with `gate_status` set to either `"passed"` or `"failed"`; an absent or null entry is a failure

#### Scenario: signal_parity skips gracefully when no parquet file available

- GIVEN no aggTrades parquet file exists for the configured date
- WHEN `run_fidelity_gates.py` is executed
- THEN `signal_parity` reports `gate_status: "skipped"` with reason `"no aggTrades file"` in `fidelity_gates_summary.json`; the runner does NOT report a false pass; overall suite status is NOT `"passed"` when any required gate is skipped

### Requirement: result_class Classification Based on All Four Gates

`nautilus_trade_fill` MUST be `VALIDATED` iff all four gates pass, `EXPERIMENTAL` for warning/skipped/absent/unreadable evidence, and hard-exit or `BLOCKED` for explicit failure. Missing `fidelity_gates_summary.json` defaults `EXPERIMENTAL`. Compat remains `COMPAT` (`RESULT_COMPAT`); cache remains `SCREENING`. L2 is always `EXPERIMENTAL`, never promotion evidence, and explicit failures still block.
(Previously: L2 was unsupported; existing trade-fill/compat/cache rules remain unchanged.)

#### Scenario: All four gates passed
- GIVEN trade-fill and all four gates passed
- WHEN classification runs
- THEN result class is `VALIDATED`.

#### Scenario: Trade parity warning
- GIVEN trade parity warns while other gates pass
- WHEN trade-fill classification runs
- THEN result class is `EXPERIMENTAL`.

#### Scenario: Any gate failed
- GIVEN any trade-fill gate explicitly fails
- WHEN initialization/classification runs
- THEN it hard-exits before output or reports `BLOCKED`.

#### Scenario: Missing summary
- GIVEN the gate summary is absent or unreadable
- WHEN trade-fill classification runs
- THEN result class defaults to `EXPERIMENTAL`.

#### Scenario: Compat retains compatibility classification
- GIVEN compat with any gate state
- WHEN classification runs
- THEN result class is `COMPAT` (`RESULT_COMPAT`), never `VALIDATED`.

#### Scenario: L2 never validates
- GIVEN L2 with passing gates
- WHEN classification runs
- THEN it is `EXPERIMENTAL` and promotion is rejected.

#### Scenario: L2 failed gate is explicit
- GIVEN an L2 gate fails
- WHEN initialization runs
- THEN it blocks without fallback.
### Requirement: B1 Parity Smoke Test — Automated Compat-vs-Native on Same Data

The B1 promotion gate MUST include an automated parity test (`test_parity_ci_gate.py`) that runs `compat_fixed_slippage` and `nautilus_trade_fill` on the same 1-day aggTrades dataset with the `diagnostic_vwap_tap_fidelity` strategy, then asserts structural equivalence as a **hard gate**: trade count exact match, direction sequence exact match, timestamps/ordering sane, no silent fallback. exit_reason comparison uses a known naming mapping (`END_OF_DATA` ↔ `nautilus_position_closed` are semantically equivalent end-of-data reasons — both modes close positions at end-of-replay, differing only in naming convention). PnL per trade is recorded as **diagnostic information** (WARNING emitted if per-trade divergence exceeds 5%) but B1 does NOT gate on PnL exactness. The rationale: `compat_fixed_slippage` uses a fixed 0.01% slippage on signal price, while `nautilus_trade_fill` uses real Nautilus aggTrade market fills via `SimulatedExchange`. These are fundamentally different fill-price models — native is the more faithful fill model. Forcing PnL equality would require degrading native to compat's crude slippage model, which is architecturally wrong. Full semantic PnL reconciliation belongs to B2.

This test MUST run in CI using the nautilus venv and MUST NOT require operator intervention.

#### Scenario: Structural parity — trade count and direction sequence

- GIVEN `diagnostic_vwap_tap_fidelity` strategy and 1 day of aggTrades data
- WHEN `compat_fixed_slippage` and `nautilus_trade_fill` runs complete on the same data
- THEN trade_count is exactly equal AND direction sequence (LONG/SHORT) is exactly equal

#### Scenario: Exit reason uses known naming mapping

- GIVEN parity runs where compat emits `END_OF_DATA` and native emits `nautilus_position_closed` for end-of-replay closes
- WHEN the exit_reason comparison is evaluated
- THEN these two values are treated as semantically equivalent (both mean "position closed at end of data"); the test passes as long as these are the only differences and all other exit reasons match exactly

#### Scenario: PnL divergence — diagnostic only (B1 informational, B2 reconciles)

- GIVEN parity runs where native PnL differs from compat because native fills at real aggTrade prices while compat fills at fixed slippage
- WHEN the PnL diagnostic is evaluated
- THEN per-trade PnL deltas are recorded and a WARNING is emitted if divergence exceeds 5%; the test does NOT fail on PnL divergence because this is expected fill-model behavior; total PnL and per-trade PnL are reported as informational data in the test output

#### Scenario: CI runs without live data dependency

- GIVEN the CI environment with fixture data (not full aggTrades)
- WHEN `test_parity_ci_gate.py` runs via `.venv-nautilus`
- THEN the test executes and either passes or fails based on real parity comparison; it does NOT skip due to missing data

#### Scenario: Parity test not collected by default pytest

- GIVEN the default `pytest` invocation (standard venv, `testpaths = backend/tests`)
- WHEN pytest collects tests
- THEN `test_parity_ci_gate.py` under `backend_nautilus/tests/` is NOT collected

### Requirement: Cache Results Remain SCREENING Only

Any backtest result produced using an indicator cache (`cache_mode = "nautilus_native"` or `"legacy"`) MUST be classified as `result_class: "SCREENING"` regardless of execution mode or gate status. Screened results MUST NOT be treated as validation-grade edge evidence. This requirement is unchanged from the existing spec but is restated here to preserve the acceptance boundary amid the default promotion: making `nautilus_trade_fill` the default does NOT change SCREENING semantics for cached results.

#### Scenario: Native default with cache — result_class SCREENING

- GIVEN a `nautilus_trade_fill` run with `cache_mode = "nautilus_native"`
- WHEN all four gates pass
- THEN `result_class` is `"SCREENING"`, not `"VALIDATED"`; cache provenance overrides gate status

#### Scenario: Compat with cache — result_class SCREENING

- GIVEN a `compat_fixed_slippage` run with `cache_mode = "nautilus_native"` or `"legacy"`
- WHEN the result is classified
- THEN `result_class` is `"SCREENING"`; compat VALIDATED status does not apply to cached results

#### Scenario: Fresh replay with native — gate-determined result_class

- GIVEN a `nautilus_trade_fill` run with `cache_mode = "none"` and all gates passed
- WHEN the result is classified
- THEN `result_class` is `"VALIDATED"`

### Requirement: Explicit Sim-Time Validation in Calculators

Each of the 9 indicator calculators (vwap, vwap_multiperiod, sweep, aggressive, trapped, volume_profile, footprint, price_levels, market_mode) MUST:

1. **Validate sim-time presence**: When a calculation requires a timestamp (update, aggregation, or statistical window edge detection), the code MUST check that sim-time is present and positive.
2. **Fail-loud in backtest/cache**: If sim-time is None or ≤0, raise `MissingSimTimeError(ValueError)`.
3. **Context-dependent behavior**:
   - Backtest/cache mode: Always raise (fail-loud)
   - Live mode: Optionally use wall-clock as fallback (existing behavior preserved)
4. **Exception placement**: Raise BEFORE any `except` block that catches `ValueError`. This prevents `MissingSimTimeError` from being silently swallowed.

**Evidence for safety**: 
- All 9 calculators are invoked via actor `on_trade_tick()` and `on_bar()` methods in both live and backtest modes.
- These actor methods unconditionally inject `tick.ts_event` (sim-time in backtest, exchange timestamp in live).
- The hard gate test `test_wall_clock_monkeypatch_bounded_replay()` proves the wall-clock fallback is unreached during normal operation — the test monkeypatches `time.time`, `time.monotonic`, and `datetime.now` to raise, and a 50k-tick replay passes without triggering the fallback.
- Therefore, removing the fallback in backtest/cache DOES NOT break live operation.

#### Scenario: Explicit raise on missing sim-time

- GIVEN a calculator is invoked during backtest without sim-time (None or ≤0)
- WHEN the calculator attempts an operation requiring timestamp
- THEN it MUST raise `MissingSimTimeError`, not silently use wall-clock
- AND the exception propagates, failing the backtest with a clear message

#### Scenario: Live mode preserves fallback behavior

- GIVEN a calculator operates in live mode where wall-clock is intentional
- WHEN sim-time is absent
- THEN the calculator MAY use `datetime.now()` as a fallback (live-only, documented behavior)

### Requirement: Special Handling for Seed Paths

For calculators that support `initialize_from_klines()` or similar seed paths, the following SHALL hold:

- Seed-path timestamps come from data (e.g., `klines_1d.py` emits `day_key * 86_400_000`), NOT from actor injection.
- Document the **seed-path invariant** separately from the **actor-injection invariant**.
- Example (price_levels.py):
  - **Seed-path invariant**: `klines_1d.py` always produces positive timestamps; `_seed_from_klines()` guards `if not klines_1d: return` before calling initialize_from_klines().
  - **Actor-injection invariant**: `PriceLevelsActor` always supplies `ts_ms > 0` during on_trade_tick.

#### Scenario: Seed path with data-derived timestamp

- GIVEN `klines_1d.py` provides seed data with `timestamp = day_key * 86_400_000` (always positive for realistic dates)
- WHEN `initialize_from_klines()` is called during warmup
- THEN the seed invariant is satisfied; the calculator does not require explicit sim-time because the timestamp originates from data

### Requirement: Special Handling for Live-Only REST Helpers

For calculators with live-only REST rollover or initialization helpers (e.g., vwap_multiperiod.py's `initialize()` and `update_daily()`), the following SHALL hold:

- These methods are OUTSIDE the actor path and are never invoked in backtest/cache.
- They may retain `datetime.now()` as a fallback (live default).
- Do NOT apply fail-loud guards to these paths.
- Document which paths are in scope (actor-driven) vs. out-of-scope (live REST helpers).

#### Scenario: Live REST helper retains datetime.now()

- GIVEN vwap_multiperiod.py has REST init helpers (`initialize()`, `update_daily()`) for live-only rollover
- WHEN these helpers are invoked in live mode
- THEN they MAY use `datetime.now()` (documented live-only behavior)
- AND they are NOT reached during backtest/cache, so no fail-loud guard is required

### Requirement: Canonical Error Class

The system SHALL create `MissingSimTimeError(ValueError)` in `backend_nautilus/indicators/errors.py` and use it consistently across all 9 calculators. Inherit from `ValueError` for compatibility (but place the raise BEFORE any `except (ValueError, TypeError)` block to avoid swallowing).

#### Scenario: Exception hierarchy allows safe inheritance

- GIVEN `MissingSimTimeError(ValueError)` is defined
- WHEN a calculator raises this exception inside a try block
- THEN the raise must occur BEFORE any existing `except (ValueError, TypeError)` handler
- AND the exception propagates to the backtest runner with a clear message

### Requirement: AST Scanner Allowlist Shrinkage

The AST scanner test `test_no_wall_clock_backtest_paths.py` SHALL maintain an ALLOWLIST of files permitted to use `datetime.now()`, `time.time()`, etc. in backtest code paths.

After wall-clock fail-loud changes:
1. Remove from ALLOWLIST: vwap.py, vwap_multiperiod.py (actor paths only), sweep.py, aggressive.py, trapped.py, volume_profile.py, footprint.py, price_levels.py, market_mode.py
2. Keep in ALLOWLIST: vwap_multiperiod.py (REST helpers), nautilus_cache.py (data path), report.py
3. Update test assertion `test_ast_scan_covers_signal_paths()` to confirm market_mode.py is NOT in ALLOWLIST.

#### Scenario: Allowlist shrinks after wall-clock removal

- GIVEN an AST scan of the indicator codebase BEFORE removing wall-clock fallbacks
- WHEN the scan is repeated AFTER fail-loud changes
- THEN the number of allowed wall-clock call sites MUST decrease
- AND the scanner MUST flag any future reintroduction of wall-clock calls in the now-fixed files

### Requirement: Signal Evaluation Timestamp (Clarified)

Documentation SHALL state that `market_mode.py.classify(now_ms)` accepts three types of values:

1. **Real timestamp (positive int/float)**: Use for normal signal evaluation (called from yaml_signal_strategy.py with bar.ts_event).
2. **Explicit zero (falsy but not None)**: Use for bootstrap/initialization (called from nautilus_cache_evaluator.py at t=0; represents "no prior state").
3. **None**: Invalid; raise `MissingSimTimeError`.

The distinction ensures cache initialization at t=0 does not fail while normal live operation always has a real timestamp.

#### Scenario: Bootstrap evaluation with explicit 0.0

- GIVEN `nautilus_cache_evaluator.py` at initialization time (t=0)
- WHEN `market_mode.py.classify(0.0)` is called
- THEN the call succeeds (explicit 0.0 is falsy but not None; bootstrap is valid)
- AND no exception is raised

#### Scenario: Normal signal path with real timestamp

- GIVEN `yaml_signal_strategy.py` evaluating signals during replay
- WHEN `context_evaluator.py` calls `market_mode.py.classify(now_ms)` with `bar.ts_event`
- THEN now_ms is always a positive timestamp
- AND the evaluation succeeds without triggering the fail-loud guard

### Requirement: Fidelity Gates Run with Nautilus Venv

All four fidelity gates MUST be executed using the nautilus venv Python interpreter (`C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe`). Running gates with the system default Python is prohibited because `nautilus_trader` is not installed there, causing silent collection of 0 tests and false-pass gate results.

(Previously: the constraint existed as a documentation note but was not encoded as a testable requirement.)

#### Scenario: Gate runner invoked with system Python silently collects 0 tests

- GIVEN `run_fidelity_gates.py` is invoked using the system default Python (without `.venv-nautilus`)
- WHEN pytest collects test files for nautilus gates
- THEN collection count is 0; this constitutes a misconfiguration, not a valid gate pass; documentation MUST warn about this explicitly

#### Scenario: Gate runner invoked with nautilus venv runs all tests

- GIVEN `run_fidelity_gates.py` is invoked using `.venv-nautilus/Scripts/python.exe`
- WHEN pytest collects and runs test files for all four gates
- THEN collection count is >= 4 (at minimum one test per gate); all tests either pass or fail with a real result

### Requirement: Nautilus Event Sanity Gate

In `nautilus_trade_fill` mode, order/fill/position events MUST be internally consistent: no overlapping positions unless the strategy explicitly allows, every fill has a corresponding order, every closed position has a matching `on_position_closed`.

#### Scenario: Fill-order correspondence

- GIVEN a `nautilus_trade_fill` backtest
- WHEN all fills are collected
- THEN every fill references an order submitted by the strategy; no orphan fills exist

#### Scenario: No spurious overlapping positions

- GIVEN a single-direction strategy (no hedging)
- WHEN a new signal opens a position before the prior position closes
- THEN the system MUST reject or queue the order; no simultaneous opposing positions exist for the same instrument

#### Scenario: Fee reconciliation from commission events

- GIVEN a `nautilus_trade_fill` backtest that completes with N trades
- WHEN all Nautilus commission events are summed
- THEN the total fees from commission events MUST match the sum of per-trade fees in the metrics output within 0.01%

### Requirement: Planner Parity at Scale Gate

The fidelity gate suite SHALL include a nightly `actor-planner-parity` gate proving the dependency-aware actor plan produces byte-exact-equivalent results to the full 22-actor plan across a matrix of strategies × days at both aggregate-metrics and per-trade levels. This gate is `@pytest.mark.slow` and MUST NOT appear in the PR/fast gate suite.

Any change touching `actor_planner.py` or actor-construction logic in `engine_runner.py` SHALL require this gate to return all-PASS on all covered matrix cells before any planner mode promotion is considered.

#### Scenario: Gate passes — all covered cells byte-exact

- GIVEN the nightly suite runs `test_actor_planner_parity.py` with real aggTrades data
- WHEN all covered (strategy, day) cells complete comparison
- THEN every cell reports PASS (metrics + per-trade byte-exact) and the gate reports `gate_status: "passed"`

#### Scenario: Divergence in any cell — gate fails with diagnostic

- GIVEN a dep-plan/full-plan comparison that diverges on any metric or per-trade field for any covered cell
- WHEN the nightly planner parity gate runs
- THEN the gate reports `gate_status: "failed"` with a diagnostic identifying the cell and diverging field; no silent pass

#### Scenario: All cells skipped due to absent data — gate not satisfied

- GIVEN all (strategy, day) cells are skipped because required parquet files are absent
- WHEN the planner parity gate evaluates overall status
- THEN gate status is `"skipped"` (not `"passed"`); this does NOT satisfy the promotion prerequisite for any future dep-plan change

### Requirement: Audit Metadata Honesty

`_resolve_actor_plan_metadata()` SHALL report the ACTUAL execution plan used in a run, not a
constant. The `actor_plan` block in `metrics.json` SHALL record both:

1. `runtime_plan`: either `"dependency"` (dep-plan ran) or `"full_canonical"` (full 22-actor plan ran).
2. `validation_status`: the `plan.validation_status` value that governed the guard decision (e.g., `"VALIDATED"`, `"WARNING"`, or `"COMPAT_OVERRIDE"`).

Reporting `runtime_plan: "full_canonical"` when the dep-plan executed is prohibited.
Reporting `runtime_plan: "dependency"` when the full plan executed is prohibited.

This requirement applies to ALL execution modes that go through `run_backtest_nautilus.py`
(including `compat_fixed_slippage` and `nautilus_trade_fill`). It is an annotation-only
change; it SHALL NOT alter any executed numeric value, trade outcome, or indicator computation.

#### Scenario: VALIDATED dep-plan run — metadata reports dependency

- GIVEN a strategy with `validation_status == "VALIDATED"` and `planner_mode != COMPAT`
- WHEN the backtest completes and `metrics.json` is written
- THEN `actor_plan.runtime_plan` is `"dependency"` AND `actor_plan.validation_status` is `"VALIDATED"`; the field is NOT `"full_canonical"`

#### Scenario: WARNING full-plan fallback — metadata reports full_canonical

- GIVEN a strategy with `validation_status == "WARNING"` (forced to full plan)
- WHEN the backtest completes and `metrics.json` is written
- THEN `actor_plan.runtime_plan` is `"full_canonical"` AND `actor_plan.validation_status` is `"WARNING"`

#### Scenario: COMPAT mode — metadata reports full_canonical with COMPAT_OVERRIDE

- GIVEN `--planner-mode compat` is active
- WHEN the backtest completes and `metrics.json` is written
- THEN `actor_plan.runtime_plan` is `"full_canonical"` AND `actor_plan.validation_status` is `"COMPAT_OVERRIDE"` (or equivalent sentinel distinguishing forced override from WARNING fallback)

#### Scenario: Metadata change does not alter executed values

- GIVEN the metadata fix is applied to `_resolve_actor_plan_metadata()`
- WHEN the same strategy and data are run before and after the fix
- THEN per-trade tuples, aggregate metrics, and PnL are byte-exact-identical; the determinism gate MUST still pass

---

### Requirement: Determinism and Parity Gates Unaffected

The VALIDATED guard and metadata honesty fix SHALL NOT alter any value produced by the
BacktestEngine execution path. All existing gates from `openspec/specs/fidelity/spec.md`
SHALL continue to pass after this change is applied:

- Wall-clock gate: no wall-clock leak introduced by the guard or metadata logic.
- Determinism gate: same config + data → bit-exact results before and after the change.
- Signal parity gate: dep-plan vs full-plan signal equivalence for covered strategies.
- Trade parity gate: native vs compat trade equivalence for covered strategies.

No new gate is introduced by this change; the BacktestEngine-path parity smoke (defined in
the actor-planner-parity delta spec) exercises existing gate infrastructure.

#### Scenario: Determinism preserved after guard and metadata fix

- GIVEN the VALIDATED guard and metadata fix are applied
- WHEN the determinism gate runs three sequential identical backtests on a VALIDATED strategy
- THEN all three runs produce bit-exact-identical trade lists, PnL, and aggregate metrics

#### Scenario: Wall-clock gate still passes

- GIVEN the guard branch at `run_backtest_nautilus.py:~1314` and `_resolve_actor_plan_metadata()` after the fix
- WHEN the wall-clock gate monkeypatches `time.time` and `datetime.now` to raise
- THEN neither the guard logic nor the metadata function raises; both resolve without wall-clock references

---

### Requirement: Documentation Correctness

After this change, the following documentation files SHALL accurately reflect the dep-plan
as the execution default for VALIDATED strategies and the full-plan as the fallback for
WARNING strategies or COMPAT mode:

- `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md`
- `docs/FIDELITY_GATES_STATUS.md`
- `docs/NAUTILUS_COMPLETION_PLAN.md` (if it contains a "default plan" claim)

No document may claim "full 22-actor plan is the canonical default" after this change lands.
Documentation changes are non-executing; they are independently revertible from code changes.

#### Scenario: Roadmap correctly states dep-plan default for VALIDATED

- GIVEN `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md` is read after this change
- WHEN the "default actor plan" section is inspected
- THEN it states: dep-plan is the default for `plan.validation_status == "VALIDATED"` strategies; full plan is the fallback for WARNING strategies and COMPAT mode; the document does NOT state "full plan is the canonical default"

#### Scenario: FIDELITY_GATES_STATUS reflects nightly parity matrix status

- GIVEN `docs/FIDELITY_GATES_STATUS.md` is read after this change
- WHEN the planner-parity section is inspected
- THEN it states: nightly matrix covers 4 strategies × 1 day (2026-03-10); all cells passed; coverage is honest about its scope (not over-claimed as multi-day or exhaustive)

---

### Requirement: Non-Goals (Explicit Exclusion)

The following are explicitly NOT requirements of this change and SHALL NOT be tested or
asserted as part of it:

1. Multi-day or multi-strategy parity beyond the proven 4 × 1 matrix.
2. Porting of depth-L2 or other WARNING-class actors to the dep-plan.
3. Compute performance optimization (speed improvement is a side effect, not a goal).
4. Any change to executed numeric values for VALIDATED strategies.
5. Modification of `result_class` semantics (VALIDATED / SCREENING / EXPERIMENTAL / BLOCKED)
   — those remain governed by `openspec/specs/fidelity/spec.md` Requirement:
   "result_class Classification Based on All Four Gates".

#### Scenario: depth strategy runs full plan — no attempt to port depth actors

- GIVEN a strategy whose `plan.validation_status` is `"WARNING"` because it references depth-L2 indicators
- WHEN this change is applied and the strategy is backtested
- THEN the strategy runs with the full 22-actor plan; no depth-L2 actor is added to or ported into the dep-plan; no error is raised for the WARNING fallback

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

### Requirement: Shared Klines Cache Identity

When multiple actors load klines for the same `(data_dir, symbol, replay_start_ms)`, they MUST receive identical warmup data. The shared klines cache MUST NOT alter, filter, or reorder bars beyond what a full independent load would produce.

#### Scenario: Cache produces identical warmup data

- GIVEN a backtest run with N actors that each call `_load_klines_df()`
- WHEN the shared klines cache returns the DataFrame to each actor
- THEN every actor receives the exact same DataFrame (same rows, same order, same dtypes) as if it had loaded all parquet files independently

#### Scenario: Cache invalidation on teardown

- GIVEN a completed backtest run that populated the shared klines cache
- WHEN `clear_klines_cache()` is called during engine teardown
- THEN the cache dict is empty and no stale DataFrames persist across independent backtest runs

### Requirement: Bounded Warmup Fidelity Parity

Bounded warmup (loading only the parquet files needed for declared `max_bars` per actor) MUST produce indicator values identical to a full-load warmup. The bounded path eliminates redundant I/O without losing any history that indicators depend on.

#### Scenario: Bounded warmup matches full warmup for every indicator value

- GIVEN a backtest with bounded warmup enabled (actor-declared `max_bars` + 20% headroom + lookback_days file filtering)
- WHEN indicator registry values at every 5s tick are compared against a full-load warmup run on the same data/strategy/config
- THEN all indicator values match within 1e-10 absolute tolerance

#### Scenario: Bounded warmup never truncates required history

- GIVEN an actor that declares `max_bars_needed = N`
- WHEN the bounded warmup helper computes the lookback window
- THEN it loads at least `N * 1.2` bars of history (20% headroom) and at least all parquet files in `[replay_start - lookback_days, replay_start]`

### Requirement: Vectorized Bar Conversion Fidelity Parity

The vectorized `bars_from_df()` and `_resample_klines()` implementations (replacing `iterrows()` loops) MUST produce OHLCV/bar outputs equivalent to the previous `iterrows()` implementation on both synthetic and representative real data.

#### Scenario: Vectorized bars_from_df matches iterrows bars_from_df

- GIVEN a representative aggTrades DataFrame from real BTCUSDT data
- WHEN vectorized `bars_from_df()` output is compared value-by-value against the previous `iterrows()` implementation
- THEN all bar fields (open, high, low, close, volume, timestamp) match exactly (bit-exact for floats representable in FP64)

#### Scenario: Vectorized _resample_klines matches iterrows _resample_klines

- GIVEN a 1m klines DataFrame covering at least 30 days
- WHEN vectorized `_resample_klines()` output for each TF (5m, 15m, 1h, 4h, 1D) is compared against the previous `iterrows()` implementation
- THEN all resampled bar counts and field values match within 1e-10 absolute tolerance

#### Scenario: Vectorized conversion on synthetic edge cases

- GIVEN a synthetic klines DataFrame with edge cases (single-bar TF buckets, gaps between buckets, duplicate open_times)
- WHEN `bars_from_df()` and `_resample_klines()` process this data
- THEN outputs are well-defined, no NaN/inf values appear, and results match the iterrows reference

### Requirement: Verbose Guard

Normal UI/API/CLI backtest execution MUST NOT produce per-tick verbose logging unless explicitly requested. The `verbose` flag defaults to `False` in all non-debug execution paths.

#### Scenario: Default verbose is False in BacktestConfig

- GIVEN a BacktestConfig created without explicit `verbose` argument
- WHEN the config is used to initialize a backtest run via CLI, API, or UI
- THEN `config.verbose` is `False` and no per-tick logging occurs

#### Scenario: Explicit verbose=True still works

- GIVEN a CLI invocation with `--verbose`
- WHEN the backtest runs
- THEN detailed progress and debug logging is produced as before

---

### Requirement: Verify-Parity Lane Imbalance-Warmup Seeding Parity

For a cache built with `imbalance_warmup_enabled=True`, `_build_parity_engine()` MUST
thread `imbalance_warmup_enabled` and `imbalance_warmup_lookback_days` into its
`BacktestConfig`. The fresh lane shared by `spot_check_day_against_fresh()` and
`compare_entry_times()` MUST therefore seed `ImbalanceActor` identically to the build
lane. Caches built without imbalance warmup MUST retain their existing behavior.

#### Scenario: Verify-parity passes with imbalance warmup

- GIVEN a cache was built with imbalance warmup enabled and a bounded lookback
- WHEN the fresh parity lane is constructed
- THEN it receives the same warmup settings as the build lane
- AND a matching cache/fresh comparison is not rejected because of missing warmup seeding

#### Scenario: Non-imbalance cache is unaffected

- GIVEN a cache was built without imbalance warmup
- WHEN the fresh parity lane is constructed
- THEN its imbalance warmup remains disabled

## ADDED Requirements

### Requirement: L2 Fidelity Proof Chain

L2 acceptance MUST link requirement, producer, immutable snapshot, ReplayBundle v3, canonical metrics, verifier, and observation. Captured input MUST descend from a pre-existing maintainer-approved recorder-root authority with exact root/project/kind/issuer/revision; producer tools MUST consume, never emit or self-approve, it. They MUST select closed recorder files, exclude the active writer/lock target, verify Parquet metadata/schema/time and overlapping acquired aggTrades, and emit a hash-bound receipt. Bundle class MUST derive from authority+receipt: captured roots yield `captured_market`, fixture roots yield fixture; caller text cannot select it. This is structural local-operator trust, not protection from a hostile filesystem administrator. One bounded eligible Aug-2026 interval suffices; 100-day continuity is not required.

#### Scenario: Real replay is attributable
- GIVEN closed raw-L2 and overlapping aggTrades are isolated without source mutation
- WHEN evidence is collected
- THEN authority/receipt, deterministic IDs, source/frozen hashes, bounds, gaps, YAML/execution, version, and audit hash are recorded.

#### Scenario: Missing overlap fails closed
- GIVEN raw-L2 and aggTrades lack the requested overlap
- WHEN preparation runs
- THEN no captured receipt/bundle is emitted and no substitute is discovered.

#### Scenario: Producer cannot self-approve
- GIVEN arbitrary raw paths or producer-created authority
- WHEN captured preparation starts
- THEN it rejects before copying and leaves recorder files unchanged.

#### Scenario: Exact audit is independently consumed
- GIVEN an authority-admitted replay completes
- WHEN CLI, API, and verifier consume it
- THEN CLI atomically persists canonical metrics, API consumes them, and verifier revalidates the chain/class.

#### Scenario: Windows atomic failure preserves prior result
- GIVEN a valid existing `metrics.json`
- WHEN temp flush/fsync, sharing-sensitive `os.replace`, or target readback fails
- THEN the run fails, preserves/restores the last good target, and cleans only owned same-directory temp/backup files.

#### Scenario: Fixture cannot certify
- GIVEN fixture authority/input
- WHEN fidelity is evaluated
- THEN captured verification refuses it and no promotion is possible.

### Requirement: Deterministic Streaming Fidelity

Replay MUST remain deterministic, same-timestamp ordered, bounded-memory, and read-only; gaps MUST clear state and suppress matching until reseed.

#### Scenario: Repeat and bound hold
- GIVEN identical bound input larger than memory
- WHEN replay runs twice
- THEN fills/audit match and memory stays bounded without source copying.
