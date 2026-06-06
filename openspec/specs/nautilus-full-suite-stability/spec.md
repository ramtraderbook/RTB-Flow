# Delta Spec — nautilus-full-suite-stability

**Change:** `fix-nautilus-preexisting-full-suite-failures`
**Date:** 2026-06-05
**Phase:** `sdd-spec`
**Status:** Ready for design

---

## 1. Scope

Fix the 1 remaining deterministic test failure in the Nautilus combined suite and add 1 defensive regression guard. No production logic changes.

| Item | File | Type |
|------|------|------|
| Fix `test_cli_execution_mode_nautilus_trade_fill_warns_and_runs` | `backend_nautilus/tests/test_run_backtest_nautilus.py` | Update test |
| Add `test_cli_native_no_warning_when_gates_passed` | `backend_nautilus/tests/test_run_backtest_nautilus.py` | New test |
| Add `test_seed_from_klines_rejects_non_scalar_ohlc` | `backend_nautilus/tests/test_volume_profile_parity.py` | New test |

---

## 2. Normative Requirements (RFC 2119)

### REQ-1: CLI warning test MUST be environment-independent

The test `test_cli_execution_mode_nautilus_trade_fill_warns_and_runs` SHALL use `monkeypatch` to force `get_gate_status` to return `{"gate_status": "untested", ...}` within the test scope. The test MUST NOT depend on the presence or absence of `fidelity_gates_summary.json` in the project root.

**Rationale:** The current test fails when `fidelity_gates_summary.json` exists with `gate_status: "passed"`, because the CLI correctly suppresses the warning for tested gates. The test was asserting warning text that only appears when gates are untested, making it non-idempotent.

### REQ-2: Warning assertion MUST include `--force-native` text

When `get_gate_status` returns `gate_status: "untested"` and `--force-native` is NOT passed, the CLI MUST print a warning containing the substring `--force-native`. The patched test SHALL verify this substring appears in the combined stdout+stderr output.

### REQ-3: Warning suppression test for `gate_status: passed`

A newly added test `test_cli_native_no_warning_when_gates_passed` SHALL verify that when `get_gate_status` returns `gate_status: "passed"`, the `--force-native` warning banner does NOT appear in output and the process exits 0. This test MUST also use `monkeypatch` to be environment-independent.

### REQ-4: VolumeProfile seed MUST fail fast on non-scalar OHLC values

A defensive test `test_seed_from_klines_rejects_non_scalar_ohlc` SHALL provide kline dicts with tuple-typed OHLC values to `_KlineVPCalculator.seed_from_klines()` and assert that the call raises `TypeError` or `ValueError`. This protects against the `TypeError: can only concatenate tuple (not "float") to tuple` that was observed during the verify run at `volume_profile.py:166`.

**Rationale:** The root cause was likely transient data contamination, but the production code path (`_typical_price` → `(h + l + c) / 3`) offers no type validation. A defensive test ensures any future regression is caught with a clear error rather than a cryptic `tuple + float` TypeError.

### REQ-5: Production logic MUST NOT change

No modifications to `scripts/run_backtest_nautilus.py`, `backend_nautilus/indicators/general/volume_profile.py`, or any other production module. All changes are restricted to test files only.

**Rationale:** The CLI warning logic is correct (suppress warning when gates are passed). No production bug exists — the failure is purely a test-environment fragility.

### REQ-6: Full combined suite MUST pass

After changes, the combined Nautilus test suite MUST achieve 0 failures:

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  -m pytest backend_nautilus/tests/test_run_fidelity_gates.py \
  backend_nautilus/tests/test_run_backtest_nautilus.py \
  backend_nautilus/tests/test_volume_profile_parity.py -q --tb=short
```

Expected: 75 passed (or 76 with the new `test_cli_native_no_warning_when_gates_passed`), 0 failed.

---

## 3. Scenarios (Given/When/Then)

### Scenario 1: CLI warning test with forced `untested` gate status

```
Given  the test module test_run_backtest_nautilus.py
  And  monkeypatch overrides get_gate_status to return {"gate_status": "untested", "failed_gates": [], "untested_gates": ["test_equal_fill_rule", "test_bars_match_rule", "test_determinism_rule", "test_pnl_within_tolerance_rule", "test_no_wall_clock_rule"]}
  And  aggTrades for 2026-03-10 exist
  And  execution-mode is nautilus_trade_fill
  And  --force-native is NOT passed
 When  the CLI runs on 2026-03-10 with --max-ticks 10000
 Then  the process exits with returncode 0
  And  combined stdout+stderr contains "warning"
  And  combined stdout+stderr contains "nautilus_trade_fill"
  And  combined stdout+stderr contains "--force-native"
  And  metrics.json contains execution_mode == "nautilus_trade_fill"
  And  metrics.json contains _source == "event_ledger"
```

### Scenario 2: CLI warning is suppressed when gates are `passed`

```
Given  the test module test_run_backtest_nautilus.py
  And  monkeypatch overrides get_gate_status to return {"gate_status": "passed", "failed_gates": [], "untested_gates": []}
  And  aggTrades for 2026-03-10 exist
  And  execution-mode is nautilus_trade_fill
 When  the CLI runs on 2026-03-10 with --max-ticks 10000
 Then  the process exits with returncode 0
  And  combined stdout+stderr does NOT contain "--force-native" warning banner text
  And  metrics.json contains execution_mode == "nautilus_trade_fill"
```

### Scenario 3: VolumeProfile seed rejects tuple-typed OHLC values

```
Given  a _KlineVPCalculator instance with default parameters
  And  kline dicts with {"high": (84000,), "low": 80000.0, "close": 82000.0, "volume": 100.0}
 When  seed_from_klines is called with these klines
 Then  a TypeError or ValueError is raised
  And  the error message indicates a type mismatch (not a silent wrong result)
```

### Scenario 4: VolumeProfile seed rejects list-typed OHLC values

```
Given  a _KlineVPCalculator instance with default parameters
  And  kline dicts with {"high": [84000], "low": 80000.0, "close": 82000.0, "volume": 100.0}
 When  seed_from_klines is called with these klines
 Then  a TypeError or ValueError is raised
```

### Scenario 5: Idempotency — suite passes regardless of fidelity_gates_summary.json state

```
Given  fidelity_gates_summary.json exists at PROJECT_ROOT with gate_status: "passed"
  And  the full combined test suite
 When  the suite is executed
 Then  all tests pass (0 failures)
 When  the suite is executed a second time without changes
 Then  all tests pass (0 failures, identical results)
```

### Scenario 6: Production logic is unchanged

```
Given  the git working tree
 When  changes are applied
 Then  git diff --stat shows ONLY test files (test_run_backtest_nautilus.py, test_volume_profile_parity.py)
  And  no production .py files are modified
```

---

## 4. Implementation Constraints

1. **Monkeypatch target:** Use `monkeypatch.setattr("scripts.run_backtest_nautilus.get_gate_status", ...)` inside the test function scope. The module-level import path must match how `run_backtest_nautilus.py` imports `get_gate_status` (it is defined in the same module, so the patch target is `"__main__.get_gate_status"` or the fully-qualified module path when run via `subprocess`).

   **Important:** Since the CLI is invoked via `subprocess.run`, monkeypatching within the parent test process will NOT affect the subprocess. The correct approach is:
   - Set the `FIDELITY_GATES_SUMMARY` path constant to a nonexistent file via an environment variable or `tmp_path`, OR
   - Create a `conftest.py` fixture that writes a `fidelity_gates_summary.json` with `gate_status: "untested"` into the project root and cleans up afterward, OR
   - Add a `--gate-status-override` CLI argument for testing purposes (NOT recommended per REQ-5 — no production changes).

   **Recommended approach:** Override `FIDELITY_GATES_SUMMARY` by pointing it to a `tmp_path` file containing `{"gate_status": "untested", ...}` for Scenario 1, and to a file containing `{"gate_status": "passed", ...}` plus `nautilus_trader_available: true` for Scenario 2. This can be done via a `conftest.py` fixture that:
   - Sets the `FIDELITY_GATES_SUMMARY` environment variable or temp path.
   - Writes the desired gate summary JSON to that path.
   - Cleans up after the test.

   Since `get_gate_status()` reads the file at call time (not import time), and `FIDELITY_GATES_SUMMARY` is a module-level constant, the subprocess will pick up the correct path if we use a temporary path. The simplest deterministic approach:

   - For Scenario 1: Write a minimal file at `tmp_path / "fidelity_gates_summary.json"` containing `{"gate_status": "untested"}`, and use `monkeypatch.setattr("scripts.run_backtest_nautilus.FIDELITY_GATES_SUMMARY", str(tmp_path / "fidelity_gates_summary.json"))` — but this patches the *parent* process, not the subprocess.

   **Actual correct approach for subprocess CLI tests:** The test invokes the CLI as a subprocess. The `FIDELITY_GATES_SUMMARY` constant is resolved at module load time in the subprocess. The only way to control gate status from the parent test process is to manipulate the file at `PROJECT_ROOT / "fidelity_gates_summary.json"` (the default path). Options:

   - **Option A (fixture-based):** A session-scoped fixture that saves the existing `fidelity_gates_summary.json` (if any), writes the desired gate status for each test, and restores the original after the session. This is the most direct approach for subprocess tests.
   - **Option B (environment variable):** If the CLI script supports an env var override for the summary path, use it. Currently it does not (and REQ-5 forbids adding one).
   - **Option C (temp file + monkeypatch in-process):** If the test were refactored to call `get_gate_status()` directly rather than via subprocess, monkeypatch would work. But the test asserts CLI stdout behavior, so subprocess is required.

   **Chosen approach:** Option A. A `conftest.py` fixture that:
   - Before each relevant test: saves the original `fidelity_gates_summary.json` content (if any), then writes the desired gate status.
   - After the test: restores the original file (or deletes it if it didn't exist).

2. **VolumeProfile defensive test:** Import `_KlineVPCalculator` directly from `backend_nautilus.indicators.general.volume_profile`. Pass malformed kline dicts and assert exception type. This is an in-process test, no subprocess needed.

3. **No production code changes:** `git diff --stat` after the change MUST show only `test_run_backtest_nautilus.py` and `test_volume_profile_parity.py`.

---

## 5. Acceptance Criteria

```bash
# 1. Full combined suite — 0 failures
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  -m pytest backend_nautilus/tests/test_run_fidelity_gates.py \
  backend_nautilus/tests/test_run_backtest_nautilus.py \
  backend_nautilus/tests/test_volume_profile_parity.py -q --tb=short

# 2. Targeted re-run of the previously-failing test
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  -m pytest backend_nautilus/tests/test_run_backtest_nautilus.py::\
  test_cli_execution_mode_nautilus_trade_fill_warns_and_runs -v

# 3. New tests pass
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  -m pytest backend_nautilus/tests/test_run_backtest_nautilus.py::\
  test_cli_native_no_warning_when_gates_passed -v

C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  -m pytest backend_nautilus/tests/test_volume_profile_parity.py::\
  test_seed_from_klines_rejects_non_scalar_ohlc -v

# 4. Idempotency: run suite twice, identical results

# 5. Production files unchanged
git diff --stat HEAD  # Must show only test files
```

---

## 6. Fidelity Impact

| Dimension | Impact |
|-----------|--------|
| Determinism | None — test changes only |
| Parity (backtest ↔ live) | None — no indicator or engine changes |
| Wall-clock leaks | None |
| Data fidelity | None |

**Verdict:** Zero fidelity risk. No production code paths are touched.

---

## 7. Risks

| Risk | Likelihood | Impact | Mitigation |
|------|-----------|--------|------------|
| `conftest.py` fixture races with other subprocess tests writing `fidelity_gates_summary.json` | Low | Test flakes | Use `tmp_path` isolation or serialize the gate-status-dependent tests |
| `_KlineVPCalculator` import path changes | Low | Defensive test fails to import | Use full module path, add import guard |
| Future gate summary lifecycle change breaks other tests | Low | Other tests may need similar fixture | Document pattern in conftest docstring |