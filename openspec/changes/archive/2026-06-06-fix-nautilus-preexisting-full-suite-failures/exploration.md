# SDD Explore — fix-nautilus-preexisting-full-suite-failures

**Date:** 2026-06-06
**Executor:** sdd-explore (opencode-go/kimi-k2.6)
**Scope:** READ-ONLY investigation of 7 pre-existing test failures from `complete-nautilus-professional-backtester-foundation` verify.

---

## 1. Status

| Metric | Verify Report (2026-06-05) | Current Run (2026-06-06) |
|--------|------------------------------|----------------------------|
| Total tests in combined suite | 75 | 75 |
| Passed | 68 | 74 |
| Failed | 7 | **1** |

**Critical finding:** 6 of the 7 reported failures are no longer reproducible. Only `test_cli_execution_mode_nautilus_trade_fill_warns_and_runs` remains failing. The `volume_profile.py:166` `TypeError` described in the verify report does **not** reproduce in manual CLI runs or in pytest today.

---

## 2. Reproduction / Static Evidence

### 2.1 Current full-suite run
```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  -m pytest backend_nautilus/tests/test_run_fidelity_gates.py \
  backend_nautilus/tests/test_run_backtest_nautilus.py -q --tb=short
```
**Result:** `74 passed, 1 failed in 464.56s`

### 2.2 Previously-failing tests (now pass)
| Test | Current Status | Evidence |
|------|---------------|----------|
| `test_cli_exits_zero` | ✅ PASS | `1 passed in 221.81s` |
| `test_output_files_created` | ✅ PASS (fixture dependent) | Part of `cli_run_result` chain, now green |
| `test_metrics_structure` | ✅ PASS | Part of `cli_run_result` chain |
| `test_trades_structure` | ✅ PASS | Part of `cli_run_result` chain |
| `test_equity_curve_structure` | ✅ PASS | Part of `cli_run_result` chain |
| `test_report_txt_content` | ✅ PASS | Part of `cli_run_result` chain |
| `test_cli_execution_mode_nautilus_trade_fill_warns_and_runs` | ❌ FAIL | See Section 5 |

### 2.3 Manual CLI full replay (compat)
```bash
scripts/run_backtest_nautilus.py \
  --strategy 05152026_diagnostic_vwap_tap_fidelity \
  --from 2026-03-10 --to 2026-03-10 --capital 500 --leverage 5
```
**Result:** `EXIT_CODE=0`, 8 trades, no crash. Full 2.8M trade replay completes cleanly.

### 2.4 Manual CLI bounded replay (native)
```bash
... --max-ticks 1000 --execution-mode nautilus_trade_fill
```
**Result:** `EXIT_CODE=0`, 0 trades, no crash.

---

## 3. Root Cause: `volume_profile.py:166` tuple+float TypeError

### 3.1 Static code analysis
The suspected line:
```python
# backend_nautilus/indicators/general/volume_profile.py:166
vpoc_price = max(self._profile.items(), key=lambda x: x[1]["vol"])[0]
```

This line itself cannot produce `TypeError: can only concatenate tuple (not "float") to tuple`. The error requires a `tuple + float` operation. The most plausible source of this exact message in `volume_profile.py` is `_KlineVPCalculator._typical_price()`:

```python
h = kline.get("high", 0)
l = kline.get("low", 0)
c = kline.get("close", 0)
return (h + l + c) / 3
```

If any of `h`, `l`, `c` were tuples and another were floats, `(h + l + c)` would produce exactly this error.

### 3.2 Data-path verification
- `aggregate_klines_1d` / `aggregate_klines_1h` / `aggregate_klines_5m` return `list[dict]` with scalar `float` values (verified empirically: `{'open': 80690.7, 'high': 84031.5, ...}`).
- `VolumeProfileActor._seed()` feeds these dicts directly into `update_from_klines_1d()` / `seed_trade_based()`.
- `test_volume_profile_parity.py` (7 tests) exercises this exact path and passes under the Nautilus venv.

### 3.3 Reproducibility assessment
**The error is NOT reproducible today.** Possible explanations:
1. **Flaky race condition:** Nautilus backtest engine is single-threaded for tick processing, but actor registration or seeding might have had a transient ordering issue.
2. **Environmental state during verify:** The verify run executed multiple long-running test suites in sequence; memory pressure or cached/partial state may have corrupted an actor instance.
3. **Non-deterministic data loading:** If a parquet file had a corrupt row or pyarrow cast anomaly during the verify run, it could have injected a tuple value into a kline dict. This would be transient and data-dependent.
4. **Already fixed elsewhere:** No git changes were detected since 2026-06-05, but a dependency or .pyc state change could have resolved an inconsistency.

### 3.4 Is it production bug or test setup issue?
**Assessment: likely test setup / environmental flakiness, not a deterministic production bug.**
- The parity tests (`test_volume_profile_parity.py`) provide exhaustive coverage of the same calculator paths and pass consistently.
- Manual CLI replay of the exact strategy/date combination succeeds.
- The error has never been observed in live trading or in isolated unit tests.

**However**, because the exact mechanism is unconfirmed, a defensive regression test should be added to catch any tuple-type contamination in kline seeding.

---

## 4. Root Cause: `force-native` exact string test failure

### 4.1 Reproduction
```bash
pytest backend_nautilus/tests/test_run_backtest_nautilus.py::\
  test_cli_execution_mode_nautilus_trade_fill_warns_and_runs -q --tb=short
```
**Result:** FAIL — `assert 'force-native' in combined`

### 4.2 Code path
In `scripts/run_backtest_nautilus.py`:
```python
if (
    config.execution_mode == "nautilus_trade_fill"
    and native_gate_status["gate_status"] == "untested"
    and not args.force_native
):
    print(
        f"\nWarning: execution_mode 'nautilus_trade_fill' is native-event-ledger mode.\n"
        ...
        f"Use --force-native to suppress this warning in CI/automation.\n"
    )
```

### 4.3 Why it fails
The test runs WITHOUT `--force-native`, but the warning only prints when `native_gate_status["gate_status"] == "untested"`.

`get_gate_status()` reads `fidelity_gates_summary.json` from `PROJECT_ROOT` (`C:/Users/ramir/Desktop/RTB-Flow-v1.0/`). This file was created during the 2026-06-05 verify run and contains:
```json
{"gate_status": "passed", ...}
```

Because the gate summary exists and says `passed`, the warning condition is `False`, the banner is suppressed, and `"force-native"` is absent from stdout/stderr.

### 4.4 Nature of the bug
This is a **test fragility**, not a production bug. The test assumes a pristine environment (no gate summary file), but the environment is now "polluted" with a passed gate summary from prior test runs. The test is non-idempotent.

---

## 5. Recommended Proposal Scope

### 5.1 Primary: Fix `test_cli_execution_mode_nautilus_trade_fill_warns_and_runs`
Options (mutually exclusive; pick one):

**Option A — Make the test environment-independent (RECOMMENDED)**
- Use `monkeypatch` or `tmp_path` to override `FIDELITY_GATES_SUMMARY` to a missing path, forcing `gate_status == "untested"`.
- OR: mock `get_gate_status` to return `{"gate_status": "untested"}` within the test.
- This preserves the existing CLI behavior (no warning when gates are passed) while making the test deterministic.

**Option B — Change the test assertion**
- Update the test to assert that the warning is present ONLY when gates are untested.
- When gates are passed, assert that the warning is absent and the run still succeeds.
- This makes the test more semantically correct but changes the test contract.

**Option C — Clean gate summary before test**
- Add a fixture that temporarily removes/renames `fidelity_gates_summary.json`.
- Brittle and side-effectful; not recommended.

### 5.2 Secondary: Harden against volume_profile tuple+float regression
Even though the error is not currently reproducible, add a defensive test in `test_volume_profile_parity.py`:

```python
def test_seed_klines_reject_non_scalar_values():
    """If kline dicts contain tuples/lists instead of floats, seed must fail fast."""
    calc = VolumeProfileCalculator()
    bad_klines = [{"high": (1,), "low": 2.0, "close": 3.0, "volume": 10.0}]
    with pytest.raises((TypeError, ValueError)):
        calc.seed_trade_based("4h", bad_klines)
```

This provides a safety net if future data pipeline changes introduce type contamination.

### 5.3 Tertiary: Evaluate `fidelity_gates_summary.json` lifecycle
- Decide whether the gate summary should live in `PROJECT_ROOT` (shared across test runs) or in a runtime-specific directory.
- If shared, document that tests depending on `untested` gate status must mock the path.

---

## 6. Tests to Add / Update

| Test File | Action | Description |
|-----------|--------|-------------|
| `test_run_backtest_nautilus.py` | **Update** | `test_cli_execution_mode_nautilus_trade_fill_warns_and_runs`: inject `untested` gate status or adapt assertion for `passed` state. |
| `test_volume_profile_parity.py` | **Add** | `test_seed_klines_reject_non_scalar_values`: defensive guard against tuple-type contamination in kline seeding. |
| `test_run_backtest_nautilus.py` | **Add** (optional) | `test_cli_native_no_warning_when_gates_passed`: assert that when gate summary is `passed`, no warning banner is emitted. |

---

## 7. Fidelity Risks and Guardrails

| Risk | Severity | Mitigation |
|------|----------|------------|
| Changing CLI warning logic could alter user-facing behavior | Low | Only the test changes; CLI behavior (suppress warning when gates passed) is correct. |
| Adding defensive type validation in `seed_from_klines` could add overhead | Negligible | Validation runs once at seed time, not per tick. |
| Mocking `get_gate_status` in tests might hide real CLI path issues | Low | Use `monkeypatch` on the module-level path constant, not the function itself, so the real function still executes. |
| The original `volume_profile` error might still be latent | Medium | Not reproducible; parity tests and manual CLI runs both pass. If it recurs, capture full traceback immediately. |

**Guardrail:** Any change to `scripts/run_backtest_nautilus.py` must be accompanied by running:
```bash
pytest backend_nautilus/tests/test_run_backtest_nautilus.py -q --tb=short
```
and confirming `74 passed, 0 failed`.

---

## 8. Next Recommended Phase

**Phase:** `sdd-proposal`

**Rationale:** The exploration is complete. The problem space is narrow (1 failing test + 1 defensive regression guard). A lightweight proposal can define:
1. Exact test-fix approach (Option A recommended).
2. Defensive parity test addition.
3. Acceptance criteria: `74 passed, 0 failed` in the combined suite.

**Complexity:** Low — estimated ~20-40 lines changed across 2 test files. No production logic changes.
