# Design — fix-nautilus-preexisting-full-suite-failures

**Date:** 2026-06-06
**Change:** `fix-nautilus-preexisting-full-suite-failures`
**Phase:** `sdd-design`
**Status:** Ready for tasks/apply
**Scope:** Test-only changes in `backend_nautilus/tests/`. No production code changes.

---

## 1. Executive Summary

The remaining Nautilus full-suite failure is caused by a subprocess CLI test reading the persistent project-root `fidelity_gates_summary.json`. The CLI warning is intentionally suppressed when that file reports `gate_status: passed`, so the current warning test is environment-dependent.

The design fixes this with a narrow test helper/fixture that temporarily writes the desired gate summary at the exact project-root path used by `scripts/run_backtest_nautilus.py`, then restores the previous file state after each test. This preserves production CLI behavior and makes both warning branches deterministic.

A defensive VolumeProfile test will also assert that tuple/list OHLC contamination raises fast in the existing seed path. This is a regression guard only; production logic remains unchanged.

---

## 2. Design Decisions

### Decision 1 — Use project-root file restoration, not monkeypatching

**Decision:** Subprocess CLI tests will control gate status by temporarily writing `MASTER_ROOT / "fidelity_gates_summary.json"`.

**Rationale:** `test_cli_execution_mode_nautilus_trade_fill_warns_and_runs` invokes the CLI via `subprocess.run()`. Parent-process `monkeypatch.setattr()` cannot affect module globals inside the spawned Python process. The subprocess resolves `FIDELITY_GATES_SUMMARY` from `scripts/run_backtest_nautilus.py` as:

```python
PROJECT_ROOT = os.path.dirname(_SCRIPT_DIR)
FIDELITY_GATES_SUMMARY = os.path.join(PROJECT_ROOT, "fidelity_gates_summary.json")
```

Therefore the only test-only mechanism available without production changes is to write the expected JSON at that project-root file path and restore it afterward.

### Decision 2 — Keep helper local to `test_run_backtest_nautilus.py`

**Decision:** Add a local fixture/helper in `backend_nautilus/tests/test_run_backtest_nautilus.py`, not a global `conftest.py` fixture.

**Rationale:** Only two CLI tests need this side effect. Keeping the helper local reduces global fixture surface area and avoids surprising unrelated tests.

### Decision 3 — Restore exact previous file state

**Decision:** The fixture will preserve exact bytes of any pre-existing `fidelity_gates_summary.json` and restore them in `finally`. If the file did not exist before the test, it will be deleted after the test.

**Rationale:** The file is a project-root artifact that may contain useful gate results from previous manual runs. Tests must not destroy or permanently modify user state.

### Decision 4 — Test both native-warning branches

**Decision:** Update the existing test to force `untested` and add a new test for `passed` suppression.

**Rationale:** The CLI has two intentional behaviors:

- `untested` + no `--force-native` => warning banner contains `--force-native`.
- `passed` => warning banner is suppressed and native run still succeeds.

Testing both branches prevents future regressions while documenting the desired semantics.

---

## 3. File-Level Plan

| File | Change Type | Details |
|------|-------------|---------|
| `backend_nautilus/tests/test_run_backtest_nautilus.py` | Update test + add helper + add test | Add gate-summary restoration helper; update warning test to force `untested`; add passed-gates suppression test. |
| `backend_nautilus/tests/test_volume_profile_parity.py` | Add defensive test | Add non-scalar OHLC regression guard using existing VolumeProfile seed path. |

No production files are modified.

---

## 4. Helper / Fixture Design

### 4.1 Constants

`test_run_backtest_nautilus.py` already defines:

```python
MASTER_ROOT = Path("C:/Users/ramir/Desktop/RTB-Flow-v1.0")
```

Add:

```python
FIDELITY_GATES_SUMMARY = MASTER_ROOT / "fidelity_gates_summary.json"
```

### 4.2 Helper contract

Add a context-manager helper or fixture-backed writer. Recommended implementation shape:

```python
from contextlib import contextmanager

@contextmanager
def _temporary_fidelity_gate_summary(summary: dict):
    """Temporarily write project-root fidelity gate summary for subprocess CLI tests."""
    original_exists = FIDELITY_GATES_SUMMARY.exists()
    original_bytes = FIDELITY_GATES_SUMMARY.read_bytes() if original_exists else None
    try:
        FIDELITY_GATES_SUMMARY.write_text(json.dumps(summary), encoding="utf-8")
        yield
    finally:
        if original_exists and original_bytes is not None:
            FIDELITY_GATES_SUMMARY.write_bytes(original_bytes)
        else:
            FIDELITY_GATES_SUMMARY.unlink(missing_ok=True)
```

**Why context manager over autouse fixture:** The desired gate state differs per test (`untested` vs `passed`). Explicit `with` blocks make the side effect visible at each subprocess call site.

### 4.3 Summary payloads

Use helper functions for valid summaries to avoid duplicated fragile dicts:

```python
def _gate_summary(status: str) -> dict:
    base = {
        "gate_status": status,
        "failed_gates": [],
        "untested_gates": [],
        "nautilus_trader_available": True,
    }
    if status == "untested":
        base["untested_gates"] = ["wall_clock", "determinism", "signal_parity"]
    return base
```

**Important:** Include `nautilus_trader_available: True`. Without this field, `get_gate_status()` downgrades legacy summaries to `untested` with `summary_missing_environment_metadata`. The passed-gates suppression test requires a promotion-ready `passed` summary.

---

## 5. Exact Test Changes

### 5.1 Update `test_cli_execution_mode_nautilus_trade_fill_warns_and_runs`

Current behavior: the test assumes the project root has no passed gate summary and directly invokes the subprocess.

New behavior:

```python
def test_cli_execution_mode_nautilus_trade_fill_warns_and_runs(tmp_path):
    """--execution-mode nautilus_trade_fill warns when fidelity gates are untested."""
    if not AGG_TRADES.exists():
        pytest.skip(f"aggTrades not found: {AGG_TRADES}")

    out = str(tmp_path / "native_warning_test")
    with _temporary_fidelity_gate_summary(_gate_summary("untested")):
        result = subprocess.run(
            [PYTHON, str(CLI_SCRIPT),
             "--strategy", DIAG_STRATEGY,
             "--from",     TEST_DAY,
             "--to",       TEST_DAY,
             "--max-ticks", "10000",
             "--execution-mode", "nautilus_trade_fill",
             "--output", out],
            capture_output=True, text=True, timeout=300,
            cwd=str(NAUTILUS_ROOT),
        )

    assert result.returncode == 0, result.stderr[-1000:]
    combined = (result.stdout + result.stderr).lower()
    assert "warning" in combined
    assert "nautilus_trade_fill" in combined
    assert "--force-native" in combined
    with open(os.path.join(out, "metrics.json"), encoding="utf-8") as f:
        metrics = json.load(f)
    assert metrics["execution_mode"] == "nautilus_trade_fill"
    assert metrics["_source"] == "event_ledger"
```

Notes:

- Assert `"--force-native"`, not only `"force-native"`, to match the explicit CLI contract.
- Keep the metrics assertions unchanged.
- The context manager should only wrap the subprocess call. Assertions can happen after restoration because output files are independent of the gate file.

### 5.2 Add `test_cli_native_no_warning_when_gates_passed`

Add near the existing native execution-mode tests:

```python
def test_cli_native_no_warning_when_gates_passed(tmp_path):
    """Passed fidelity gates suppress native warning while preserving native execution."""
    if not AGG_TRADES.exists():
        pytest.skip(f"aggTrades not found: {AGG_TRADES}")

    out = str(tmp_path / "native_passed_gates_test")
    with _temporary_fidelity_gate_summary(_gate_summary("passed")):
        result = subprocess.run(
            [PYTHON, str(CLI_SCRIPT),
             "--strategy", DIAG_STRATEGY,
             "--from",     TEST_DAY,
             "--to",       TEST_DAY,
             "--max-ticks", "10000",
             "--execution-mode", "nautilus_trade_fill",
             "--output", out],
            capture_output=True, text=True, timeout=300,
            cwd=str(NAUTILUS_ROOT),
        )

    assert result.returncode == 0, result.stderr[-1000:]
    combined = (result.stdout + result.stderr).lower()
    assert "use --force-native to suppress this warning" not in combined
    with open(os.path.join(out, "metrics.json"), encoding="utf-8") as f:
        metrics = json.load(f)
    assert metrics["execution_mode"] == "nautilus_trade_fill"
    assert metrics["_source"] == "event_ledger"
    assert metrics["gate_status"] == "passed"
```

Assertion rationale:

- Avoid asserting that `"--force-native"` is globally absent if future unrelated help/debug output includes the flag name.
- Assert the warning sentence is absent, which is the actual banner behavior being tested.
- `gate_status == "passed"` verifies the subprocess consumed the temporary summary.

---

## 6. VolumeProfile Defensive Test Design

### 6.1 Import target

Use the private calculator directly because the observed TypeError path is in kline-based typical-price handling:

```python
from backend_nautilus.indicators.general.volume_profile import _KlineVPCalculator
```

The test file already imports `VolumeProfileCalculator`; extend the import rather than adding a separate import block.

### 6.2 Test case

Add near the seed/parity tests:

```python
def test_seed_from_klines_rejects_non_scalar_ohlc() -> None:
    """Defensive guard: tuple/list OHLC contamination must raise, not silently compute."""
    calc = _KlineVPCalculator(
        timeframe="1M",
        kline_source="kline_1h",
        max_klines=720,
    )

    bad_klines = [
        {"high": (84_000.0,), "low": 80_000.0, "close": 82_000.0, "volume": 100.0, "timestamp": REAL_DAY_MS},
        {"high": [84_100.0], "low": 80_100.0, "close": 82_100.0, "volume": 100.0, "timestamp": REAL_DAY_MS + 3_600_000},
    ]

    with pytest.raises((TypeError, ValueError)):
        calc.update_from_klines_1h(bad_klines)
```

Rationale:

- This uses the real public method on `_KlineVPCalculator` (`update_from_klines_1h`) and hits `_typical_price()` during `_build_profile()`.
- It covers both tuple and list contamination in one test.
- It does not require production validation changes. Current Python arithmetic/comparison already raises for non-scalar values.

---

## 7. Sequence Diagrams

### 7.1 Untested-gates warning test

```text
pytest test
  |
  | save original MASTER_ROOT/fidelity_gates_summary.json bytes
  | write {gate_status: untested, nautilus_trader_available: true}
  v
subprocess: scripts/run_backtest_nautilus.py
  |
  | get_gate_status() reads PROJECT_ROOT/fidelity_gates_summary.json
  | returns gate_status = untested
  | execution_mode = nautilus_trade_fill and no --force-native
  v
prints warning banner containing --force-native
  |
  | writes metrics.json with execution_mode/event ledger metadata
  v
pytest test restores original gate summary bytes or deletes temp-created file
```

### 7.2 Passed-gates suppression test

```text
pytest test
  |
  | save original gate summary bytes
  | write {gate_status: passed, nautilus_trader_available: true}
  v
subprocess: scripts/run_backtest_nautilus.py
  |
  | get_gate_status() returns passed
  | native warning condition is false
  v
runs native event-ledger mode without warning banner
  |
  | writes metrics.json with gate_status = passed
  v
pytest test restores original gate summary bytes or deletes temp-created file
```

---

## 8. Verification Plan

### 8.1 Targeted tests

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  -m pytest backend_nautilus/tests/test_run_backtest_nautilus.py::test_cli_execution_mode_nautilus_trade_fill_warns_and_runs -v --tb=short

C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  -m pytest backend_nautilus/tests/test_run_backtest_nautilus.py::test_cli_native_no_warning_when_gates_passed -v --tb=short

C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  -m pytest backend_nautilus/tests/test_volume_profile_parity.py::test_seed_from_klines_rejects_non_scalar_ohlc -v --tb=short
```

### 8.2 Full relevant suite

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  -m pytest backend_nautilus/tests/test_run_fidelity_gates.py \
  backend_nautilus/tests/test_run_backtest_nautilus.py \
  backend_nautilus/tests/test_volume_profile_parity.py -q --tb=short
```

### 8.3 Idempotency check

Run the full relevant suite twice. Expected result: both runs pass with zero failures and leave `fidelity_gates_summary.json` in its pre-test state.

### 8.4 Diff guard

```bash
git diff --stat HEAD
```

Expected: only these test files changed:

- `backend_nautilus/tests/test_run_backtest_nautilus.py`
- `backend_nautilus/tests/test_volume_profile_parity.py`

---

## 9. Rollback Plan

Rollback is test-only:

```bash
git checkout -- backend_nautilus/tests/test_run_backtest_nautilus.py \
  backend_nautilus/tests/test_volume_profile_parity.py
```

If a test run is interrupted while the temporary gate summary is written, manually restore/delete:

```bash
# Inspect before changing; do not delete if it contains a wanted manual gate result.
# Path: C:/Users/ramir/Desktop/RTB-Flow-v1.0/fidelity_gates_summary.json
```

The helper is designed to restore automatically in normal pytest cleanup, including assertion failures.

---

## 10. Fidelity Considerations

| Area | Impact | Reason |
|------|--------|--------|
| Backtest determinism | None | No backtest engine or indicator production code changes. |
| Live/paper parity | None | Tests only; no Nautilus actor/exchange behavior changes. |
| Wall-clock leaks | None | No time logic changes. |
| Native fill fidelity | None | CLI warning branch tests only; execution mode behavior unchanged. |
| User state | Low risk | Project-root gate summary is temporarily modified but exact bytes are restored. |

**Verdict:** No fidelity risk. The only side effect is a controlled, restored test fixture around an existing project-root artifact.

---

## 11. Risks and Mitigations

| Risk | Likelihood | Impact | Mitigation |
|------|------------|--------|------------|
| Test interrupted during gate-summary mutation | Low | Leaves temporary summary in project root | Helper uses `finally`; document manual recovery path. |
| Parallel pytest workers race on the same project-root file | Low | Flake under `pytest-xdist` | These CLI tests should not run concurrently. If xdist is introduced, mark this module/test group serial or add an interprocess file lock. |
| `passed` payload downgraded to `untested` | Low | Suppression test fails | Include `nautilus_trader_available: True` in summary. |
| Future CLI changes warning wording | Low | Brittle text assertion | Assert absence/presence of the specific current banner sentence, not broad unrelated output. |

---

## 12. Ready-for-Apply Checklist

- [ ] Add local gate-summary helper to `test_run_backtest_nautilus.py`.
- [ ] Update warning test to wrap subprocess with `untested` summary.
- [ ] Add passed-gates suppression test.
- [ ] Add `_KlineVPCalculator` non-scalar OHLC defensive test.
- [ ] Run targeted tests.
- [ ] Run full relevant suite twice for idempotency.
- [ ] Confirm production files unchanged.
