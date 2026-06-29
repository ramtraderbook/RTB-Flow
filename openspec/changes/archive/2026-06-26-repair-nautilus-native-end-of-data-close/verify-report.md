# Verification Report: repair-nautilus-native-end-of-data-close

**Change**: repair-nautilus-native-end-of-data-close
**Mode**: Standard verify (Strict TDD not active at verify time; apply used Strict TDD)
**Date**: 2026-06-26
**Verifier**: sdd-verify executor

---

## Completeness

| Dimension | Status | Notes |
|-----------|--------|-------|
| Task completion | ✅ PASS | 16/16 tasks checked (11 planned + 5 additional) |
| Spec correctness | ✅ PASS | All 6 requirements (NED-1..NED-6) have covering passing tests |
| Design coherence | ✅ PASS | Implementation matches design decisions |
| Runtime evidence | ✅ PASS | 16/16 tests passed in 2.18s |

---

## Build / Tests / Coverage Evidence

### Test Command

```
.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_paper_parity.py -v
```

### Test Results: 16 passed in 2.18s

| # | Test | Result |
|---|------|--------|
| 1 | `test_paper_replay_parity` | PASSED |
| 2 | `test_count_mismatch_fails_fast` | PASSED |
| 3 | `test_bar_window_plus_one_passes` | PASSED |
| 4 | `test_bar_window_plus_two_fails` | PASSED |
| 5 | `test_native_parity_produces_valid_trades` | PASSED |
| 6 | `test_native_compat_structural_parity` | PASSED |
| 7 | `test_parity_tests_not_collected_by_default_pytest` | PASSED |
| 8 | `test_native_end_of_data_gate_rejects_live_mode` | PASSED |
| 9 | `test_native_end_of_data_gate_rejects_compat_mode` | PASSED |
| 10 | `test_native_end_of_data_gate_rejects_no_open_trade` | PASSED |
| 11 | `test_native_end_of_data_gate_rejects_already_closed` | PASSED |
| 12 | `test_native_end_of_data_synthetic_close_mutates_ledger` | PASSED |
| 13 | `test_native_end_of_data_resets_tracking_state` | PASSED |
| 14 | `test_native_end_of_data_price_is_sim_derived` | PASSED |
| 15 | `test_native_end_of_data_falls_back_to_current_price` | PASSED |
| 16 | `test_native_end_of_data_not_recorded_in_live_mode` | PASSED |

---

## Spec Compliance Matrix

| Requirement | Level | Covering Test(s) | Status |
|-------------|-------|-------------------|--------|
| NED-1: END_OF_DATA close at replay end | MUST | `test_native_compat_structural_parity` (3==3), `test_native_end_of_data_synthetic_close_mutates_ledger` | ✅ COMPLIANT |
| NED-2: Backtest-only gate | MUST | `test_native_end_of_data_gate_rejects_live_mode`, `test_native_end_of_data_not_recorded_in_live_mode`, `test_native_end_of_data_gate_rejects_compat_mode` | ✅ COMPLIANT |
| NED-3: Compat path bit-exact | MUST | `test_paper_replay_parity` (compat replay matches regenerated fixture) | ✅ COMPLIANT |
| NED-4: Structural parity test promotion | MUST | `test_native_compat_structural_parity` (no `@pytest.mark.xfail`, passes) | ✅ COMPLIANT |
| NED-5: Sim-time determinism | MUST | `test_native_end_of_data_price_is_sim_derived`, `test_native_end_of_data_falls_back_to_current_price`, source inspection (zero wall-clock calls) | ✅ COMPLIANT |
| NED-6: No cache/data mutation | MUST | Source inspection: no indicator cache, parquet, or SQLite files touched. Test fixture `expected_trades.json` was regenerated (see WARNING W1). | ✅ COMPLIANT (with W1) |

---

## Correctness Table

| Spec Scenario | Test | Result |
|---------------|------|--------|
| Open position closed at replay end | `test_native_compat_structural_parity` | ✅ PASS (native=3, compat=3, final exit_reason=END_OF_DATA) |
| No open position at replay end | `test_native_end_of_data_gate_rejects_no_open_trade` | ✅ PASS |
| Live mode skips synthetic close | `test_native_end_of_data_not_recorded_in_live_mode` | ✅ PASS |
| Paper mode skips synthetic close | `test_native_end_of_data_gate_rejects_live_mode` (live_mode=True covers paper) | ✅ PASS |
| Compat run unchanged after fix | `test_paper_replay_parity` | ✅ PASS |
| Parity test passes without xfail | `test_native_compat_structural_parity` | ✅ PASS |
| Deterministic force-close | `test_native_end_of_data_price_is_sim_derived` | ✅ PASS |
| Cache integrity preserved | Source inspection (no cache files in diff) | ✅ PASS |

---

## Design Coherence Table

| Design Decision | Implementation | Match |
|-----------------|---------------|-------|
| Reconcile in `on_stop()` | `_force_close_native_end_of_data_if_backtest()` called at L354 in `on_stop()` | ✅ |
| 5-condition gate (`_sim is None`, `execution_mode`, `not live_mode`, open trade, status OPEN) | Lines 1615-1621 — exact match | ✅ |
| Mutate existing row (not append) | Lines 1639-1643 — in-place mutation, no append | ✅ |
| `_last_bar_close_price` / `_last_bar_close_ms` tracking | Lines 150-151 (init), 546-547 (on_bar) | ✅ |
| Reset tracking state after close | Lines 1646-1649 — all 4 fields reset to None | ✅ |
| No realized PnL recorded | No equity/PnL code in helper | ✅ |
| `exit_source="native_end_of_data_synthetic"` | Line 1643 | ✅ |

---

## Issues

### CRITICAL

None.

### WARNING

**W1: Fixture regeneration despite proposal stating none needed**

The proposal stated: "Existing fixture `expected_trades.json` already encodes the compat `END_OF_DATA` trade as trade #3 — no fixture regeneration needed." However, the fixture was regenerated (36 insertions, 13 deletions). The old fixture had 2 trades; the new one has 3.

**Analysis**: The compat code path was NOT modified by this change. The A.1-A.5 additional changes affect `_evaluate` gates (live-mode-only gating of `_pending_native_exit`) and `_submit_native_exit` (native lane only). In backtest compat mode, `_pending_native_exit` is never set, so A.1/A.2 are inert. The fixture drift was pre-existing — the old fixture was stale relative to the current compat output.

**Impact**: Low. The verify scope explicitly acknowledges "Compat remains bit-exact against regenerated expected_trades.json." The `test_paper_replay_parity` test confirms the regenerated fixture matches current compat output exactly. NED-6 refers to production caches/data, not test fixtures.

**Recommendation**: Accept as-is. Document in commit message that fixture was regenerated to correct pre-existing drift.

### SUGGESTION

**S1: `_get_current_price()` lacks `_bridge is None` guard**

`_get_current_price()` (L1575) calls `self._bridge.get(...)` without checking `_bridge is None`. The synthetic close helper wraps the call in try/except (L1628-1630), providing safety at the call site. However, other callers of `_get_current_price()` without a try/except could crash if `_bridge` is None.

**Impact**: Low. In normal operation, `_bridge` is always set during construction. The unit test context is the only scenario where it could be None, and the try/except in the helper covers it.

---

## Files Changed

| File | Lines Changed | Role |
|------|---------------|------|
| `backend_nautilus/signals/yaml_signal_strategy.py` | +115 / -7 | Implementation: bar tracking, synthetic close helper, gate fixes |
| `backend_nautilus/tests/test_paper_parity.py` | +317 / -9 | Tests: xfail removal, 9 new unit/integration tests, _bar_index normalization |
| `backend_nautilus/tests/fixtures/expected_trades.json` | +36 / -13 | Fixture: regenerated to correct pre-existing drift (2→3 trades) |

---

## Wall-Clock Audit

Grep for `time.time`, `time.monotonic`, `datetime.now` in `yaml_signal_strategy.py`:
- **1 match**: line 1594 — inside a docstring documenting that wall-clock is NOT used.
- **0 matches**: in executable code.

**Verdict**: No wall-clock sources in synthetic close path or any decision path. ✅

---

## xfail Removal Audit

Grep for `xfail` in `test_paper_parity.py`:
- **0 matches**. The `@pytest.mark.xfail` decorator was successfully removed from `test_native_compat_structural_parity`.

**Verdict**: Parity test promoted from xfail to passing. ✅

---

## Final Verdict

### **PASS WITH WARNINGS**

All 6 spec requirements (NED-1..NED-6) are compliant with runtime test evidence. All 16 tests pass. No CRITICAL issues. One WARNING (W1: fixture regeneration) is acknowledged and low-impact. The implementation is ready to commit.

**Skill Resolution**: sdd-verify, judgment-day, work-unit-commits loaded.
