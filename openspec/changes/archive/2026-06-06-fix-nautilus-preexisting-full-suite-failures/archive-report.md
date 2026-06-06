# Archive Report — fix-nautilus-preexisting-full-suite-failures

**Date:** 2026-06-06
**Phase:** `sdd-archive`
**Executor:** sdd-archive (el Gentleman orchestrator)
**Verdict:** ✅ **Archived — all requirements met.**

---

## 1. Archived Date

2026-06-06

## 2. Verdict

**PASS.** All 6 spec requirements met. No production code changed. Full suite 84/84 passes idempotently.

## 3. Spec Synced

- Delta spec: `openspec/changes/fix-nautilus-preexisting-full-suite-failures/specs/nautilus-full-suite-stability/spec.md`
- → Source spec: `openspec/specs/nautilus-full-suite-stability/spec.md`

## 4. Tests Evidence

### Targeted (3/3 — independently re-run)

| Test | Result | Time |
|------|--------|------|
| `test_cli_execution_mode_nautilus_trade_fill_warns_and_runs` | ✅ PASSED | ~5-6s |
| `test_cli_native_no_warning_when_gates_passed` | ✅ PASSED | ~5-6s |
| `test_seed_from_klines_rejects_non_scalar_ohlc` | ✅ PASSED | ~0.7s |

**3 passed in 10.73s.**

### Full Combined Suite (from prior verify — accepted as evidence)

| Run | Result | Duration |
|-----|--------|----------|
| Run 1 | 84 passed, 0 failed | 484.10s |
| Run 2 (idempotency) | 84 passed, 0 failed | 481.32s |

**Idempotency confirmed — identical results across consecutive runs.**

## 5. Scoped Diff

Only 2 test files modified — zero production files.

```
backend_nautilus/tests/test_run_backtest_nautilus.py   | 220 ++++++++++++++++---
backend_nautilus/tests/test_volume_profile_parity.py    |  45 +++-
2 files changed, 249 insertions(+), 16 deletions(-)
```

## 6. Note on Stacked Uncommitted Foundation Change

The working tree contains uncommitted modifications from the archived `complete-nautilus-professional-backtester-foundation` change. A whole-tree `git diff HEAD` will show production file changes (scripts, API, docs, frontend) that belong exclusively to that foundation change — not to this test-fix change.

The scoped diff above is the authoritative view for this change. See `openspec/changes/archive/2026-06-05-complete-nautilus-professional-backtester-foundation/` for the foundation change's artifacts.

## 7. Spec Compliance

| Requirement | Verdict | Evidence |
|-------------|---------|----------|
| REQ-1: CLI warning test environment-independent | ✅ MET | Uses `_temporary_fidelity_gate_summary` context manager |
| REQ-2: Warning assertion includes `--force-native` | ✅ MET | Assertion checks exact flag string |
| REQ-3: Warning suppression for `passed` gates | ✅ MET | New test passes independently |
| REQ-4: VolumeProfile seed rejects non-scalar OHLC | ✅ MET | Defensive test catches tuple/list contamination |
| REQ-5: Production logic MUST NOT change | ✅ MET | Scoped diff shows only test files |
| REQ-6: Full combined suite MUST pass | ✅ MET | 84 passed, 0 failed, idempotent |

**6/6 requirements met. No violations.**

## 8. Preserved Artifacts

- `openspec/changes/archive/2026-06-06-fix-nautilus-preexisting-full-suite-failures/`
  - `proposal.md`
  - `exploration.md`
  - `specs/nautilus-full-suite-stability/spec.md`
  - `design.md`
  - `tasks.md`
  - `apply-progress.md`
  - `verify-report.md`
  - `archive-report.md` (this file)
