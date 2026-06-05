# Tasks: nautilus-fidelity-gates-ci-completion

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~370 |
| 400-line budget risk | Medium |
| Chained PRs recommended | Yes |
| Suggested split | PR1 → PR2 → PR3 (stacked-to-main) |
| Delivery strategy | auto-chain |
| Chain strategy | stacked-to-main |

Decision needed before apply: No
Chained PRs recommended: Yes
Chain strategy: stacked-to-main
400-line budget risk: Medium

## Implementation Order

PR1 (wall-clock) is independent and must land first. PR2 (signal parity) depends on PR1's test file naming. PR3 (gate wiring + metadata) is independent of ordering and can run in parallel with PR2 after PR1 lands.

---

## Phase 1: PR1 — Unified Wall-Clock Leak Detector

### RED Tests

- [x] **1.1** Create `backend_nautilus/tests/test_no_wall_clock_backtest_paths.py` — RED phase:
  - Add `test_wall_clock_monkeypatch_bounded_replay` that patches `time.time`, `time.monotonic`, and `datetime.now` to raise, then runs a bounded Nautilus replay (50k ticks, `2026-03-10`, strategy `05152026_diagnostic_vwap_tap_fidelity`)
  - Add `test_ast_scan_covers_signal_paths` asserting AST scan includes `signals/`, `market_mode`, `context_evaluator`, `trigger_evaluator` without false positives on allowlist entries
  - Run: `pytest backend_nautilus/tests/test_no_wall_clock_backtest_paths.py -v` — expect 2 failing tests

### GREEN Implementation

- [x] **1.2** In `test_no_wall_clock_backtest_paths.py` GREEN:
  - Implement `ASTBannedCallsScanner` covering `backend_nautilus/signals/`, `backend_nautilus/indicators/`, `backend_nautilus/backtest/` with allowlist entries documented by reason
  - Implement runtime monkeypatch gate: patch at import time via `pytest.importorskip` fallback, then run bounded replay asserting no `TimeLeakError`
  - Consolidate existing per-indicator allowlists from `test_no_wall_clock_*.py` files into one authoritative list
  - Run: `pytest backend_nautilus/tests/test_no_wall_clock_backtest_paths.py -v` — expect all green

### Cleanup

- [x] **1.3** Remove or deprecate old per-indicator wall-clock test files (`test_no_wall_clock_general.py`, etc.) after confirming unified gate covers them — no-op: no `test_no_wall_clock_*.py` files exist besides the unified gate file.
- [x] **1.4** Add skip logic to old files: `pytest.skip("superseded by test_no_wall_clock_backtest_paths.py")` so CI stays clean — no-op: no old per-indicator wall-clock files found.

---

## Phase 2: PR2 — Signal Parity Gate

### RED Tests

- [x] **2.1** In `backend_nautilus/tests/test_actor_planner_parity.py` — RED phase:
  - Rename test class to `TestSignalParityGate`; add marker `pytest.mark.signal_parity`
  - Add `test_dependency_plan_vs_full_plan_signal_equality` that runs bounded replay (50k ticks, strategy `05152026_diagnostic_vwap_tap_fidelity`) with both `actor_plan="dependency"` and `actor_plan="full"`; asserts `signal.type`, `signal.timestamp`, `signal.convergence_score`, `signal.market_mode`, and `strategy_name` identical between plans
  - Add `test_missing_dependency_detection_raises_before_replay` with synthetic missing dependency; asserts `PlanningError` or similar raised before `run_replay_loop` is called
  - Run: `pytest backend_nautilus/tests/test_actor_planner_parity.py -v -k signal_parity` — expect 2 failing tests

### GREEN Implementation

- [x] **2.2** Implement signal parity assertion in `TestSignalParityGate`:
  - Normalize signal records: extract `type`, `timestamp`, `convergence_score`, `market_mode`, `strategy_name` from `Signal` objects returned by both plans
  - Assert `len(dependency_signals) == len(full_signals)` and pairwise field equality
  - Assert `trade_history` equality (list of `(side, price, qty, ts)` tuples)
  - Run: `pytest backend_nautilus/tests/test_actor_planner_parity.py -v -k signal_parity` — expect all green

---

## Phase 3: PR3 — Gate Wiring + Execution Metadata Alignment

### RED Tests

- [x] **3.1** In `backend_nautilus/tests/test_run_backtest_nautilus.py` — RED phase:
  - Add `test_execution_metadata_untested_gates_warning_allow` asserting that when `nautilus_trade_fill` is selected and gate status is `untested`, backtest initializes with warning and `reconciliation.gate_status == "untested"`
  - Add `test_execution_metadata_failed_gates_hard_reject` asserting that when any gate has `failed` status, backtest initialization raises with error listing failed gate(s)
  - Add `test_execution_metadata_passed_gates_no_warning` asserting that when all gates `passed`, no experimental warning appears in logs and `reconciliation.gate_status == "passed"`
  - Run: `pytest backend_nautilus/tests/test_run_backtest_nautilus.py -v -k execution_metadata` — expect 3 failing tests

### GREEN Implementation

- [x] **3.2** In `scripts/run_backtest_nautilus.py` — GREEN:
  - Add `get_gate_status()` helper returning `"untested"`, `"failed"`, or `"passed"` based on `fidelity_gates_summary.json` presence and content
  - In `--execution-mode nautilus_trade_fill` initialization: apply three-state logic (warning+allow / hard-reject / no warning) using `get_gate_status()`
  - Add `reconciliation` block to `metrics.json` output with `gate_status`, `failed_gates`, `untested_gates` fields
  - Run: `pytest backend_nautilus/tests/test_run_backtest_nautilus.py -v -k execution_metadata` — expect all green

### Gate Script + CI Wiring (no tests needed — wiring only)

- [x] **3.3** Create `scripts/run_fidelity_gates.py`:
  - Canonical command: `python -m pytest backend_nautilus/tests -k "wall_clock or determinism or signal_parity" --tb=short`
  - Parse pytest output; print `GATE_FAIL: <gate>` or `GATE_PASS: all`
  - Exit code 1 if any gate fails
  - Run: `python scripts/run_fidelity_gates.py` — verify it executes and reports

- [x] **3.4** Create `.pre-commit-config.yaml`:
  - `pre-push` hook calling `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe scripts/run_fidelity_gates.py`
  - Install via `pre-commit install --hook-type pre-push`

- [x] **3.5** Create `.github/workflows/fidelity-gates.yml`:
  - Trigger on `push` and `pull_request` to `main`
  - Set up Python, install `backend_nautilus/requirements.txt`, run `python scripts/run_fidelity_gates.py`
  - Block job if exit code != 0
  - No matrix; follow existing `version.yml` style

### Spec Alignment

- [x] **3.6** Update `openspec/changes/nautilus-fidelity-gates-ci-completion/specs/execution/spec.md`:
  - Clarify three-state model: untested → warning+allow, tested-failed → hard-reject, tested-passed → no warning
  - Confirm `nautilus_l2_fill` always hard-rejects

- [x] **3.7** Update `openspec/changes/nautilus-fidelity-gates-ci-completion/specs/fidelity/spec.md`:
  - Mark unified wall-clock gate as the single authoritative gate; per-indicator tests are deprecated/regression-only
