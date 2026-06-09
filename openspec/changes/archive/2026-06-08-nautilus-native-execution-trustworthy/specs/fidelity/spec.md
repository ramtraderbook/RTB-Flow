# Delta for Fidelity

## MODIFIED Requirements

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

A `nautilus_trade_fill` backtest run MUST be classified as `result_class: "VALIDATED"` if and only if all four gates (`wall_clock`, `determinism`, `signal_parity`, `trade_parity`) report `gate_status: "passed"` in `fidelity_gates_summary.json`. Any other combination MUST classify as `result_class: "EXPERIMENTAL"`. A run that never reads `fidelity_gates_summary.json` MUST default to `"EXPERIMENTAL"`.

`result_class: "SCREENING"` applies only to indicator-cache-based runs (existing definition; unchanged). `result_class: "BLOCKED"` applies when gates explicitly fail (not skipped or absent).

(Previously: `result_class` logic did not include `trade_parity` as a required gate; the VALIDATED threshold was effectively three-gate only.)

#### Scenario: All four gates passed — result_class VALIDATED

- GIVEN `fidelity_gates_summary.json` contains `wall_clock: "passed"`, `determinism: "passed"`, `signal_parity: "passed"`, `trade_parity: "passed"`
- WHEN a `nautilus_trade_fill` run reads gate status at result-classification time
- THEN the run output includes `result_class: "VALIDATED"`

#### Scenario: trade_parity gate warning — result_class EXPERIMENTAL

- GIVEN `fidelity_gates_summary.json` contains `trade_parity: "warning"` and the other three gates `"passed"`
- WHEN a `nautilus_trade_fill` run classifies its result
- THEN `result_class` is `"EXPERIMENTAL"`, not `"VALIDATED"`

#### Scenario: Any gate failed — result_class BLOCKED

- GIVEN `fidelity_gates_summary.json` contains at least one entry with `gate_status: "failed"`
- WHEN a `nautilus_trade_fill` run classifies its result
- THEN `result_class` is `"BLOCKED"`

#### Scenario: Missing fidelity_gates_summary.json — result_class EXPERIMENTAL

- GIVEN `fidelity_gates_summary.json` does not exist or cannot be read at classification time
- WHEN a `nautilus_trade_fill` run classifies its result
- THEN `result_class` defaults to `"EXPERIMENTAL"`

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
