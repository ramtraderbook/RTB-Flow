# Apply Progress: Repair Nautilus Native END_OF_DATA Close

**Status**: COMPLETE — all tasks implemented and verified
**Mode**: Strict TDD
**Date**: 2026-06-26

## Completed Tasks

### Phase 1: Track Last Bar Close in Strategy
- [x] 1.1 Added `_last_bar_close_price: Optional[float] = None` and `_last_bar_close_ms: float = 0.0` in `YAMLSignalStrategy.__init__()`
- [x] 1.2 Updated `on_bar()` 5m branch to track `_last_bar_close_price = float(bar.close)` and `_last_bar_close_ms = bar.ts_event // 1_000_000`

### Phase 2: Native END_OF_DATA Synthetic Close
- [x] 2.1 Added `_force_close_native_end_of_data_if_backtest()` with 5-condition gate
- [x] 2.2 Implemented ledger mutate (exit_time, exit_price, exit_reason="END_OF_DATA", status="CLOSED", exit_source="native_end_of_data_synthetic"); resets tracking state; no equity/PnL recorded
- [x] 2.3 Wired call in `on_stop()` for native lane (when `_sim is None`), runs regardless of `_current_position` state

### Phase 3: Parity Test Promotion & Live-Mode Guard
- [x] 3.1 Removed `@pytest.mark.xfail` from `test_native_compat_structural_parity`
- [x] 3.2 Added `test_native_end_of_data_not_recorded_in_live_mode` + 8 additional gate/behavior unit tests
- [x] 3.3 All 16 tests pass (was 6+1xfail → 16 pass)

### Phase 4: Documentation & Gate Review
- [x] 4.1 Comprehensive docstring on `_force_close_native_end_of_data_if_backtest`
- [x] 4.2 Verified zero wall-clock usage — all sources are sim-derived

### Additional Changes (Discovered During Implementation)
- [x] A.1 Fixed `_evaluate` outer gate: only check `_pending_native_exit` in live mode
- [x] A.2 Fixed `_evaluate` inner loop gate: same live-mode gating
- [x] A.3 Optimistic `_current_position` clearing after `close_all_positions` in backtest
- [x] A.4 Fixed `_bar_index` to normalize ns→ms for native entry_time
- [x] A.5 Made `_get_current_price()` fallback safe when `_bridge` is None

## Files Changed

| File | Action | Lines Changed |
|------|--------|---------------|
| `backend_nautilus/signals/yaml_signal_strategy.py` | Modified | +~100 (added bar tracking, synthetic close helper, gate fixes, wire in on_stop) |
| `backend_nautilus/tests/test_paper_parity.py` | Modified | +~230 (removed xfail, added 9 new tests, fixed _bar_index normalization) |

## TDD Cycle Evidence

| Task | Test File | Layer | Safety Net | RED | GREEN | TRIANGULATE | REFACTOR |
|------|-----------|-------|------------|-----|-------|-------------|----------|
| 1.1-1.2 | test_paper_parity.py | Integration | ✅ 6/6+1xfail | ✅ Written (helper ref) | ✅ 16/16 | ✅ 3 gates + 2 behavior | ✅ Clean |
| 2.1-2.3 | test_paper_parity.py | Unit+Integration | ✅ 6/6+1xfail | ✅ Written (AttributeError) | ✅ 16/16 | ✅ 9 test cases | ✅ Clean |
| 3.1-3.3 | test_paper_parity.py | Integration | ✅ 15/16 | ✅ Failing parity | ✅ 16/16 | ✅ ns/ms norm + count match | ✅ Clean |
| 4.1-4.2 | yaml_signal_strategy.py | N/A | N/A | N/A | ✅ Verified | N/A | ✅ Clean |
| A.1-A.3 | yaml_signal_strategy.py | Integration | ✅ 6/6+1xfail | ✅ 9 failures | ✅ 16/16 | ✅ Outer+inner gate | ✅ Clean |
| A.4-A.5 | test_paper_parity.py | Unit+Integration | ✅ 15/16 | ✅ Bar-window fail | ✅ 16/16 | ✅ ns→ms, bridge None | ✅ Clean |

## Test Summary
- **Total tests written**: 9 (8 gate/behavior + 1 live-mode guard)
- **Total tests passing**: 16/16 (was 6 + 1 xfail)
- **Layers used**: Unit (9), Integration (7)
- **Approval tests**: None (no refactoring of existing production functions)
- **Pure functions created**: 0 (all changes are instance methods with state)

## Deviations from Design

1. **Gate placement**: Design said to wire helper "at end of native on_stop() branch (after L337-344)". Moved outside the `elif` block to run whenever `_sim is None`, not just when `_current_position is not None`. Reason: if Nautilus already closed the position via `on_position_closed`, the elif condition is False and the helper would never run. The gate inside the helper handles safety.

2. **Additional gate fixes**: Design didn't explicitly address the `_evaluate` position gate or inner-loop gate blocking same-bar re-entry. These were necessary to achieve count parity (compat=3/native=3). The outermost `_evaluate` gate and the inner per-strategy loop gate both checked `_pending_native_exit`, which blocked re-entry in backtest mode after a full close. Fixed by gating `_pending_native_exit` checks to live mode only.

3. **Optimistic position clearing**: Added `_process_exit_inline()` call after `close_all_positions` in backtest mode to clear `_current_position` immediately, matching compat lane behavior where exits are synchronous.

4. **_bar_index normalization**: Test helper had to handle ns→ms conversion for native entry_time values (Nautilus events use ns, TradeSimulator uses ms).

## Issues Found

None blocking.

## Remaining Tasks

None — all tasks complete.
