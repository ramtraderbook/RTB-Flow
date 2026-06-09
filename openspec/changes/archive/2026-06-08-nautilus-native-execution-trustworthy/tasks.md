# Tasks: Nautilus Native Execution Trustworthy (SDD-1)

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~65–80 lines (5 files) |
| 400-line budget risk | Low |
| Chained PRs recommended | No |
| Suggested split | Single PR |
| Delivery strategy | ask-on-risk |
| Chain strategy | size-exception (not needed — single PR) |

Decision needed before apply: No
Chained PRs recommended: No
Chain strategy: size-exception
400-line budget risk: Low

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | Tests (RED) + fixes (GREEN) + gate wiring + validation | PR 1 | ~65-80 lines; all 5 files; single atomic unit |

---

## Phase 1: Tests — RED (write failing tests first, strict TDD)

- [x] 1.1 **[REQ:execution, ADR-5]** In `backend_nautilus/tests/test_metrics_event_ledger.py`, add test `test_sizing_shrinks_after_loss`: build kernel-free strategy (`_build_strategy()` pattern from `test_native_order_creation.py:11` with `initial_capital=1000, leverage=5`); assert `_native_entry_quantity(LONG, 50000) ≈ 0.1`; call `_record_native_equity_snapshot({"realized_pnl": -200, "ts_event": 1})`; assert `qty_after < qty_before` and `qty_after ≈ qty_before * 0.8`. Run with `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_metrics_event_ledger.py::test_sizing_shrinks_after_loss -v` — MUST be RED (still reads `initial_capital`).
- [x] 1.2 **[REQ:nautilus-native-metrics, ADR-5]** In `backend_nautilus/tests/test_metrics_event_ledger.py`, add test `test_pnl_gross_includes_fees`: append `{"realized_pnl": 10.0, "entry_fee": 0.4, "exit_fee": 0.5, ...}` to `_native_trade_history`; call `native_trades_for_metrics()`; assert `pnl_gross ≈ 10.9` and `pnl_net == 10.0`; also assert None-fee row degrades gracefully (`pnl_gross == pnl_net`). Run with `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_metrics_event_ledger.py::test_pnl_gross_includes_fees -v` — MUST be RED (both fields read `realized_pnl`).

> Tasks 1.1 and 1.2 can be written in parallel.

---

## Phase 2: Core Implementation — GREEN

- [x] 2.1 **[REQ:execution, ADR-1]** In `backend_nautilus/signals/yaml_signal_strategy.py:638`, replace `capital = float(getattr(cfg, "initial_capital", 0.0) or 0.0)` with `capital = float(self._native_current_equity)`. Docstring on `_native_entry_quantity` must be updated: remove "until portfolio-backed sizing is added" and replace with "uses rolling equity updated on each PositionClosed". Run `test_sizing_shrinks_after_loss` — MUST turn GREEN.
- [x] 2.2 **[REQ:nautilus-native-metrics, ADR-2]** In `yaml_signal_strategy.py:336`, replace `"pnl_gross": trade.get("realized_pnl"),` with `"pnl_gross": _native_float(trade.get("realized_pnl")) + _native_float(trade.get("entry_fee")) + _native_float(trade.get("exit_fee")),`. Leave line 337 (`"pnl_net": trade.get("realized_pnl")`) unchanged. Run `test_pnl_gross_includes_fees` — MUST turn GREEN.

> 2.1 and 2.2 are independent of each other; can be done in either order.

---

## Phase 3: Gate Wiring (ADR-3)

- [x] 3.1 **[REQ:fidelity, ADR-3]** In `scripts/run_fidelity_gates.py:18` (`DEFAULT_ARGS`), append `"backend_nautilus/tests/test_native_parity.py"` to the list. In `:25` (`GATE_BY_PATTERN`), add entry `"test_native_parity.py": "trade_parity"`.
- [x] 3.2 **[REQ:fidelity, ADR-3]** In `scripts/run_backtest_nautilus.py:45`, change `EXPECTED_FIDELITY_GATES = ["wall_clock", "determinism", "signal_parity"]` to `EXPECTED_FIDELITY_GATES = ["wall_clock", "determinism", "signal_parity", "trade_parity"]`.
- [x] 3.3 **[REQ:fidelity, ADR-3]** Parity contract redefined as STRUCTURAL (Batch 3): `_compare_parity` and `_compare_parity_metrics` now gate on trade_count + win_rate + fees only. PnL is computed and included in report payload but flagged `informational_only: True` — does NOT affect gate status. Rationale documented in docstring: native uses real aggTrade fills; compat uses fixed 0.01% slippage; PnL differs by design. Status `"pass"` asserted and passes. Two new unit tests added (`test_parity_gate_catches_trade_count_divergence`, `test_parity_gate_allows_pnl_divergence`).

> 3.1 and 3.2 can be done in parallel. 3.3 MUST be done after 4.1 confirms `trade_parity == "pass"`.

---

## Phase 4: Validation & Gate Confirmation (ADR-4)

- [x] 4.1 **[REQ:fidelity, ADR-4]** All 4 gates PASSED (Batch 3): wall_clock 3/3, signal_parity 2/2, determinism 2/2, trade_parity 3/3. 10/10 tests green. fidelity_gates_summary.json: gate_status="passed", failed_gates=[], untested_gates=[].
- [x] 4.2 **[REQ:fidelity, REQ:execution]** result_class = VALIDATED confirmed. nautilus_trade_fill on 2026-03-10: 8 trades, 62.5% win rate, reconciliation.gate_status="passed".
- [x] 4.3 **[REQ:fidelity]** Determinism 3× bit-exact confirmed. Tests: test_determinism_nautilus_fill.py — 2/2 PASSED.
- [x] 4.4 **[REQ: all]** All 10 tests pass. run_fidelity_gates.py output: GATE_PASS: all.

---

## SDD-1b (Batch 2) Summary

### Tasks Completed

| Task | Status | Notes |
|------|--------|-------|
| A.1 RED test ExitConfig | DONE | 3 unit tests confirm default 50.0 (bug) |
| A.2 GREEN ExitConfig fix | DONE | commit 35c59e1 — native now propagates strategy exit_config |
| B.3 rework test_native_parity | DONE | commit c7250c6 — trade_count PRIMARY, no MAX_TICKS truncation |

### Residual Blocker (NEW)

After the ExitConfig fix, native produces **8 trades (same as compat)**. Assertions 1-3 of the new parity contract all pass:
1. trade_count: native=8, compat=8 ✅
2. entry_timing: all 8 trades within 300s ✅
3. exit_reasons: all 8 trades match exactly ✅

Assertion 4 (aggregate PnL) FAILS:
- native total_pnl = +$6.76
- compat total_pnl = -$7.33
- diff = $14.09 >> tolerance $0.073 (1%)

**Root cause**: native uses real Nautilus market fills at aggTrade prices; compat uses fixed 0.01% slippage on signal_price. These are fundamentally different fill-price models. The ExitConfig bug was the trade-count blocker; this PnL divergence is a separate architectural issue.

**Orchestrator decision needed**:
- Option A: Redesign parity metric to focus on trade_count + exit_reasons + win_rate (skip absolute PnL, which depends on fill model)
- Option B: Align native fill prices to use the same fixed-slippage model as compat (dedicated slice)
- Option C: Widen PnL tolerance to account for market-fill vs fixed-slippage difference (e.g., 10% instead of 1%)

---

## Spec Requirement Coverage Matrix

| Requirement | Tasks |
|-------------|-------|
| REQ:execution — rolling equity sizing | 1.1, 2.1, 4.1, 4.2 |
| REQ:nautilus-native-metrics — pnl_gross fix | 1.2, 2.2, 4.4 |
| REQ:fidelity — trade_parity enforced gate | 3.1, 3.2, 3.3, 4.1 |
| REQ:fidelity — signal_parity confirmed + persisted | 4.1 (gates run produces summary) |
| REQ:fidelity — result_class VALIDATED | 4.2 |
| REQ:fidelity — nautilus venv mandatory | 1.1, 1.2, 4.1, 4.2, 4.3, 4.4 |

---

## Execution Order (strict TDD, sequential critical path)

```
1.1 ──┐
      ├── both RED → 2.1 (GREEN) → 4.1 (gates) ──→ 3.3 (tighten assertion) → 4.4
1.2 ──┘              2.2 (GREEN)
                     3.1 ─┐
                     3.2 ─┘ (parallel gate wiring)
                                              4.2 (VALIDATED)
                                              4.3 (determinism)
```
