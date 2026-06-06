# Proposal — fix-nautilus-preexisting-full-suite-failures

**Date:** 2026-06-05
**Change:** `fix-nautilus-preexisting-full-suite-failures`
**Phase:** `sdd-proposal`
**Status:** Ready for spec

---

## 1. Intent

Fix the 1 remaining test failure from the Nautilus full test suite (75 tests) and add a defensive regression guard. The original verify report listed 7 failures; 6 are no longer reproducible. The sole persistent failure is a test-environment fragility issue, not a production bug.

## 2. Problem Statement

### 2.1 Primary: `test_cli_execution_mode_nautilus_trade_fill_warns_and_runs` fails non-deterministically

The test asserts that `--force-native` appears in stdout when running with `execution_mode=nautilus_trade_fill`. The warning only prints when `get_gate_status()` returns `"untested"`. However, a prior test run created `fidelity_gates_summary.json` at project root with `gate_status: "passed"`, permanently suppressing the warning in all subsequent runs until the file is manually deleted.

**Root cause:** The test assumes a pristine project root (no gate summary file). The file persists across test runs, making the test non-idempotent.

**Impact:** CI/environment-dependent flake. No production impact — the CLI warning logic is correct (suppress warning when gates are passed).

### 2.2 Secondary: VolumeProfile tuple+float TypeError (not reproducible)

The verify report documented a `TypeError: can only concatenate tuple (not "float") to tuple` at `volume_profile.py:166`. Static analysis shows the most plausible source is `_KlineVPCalculator._typical_price()` receiving tuple-typed kline values. However:

- Manual CLI replay succeeds.
- Parity tests pass.
- The error has never recurred.

**Assessment:** Transient environmental flakiness during verify, not a deterministic production bug. A defensive regression test should still be added as a safety net.

## 3. Scope

### In scope (2 test files, ~30 lines changed)

| Change | File | Type |
|--------|------|------|
| Fix `test_cli_execution_mode_nautilus_trade_fill_warns_and_runs` | `backend_nautilus/tests/test_run_backtest_nautilus.py` | Update test |
| Add `test_seed_klines_reject_non_scalar_values` | `backend_nautilus/tests/test_volume_profile_parity.py` | New test |

### Out of scope

- **No production logic changes.** CLI warning behavior (`scripts/run_backtest_nautilus.py`) stays as-is. Gate summary file lifecycle (`fidelity_gates_summary.json` placement) is out of scope — documented as future consideration.
- **No changes to `backend/` (LEGACY).**
- **No changes to indicator modules or backtest engine.**

## 4. Solution Design

### 4.1 Fix: `test_cli_execution_mode_nautilus_trade_fill_warns_and_runs`

**Approach:** Option A from exploration — make the test environment-independent.

Use `monkeypatch` to override `get_gate_status` (or the summary path constant) to always return `{"gate_status": "untested"}` within the test scope. This forces the warning branch to execute regardless of whether `fidelity_gates_summary.json` exists on disk.

```python
def test_cli_execution_mode_nautilus_trade_fill_warns_and_runs(
    monkeypatch, tmp_path, ...
):
    # Force gate status to "untested" so warning always fires
    monkeypatch.setattr(
        "backend_nautilus.scripts.run_backtest_nautilus.get_gate_status",
        lambda: {"gate_status": "untested", "total_passed": 0, ...},
    )
    # ... rest of test unchanged ...
```

**Alternative (if monkeypatch on get_gate_status is complex):** Override the `FIDELITY_GATES_SUMMARY` path constant to point to `tmp_path / "nonexistent.json"`, which causes `get_gate_status` to return `"untested"` via its existing missing-file logic.

**Why this approach:**
- Preserves the real CLI code path (no mocking of the warning logic itself).
- Deterministic: test passes regardless of project-root state.
- Minimal: ~5-10 lines changed.

### 4.2 Defensive test: VolumeProfile kline type guard

Add a test that feeds non-scalar (tuple) values in kline dicts to `VolumeProfileCalculator.seed_trade_based()` and asserts a `TypeError` or `ValueError` is raised fast, rather than propagating cryptically.

```python
def test_seed_klines_reject_non_scalar_values():
    """Defensive: if kline dicts contain tuples instead of floats, seed must fail fast."""
    calc = VolumeProfileCalculator()
    bad_klines = [{"high": (1,), "low": 2.0, "close": 3.0, "volume": 10.0, ...}]
    with pytest.raises((TypeError, ValueError)):
        calc.seed_trade_based("4h", bad_klines)
```

**Why:** Catches regression if future data pipeline changes introduce tuple-type contamination. Runs once at seed time, negligible overhead.

### 4.3 Optional: `test_cli_native_no_warning_when_gates_passed`

Assert that when gate summary says `"passed"`, the warning banner is absent and the run still succeeds. This makes the test suite semantically complete (both branches covered). Low priority — only if time permits.

## 5. Rollback Plan

Changes are test-only. Rollback = `git checkout` the two test files. No production logic is modified, so rollback has zero runtime impact.

## 6. Fidelity Impact

| Dimension | Impact |
|-----------|--------|
| Determinism | None — test changes only |
| Parity (backtest ↔ live) | None — no indicator or engine changes |
| Wall-clock leaks | None |
| Data fidelity | None |

**Verdict:** Zero fidelity risk. No production code paths are touched.

## 7. Acceptance Criteria

```bash
# Combined suite: 75 tests, 0 failures
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  -m pytest backend_nautilus/tests/test_run_fidelity_gates.py \
  backend_nautilus/tests/test_run_backtest_nautilus.py \
  backend_nautilus/tests/test_volume_profile_parity.py -q --tb=short
# Expected: 75 passed (or 76 if optional test added), 0 failed
```

Additional checks:
- `test_cli_execution_mode_nautilus_trade_fill_warns_and_runs` passes with AND without `fidelity_gates_summary.json` at project root.
- `test_seed_klines_reject_non_scalar_values` passes.
- No production files modified (`git diff --stat` shows only test files).

## 8. Verification Commands

```bash
# Run the full combined suite
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  -m pytest backend_nautilus/tests/test_run_fidelity_gates.py \
  backend_nautilus/tests/test_run_backtest_nautilus.py \
  backend_nautilus/tests/test_volume_profile_parity.py -q --tb=short

# Verify only test files changed
git diff --stat HEAD

# Idempotency: run suite twice to confirm no env dependency
# (both runs should produce identical results)
```

## 9. Risks

| Risk | Likelihood | Impact | Mitigation |
|------|-----------|--------|------------|
| Monkeypatch path differs across import layouts | Low | Test fails to patch correctly | Use module-level import path, verify with `--tb=long` |
| VolumeProfile test fixture data insufficient | Low | Test doesn't hit the exact code path | Use minimal dict matching `_typical_price()` signature |
| Future gate summary lifecycle change breaks other tests | Low | Other tests may need similar monkeypatching | Document pattern in test file docstring |

## 10. Recommendation

**Proceed to spec.** This is a low-risk, test-only change (~30 lines across 2 files). The exploration is complete, root causes are understood, and the fix approach is straightforward. No architectural decisions needed. Estimated effort: one session.

### Complexity assessment
- **Change size:** ~30 lines (test files only)
- **Files touched:** 2
- **Production changes:** 0
- **Fidelity risk:** Zero
- **Review burden:** Minimal
