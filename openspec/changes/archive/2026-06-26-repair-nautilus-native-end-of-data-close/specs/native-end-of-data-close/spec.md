# Native End-of-Data Close Specification

## Purpose

Ensure the native `nautilus_trade_fill` backtest lane records a final `END_OF_DATA` close trade when the engine terminates with an open position, eliminating the trade-count divergence (compat=3 / native=2) currently masked by `test_native_compat_structural_parity` xfail. This behavior is strictly backtest-gated; live/paper/testnet runtimes MUST NOT synthesize closes.

## Requirements

| ID | Requirement | Level |
|----|-------------|-------|
| NED-1 | Native backtest lane MUST record END_OF_DATA close for open positions at replay end | MUST |
| NED-2 | END_OF_DATA close MUST be gated to backtest/non-live mode only | MUST |
| NED-3 | Compat path output MUST remain bit-exact (no changes to compat lane) | MUST |
| NED-4 | Structural parity test MUST promote from xfail to passing | MUST |
| NED-5 | Force-close price MUST derive from sim-time / bar close, never wall-clock | MUST |
| NED-6 | No cache or data mutation | MUST |

---

### Requirement NED-1: END_OF_DATA Close at Replay End

When the native backtest engine terminates and `_native_open_trade` is still OPEN, the system MUST record a synthetic close trade in the native ledger with `exit_reason="END_OF_DATA"` at the last-known bar close price.

#### Scenario: Open position closed at replay end

- GIVEN a native backtest run where an entry was filled and no exit triggered before data exhaustion
- WHEN the engine terminates after processing the final tick
- THEN the native ledger contains a close trade with `exit_reason="END_OF_DATA"`
- AND the native `trade_count` equals the compat `trade_count` for the same run

#### Scenario: No open position at replay end

- GIVEN a native backtest run where all positions were closed before data exhaustion
- WHEN the engine terminates
- THEN no synthetic END_OF_DATA trade is recorded
- AND the native ledger is unchanged from the last real close

---

### Requirement NED-2: Backtest-Only Gate

The END_OF_DATA synthetic close MUST NOT execute when `live_mode=True`. Live, paper, and testnet runtimes SHALL NOT synthesize ledger closes; the real exchange owns position closure.

#### Scenario: Live mode skips synthetic close

- GIVEN a native strategy running with `live_mode=True`
- WHEN the strategy's stop lifecycle hook fires
- THEN no END_OF_DATA trade is recorded in any ledger
- AND the open position remains as-is for the real exchange to handle

#### Scenario: Paper mode skips synthetic close

- GIVEN a native strategy running in paper trading mode (`live_mode=True`)
- WHEN the strategy stops
- THEN no END_OF_DATA trade is synthesized

---

### Requirement NED-3: Compat Path Bit-Exact

The compat `compat_fixed_slippage` execution path MUST produce identical output before and after this change. No compat code path is modified.

#### Scenario: Compat run unchanged after fix

- GIVEN a reference compat run result
- WHEN the same configuration executes after the END_OF_DATA fix
- THEN all compat metrics, fills, trade_count, and PnL are bit-identical

---

### Requirement NED-4: Structural Parity Test Promotion

`test_native_compat_structural_parity` MUST transition from `@pytest.mark.xfail` to a standard passing assertion. The test SHALL verify trade count, direction sequence, exit_reason sequence, and bar-window tolerance. PnL is NOT asserted.

#### Scenario: Parity test passes without xfail

- GIVEN the END_OF_DATA fix is applied
- WHEN `test_native_compat_structural_parity` runs
- THEN `native_trade_count == compat_trade_count` (3 == 3)
- AND direction sequences match
- AND exit_reason sequences match (including END_OF_DATA as final)
- AND the test has no `@pytest.mark.xfail` decorator

---

### Requirement NED-5: Sim-Time Determinism

The force-close price and timestamp MUST derive from simulation time (`_last_eval_ms`) and last bar close. No wall-clock (`time.time()`, `datetime.now()`, `time.monotonic()`) SHALL be used.

#### Scenario: Deterministic force-close across runs

- GIVEN two identical backtest runs with the same data and config
- WHEN both runs reach data exhaustion with an open position
- THEN the END_OF_DATA close trade has identical price and timestamp in both runs

---

### Requirement NED-6: No Cache or Data Mutation

The fix MUST NOT modify cached indicator data, parquet fixtures, SQLite databases, or any persisted data artifact.

#### Scenario: Cache integrity preserved

- GIVEN a populated indicator cache before the fix
- WHEN backtests run after the fix is applied
- THEN cache files are unchanged (no hash delta, no regeneration triggered)
