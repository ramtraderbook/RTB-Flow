# Native Exit Timing Specification

## Purpose

Eliminate the window where `_current_position` is cleared synchronously after exit order
submission, before Nautilus confirms the fill via `on_position_closed`. This window is
operationally zero in backtest (synchronous SimulatedExchange fills) but dangerous for
live/async fills. The compat path and all existing parity/determinism test outputs MUST
remain bit-exact before and after.

## Requirements

| ID | Requirement | Level |
|----|-------------|-------|
| NET-1 | `_current_position` MUST NOT clear before `on_position_closed` fires | MUST |
| NET-2 | Compat path (`compat_fixed_slippage`) output MUST be bit-exact before and after | MUST |
| NET-3 | Parity and determinism suites MUST pass with identical outputs before AND after the fix | MUST |

---

### Requirement NET-1: Position Clear Deferred to Fill Confirmation

`_process_exit_inline` MUST NOT set `_current_position = None` synchronously after the
call to `_submit_native_exit`. Position clearing MUST occur only inside the
`on_position_closed` event handler, after Nautilus has confirmed the position is closed.
Between order submission and `on_position_closed`, `_current_position` MUST remain set to
the open trade value.

#### Scenario: Position remains set between submit and confirm

- GIVEN an open position and an exit signal triggered in `_check_exit_at_price`
- WHEN the exit order is submitted via `_submit_native_exit`
- THEN `_current_position` is NOT None immediately after submission
- AND `_current_position` becomes None only after `on_position_closed` fires

#### Scenario: No duplicate entry accepted during confirmation window

- GIVEN an exit order has been submitted but `on_position_closed` has not yet fired
- WHEN a new entry signal is evaluated by the strategy
- THEN the entry is rejected (position still considered open; `_current_position` is set)

---

### Requirement NET-2: Compat Path Bit-Exact

The fix to native exit timing MUST NOT change any output produced by the
`compat_fixed_slippage` execution path. All compat metrics, fills, and PnL calculations
MUST be bit-identical before and after the change is applied.

#### Scenario: Compat run matches reference

- GIVEN a reference compat run result recorded at the Slice 3 branch point
- WHEN the same run configuration executes after the native exit fix is applied
- THEN all metrics (net_pnl, win_rate, trade_count, fills) match the reference exactly

---

### Requirement NET-3: Parity and Determinism Gating

Slice 3 MUST be gated on all of the following test suites passing bit-identically both
BEFORE applying the native exit change (baseline) and AFTER:

- `test_native_parity*.py` (all files matching this glob)
- `test_backtest_determinism.py`
- `test_determinism_nautilus_fill.py`

Any failure in these suites at either checkpoint MUST block the Slice 3 PR from merging.

#### Scenario: Baseline confirmed before fix

- GIVEN the codebase at the Slice 3 branch point with Slices 1 and 2 already merged
- WHEN the parity and determinism suites run
- THEN all tests pass (baseline established)

#### Scenario: All suites pass after fix with identical outputs

- GIVEN the native exit timing fix applied on top of the confirmed baseline
- WHEN the parity and determinism suites run again
- THEN all tests pass and all numeric outputs are bit-identical to the baseline run
