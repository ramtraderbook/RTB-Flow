# Delta for Fidelity

## ADDED Requirements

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

## MODIFIED Requirements

### Requirement: result_class Classification Based on All Four Gates

A `nautilus_trade_fill` backtest run MUST be classified as `result_class: "VALIDATED"` if and only if all four gates (`wall_clock`, `determinism`, `signal_parity`, `trade_parity`) report `gate_status: "passed"` in `fidelity_gates_summary.json`. Any other combination MUST classify as `result_class: "EXPERIMENTAL"`. A run that never reads `fidelity_gates_summary.json` MUST default to `"EXPERIMENTAL"`.

`result_class: "SCREENING"` applies only to indicator-cache-based runs (existing definition; unchanged). `result_class: "BLOCKED"` applies when gates explicitly fail (not skipped or absent). When `nautilus_trade_fill` mode encounters a failed gate at initialization, the CLI hard-exits with a non-zero exit code before `result_class` is produced.

`compat_fixed_slippage` runs MUST always produce `result_class: "VALIDATED"` regardless of gate status. Compat is a baseline reference, not subject to native-mode gate checks.

(Previously: compat mode was canonical and always VALIDATED; native mode required explicit opt-in and could produce EXPERIMENTAL results with reconciliation metadata. Now native is default, compat is an explicit fallback.)

#### Scenario: All four gates passed — result_class VALIDATED

- GIVEN `fidelity_gates_summary.json` contains `wall_clock: "passed"`, `determinism: "passed"`, `signal_parity: "passed"`, `trade_parity: "passed"`
- WHEN a `nautilus_trade_fill` run reads gate status at result-classification time
- THEN the run output includes `result_class: "VALIDATED"`

#### Scenario: trade_parity gate warning — result_class EXPERIMENTAL

- GIVEN `fidelity_gates_summary.json` contains `trade_parity: "warning"` and the other three gates `"passed"`
- WHEN a `nautilus_trade_fill` run classifies its result
- THEN `result_class` is `"EXPERIMENTAL"`, not `"VALIDATED"`

#### Scenario: Any gate failed — hard-exit or result_class BLOCKED

- GIVEN `fidelity_gates_summary.json` contains at least one entry with `gate_status: "failed"` for a `nautilus_trade_fill` run
- WHEN result classification is attempted
- THEN either: (a) the CLI hard-exits with non-zero exit code, OR (b) a result artifact is produced with `result_class: "BLOCKED"`

#### Scenario: Missing fidelity_gates_summary.json — result_class EXPERIMENTAL

- GIVEN `fidelity_gates_summary.json` does not exist or cannot be read
- WHEN a `nautilus_trade_fill` run classifies its result
- THEN `result_class` defaults to `"EXPERIMENTAL"`

#### Scenario: Compat mode always VALIDATED regardless of gates

- GIVEN a `compat_fixed_slippage` run with any gate status (passed, failed, or missing)
- WHEN result classification occurs
- THEN `result_class` is `"VALIDATED"`

### Requirement: Cache Results Remain SCREENING Only

Any backtest result produced using an indicator cache (`cache_mode = "nautilus_native"` or `"legacy"`) MUST be classified as `result_class: "SCREENING"` regardless of execution mode or gate status. Screened results MUST NOT be treated as validation-grade edge evidence. This requirement is unchanged from the existing spec but is restated here to preserve the acceptance boundary amid the default promotion: making `nautilus_trade_fill` the default does NOT change SCREENING semantics for cached results.

(Previously: SCREENING semantics existed but were not explicitly restated in the context of native-as-default.)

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