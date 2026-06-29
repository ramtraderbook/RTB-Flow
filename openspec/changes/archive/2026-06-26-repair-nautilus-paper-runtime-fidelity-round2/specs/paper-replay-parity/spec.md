# Delta for paper-replay-parity

> Change: repair-nautilus-paper-runtime-fidelity-round2
>
> Source: Round 2 fidelity repair — parity gate MUST validate the native `nautilus_trade_fill` lane.

## MODIFIED Requirements

### Requirement: Replay-Parity Gate Is Acceptance for Native Paper Path

The parity gate + live_recorder MUST be treated as automated proof that paper capture replayed via `run_backtest_nautilus` (same YAML/capital/leverage, `execution_mode=nautilus_trade_fill`) yields exact `trade_count`, direction seq, `exit_reason` seq; signal bars within ±1. The parity test MUST exercise the native `nautilus_trade_fill` execution lane — NOT `compat_fixed_slippage`. The test harness MUST provide a Nautilus kernel context for native order submission and fill processing.

(Previously: parity gate test defaulted to `compat_fixed_slippage` via `build_strategy()` without `execution_mode`, validating the wrong execution lane.)

#### Scenario: 1-day seeded paper + replay gate passes (native lane)

- GIVEN 1-day seeded paper native run producing a live_capture
- WHEN replayed via `run_backtest_nautilus` (same YAML/capital/leverage, `nautilus_trade_fill`)
- THEN gate asserts: exact `trade_count`, direction sequence, `exit_reason` sequence; signal bars within ±1
- AND `pytest .../test_paper_parity.py -q` (under `.venv-nautilus`) passes
- AND the test exercises `nautilus_trade_fill`, not `compat_fixed_slippage`

#### Scenario: Parity gate runs offline with synthetic data through native lane

- GIVEN synthetic capture and expected-trade fixtures with no network dependency
- WHEN the parity gate runs under `.venv-nautilus` (Python 3.14)
- THEN the gate completes through the native execution lane without any external network call

#### Scenario: Gate is not collected by default pytest

- GIVEN the default `pytest` invocation (standard venv, `testpaths = backend/tests`)
- WHEN pytest collects tests
- THEN `backend_nautilus/tests/test_paper_parity.py` is NOT collected
