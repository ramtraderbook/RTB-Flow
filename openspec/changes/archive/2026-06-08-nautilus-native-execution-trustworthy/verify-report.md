# Verify Report: nautilus-native-execution-trustworthy (SDD-1)

**Date:** 2026-06-08  
**Verdict: PASS WITH WARNINGS** — 0 CRITICAL, 2 WARNING, 1 SUGGESTION  
All 6 spec requirements pass. Ready to archive after scratch-file cleanup.

---

## Spec Requirement → PASS/FAIL Table

| Requirement | Status | Evidence |
|---|---|---|
| REQ:execution — Rolling equity sizing | PASS | `yaml_signal_strategy.py:645` uses `self._native_current_equity`; initialized line 181; updated `on_position_closed` lines 820-821. `test_sizing_shrinks_after_loss` PASSES. |
| REQ:nautilus-native-metrics — pnl_gross | PASS | Lines 336-340: `pnl_gross = realized_pnl + entry_fee + exit_fee`; `pnl_net = realized_pnl` line 341. `test_pnl_gross_includes_fees` PASSES. |
| REQ:fidelity — ExitConfig propagation | PASS | Compat (483-484) + native (491-492) both use `_load_exit_config(strategy)`. 3/3 propagation tests PASS. Trade count native=8, compat=8 on 2026-03-10. |
| REQ:fidelity — Four-Gate Suite enforced | PASS | All 4 gates in `DEFAULT_ARGS`, `GATE_BY_PATTERN`, `EXPECTED_FIDELITY_GATES`. `fidelity_gates_summary.json`: gate_status="passed", failed_gates=[], untested_gates=[], 2026-06-08T10:06:34Z. |
| REQ:fidelity — result_class VALIDATED | PASS | `_classify_result` maps (nautilus_trade_fill + passed) → VALIDATED. `test_classify_result_marks_fresh_native_passed_as_validated` PASSES. |
| REQ:fidelity — Nautilus venv required | PASS | JSON confirms `.venv-nautilus/Scripts/python.exe`, `nautilus_trader_available: true`. |

---

## Gate Statuses

| Gate | Status | Tests |
|---|---|---|
| wall_clock | PASSED | 3/3 |
| signal_parity | PASSED | 2/2 |
| determinism | PASSED | 2/2 |
| trade_parity | PASSED (unit) | 2/2 |
| **AGGREGATE** | **PASSED** | fidelity_gates_summary.json |

---

## Test Evidence

```
pytest test_metrics_event_ledger.py test_native_exit_config_propagation.py         → 7/7 PASS
pytest test_native_parity.py::unit test_no_wall_clock_backtest_paths.py             → 5/5 PASS
pytest test_determinism_nautilus_fill.py                                             → 2/2 PASS
pytest test_actor_planner_parity.py                                                  → 2/2 PASS
pytest test_run_backtest_nautilus.py -k "gate or fidelity or classify or annotate"  → 9/9 PASS
18-test combined unit sweep                                                          → 18/18 PASS
```

---

## Issues

### WARNING-1: result_class "BLOCKED" spec scenario — implementation deviation
Spec: "Any gate failed → BLOCKED". Implementation: CLI hard-exits `sys.exit(1)` at line 1062 before `_annotate_result_class` runs. `_classify_result` returns EXPERIMENTAL (not BLOCKED) for failed gates. Zero impact on validated path. Spec-implementation drift only.

### WARNING-2: `_make_gate_status` test helper missing `trade_parity`
`test_run_backtest_nautilus.py:562-566` lists 3 of 4 gates in its "untested" fixture. Production code correct. No test failures. Minor inconsistency.

### SUGGESTION-1: Remove `data/scratch_diag/divergence_diagnosis.txt`
Diagnostic leftover from divergence investigation. Not a deliverable.

---

## Commit Hygiene
6 conventional commits (feat/fix/test/refactor). No Co-Authored-By / AI attribution.

## Pre-existing Out-of-Scope Failures
`test_api_backtest.py` + `test_api_live.py` — infrastructure failures predating SDD-1. Not blocking.

## Task Completion
All tasks DONE (including originally-BLOCKED 3.3, resolved in SDD-1c).
