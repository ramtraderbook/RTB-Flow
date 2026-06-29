# Apply Progress: repair-nautilus-paper-unattended-findings — PR slices 1–2 + JD remediations + Non-Finite JSON Fix

## Status
complete — All phases (1–6) implemented. Judgment Day APPROVED ✅ (Judge A + Judge B, 2026-06-25). Latest targeted suite: 162 passed, 1 skipped. Ready for commit/PR boundary — no commits yet.

> **OpenSpec mirror**: Created 2026-06-25 from Engram observations #1850–#1857. This file is the authoritative apply-progress artifact for the hybrid store. Phase 6 sanitization (tasks 6.1–6.3, 6.5–6.9) complete. Task 6.4 (yaml_signal_strategy.py / live recorder) deferred per orchestrator scope.

## Latest Completed — Phase 6 Non-Finite JSON Sanitization (2026-06-25)
- [x] 6.1 Implemented `_sanitize_finite()` recursive sanitizer in `scripts/run_live_nautilus.py`. Replaces NaN/Infinity/-Infinity with `None` in dicts, lists, and scalar floats. Logs WARNING with key path for each sanitized value.
- [x] 6.2 Applied sanitizer to `_build_snapshot()` — all snapshot fields (capital, pnl_total, pnl_pct, equity_history, trade_history, signal_log, ohlc_5m, indicators, rolling_metrics, position) are sanitized before the atomic write.
- [x] 6.3 Applied sanitizer to `_save_state()` — capital and position fields sanitized before atomic write.
- [x] 6.5 Equity history sanitized via `_build_snapshot()` sanitization.
- [x] 6.6 Persisted capital sanitized via `_finite_float_or_default` in `_load_state()` and `_read_crash_recovery_state()`.
- [x] 6.7 Added 21 focused tests in `test_paper_per_session_files.py` (classes `TestSanitizeFiniteUnit` + `TestSanitizeFiniteIntegration`): NaN/Infinity/-Infinity in top-level dict, nested dict, lists, nested lists-of-dicts; primitives pass through; all-finite no-op; round-trip serialization; snapshot payload, trade record, indicators, equity history, OHLC buffer, rolling metrics, persisted capital, save_state capital.
- [x] 6.8 Re-ran targeted test suite: 146 passed, 1 skipped (same skip as before — pre-existing).

### Deferred
- [ ] 6.4: `yaml_signal_strategy.py` / live recorder sanitization — out of scope for this exact fix per orchestrator.

### Judgment Day Approval (2026-06-25)
- [x] 6.9: Fresh Judgment Day — **APPROVED ✅** by both judges.
  - **Judge A**: APPROVED ✅ — No CRITICAL, no WARNING. INFO: tests acceptable with synthetic payload fragments.
  - **Judge B**: APPROVED ✅ — No CRITICAL, no WARNING. INFO/SUGGESTION: `_native_trade_to_snapshot()` can pass NaN locally but full snapshot sanitizer catches it; optional explicit test suggestion.
  - Gate reviewer confirmed: `test_paper_per_session_files.py` 48 passed; targeted suite 162 passed, 1 skipped.

## Test Summary
- Latest targeted command: `.venv-nautilus\Scripts\python.exe -m pytest backend_nautilus/tests/test_paper_per_session_files.py backend_nautilus/tests/test_trading_supervisor.py backend_nautilus/tests/test_api_live_sessions.py backend_nautilus/tests/test_native_exit_rejection.py -q` → **162 passed, 1 skipped**.
- `test_paper_unattended_ac.py`: **16 passed**.
- New tests for `_sanitize_finite`: **21 passed** (added to `test_paper_per_session_files.py`, total now 48 tests).

### TDD Cycle Evidence
| Task | Test File | Layer | Safety Net | RED | GREEN | TRIANGULATE | REFACTOR |
|------|-----------|-------|------------|-----|-------|-------------|----------|
| 6.1 `_sanitize_finite()` | `test_paper_per_session_files.py` | Unit | ✅ 27/27 | ✅ Written (18 failures) | ✅ 48/48 passed | ✅ 21 cases (NaN/Inf/-Inf, nested, lists, primitives, no-op, serialization round-trip) | ➖ None needed |
| 6.2 Snapshot sanitization | `test_paper_per_session_files.py` | Integration | ✅ 27/27 | ✅ (snapshot capital NaN test) | ✅ Passed | ✅ 3 cases (snapshot, OHLC, rolling_metrics) | ➖ None needed |
| 6.3 Save state sanitization | `test_paper_per_session_files.py` | Integration | ✅ 27/27 | ✅ (save_state NaN test) | ✅ Passed | ➖ Single | ➖ None needed |
| 6.6 Capital fallback | `test_paper_per_session_files.py` | Unit | ✅ 27/27 | ✅ (persisted NaN/Inf) | ✅ Passed | ✅ 3 cases (NaN, Inf, valid) | ➖ None needed |

### Test Summary
- **Total tests written**: 21
- **Total tests passing**: 48 (27 existing + 21 new)
- **Layers used**: Unit (11), Integration (10)
- **Approval tests** (refactoring): None — no refactoring tasks
- **Pure functions created**: 1 (`_sanitize_finite`)

## Files Changed
| File | Action | What Was Done |
|------|--------|---------------|
| `scripts/run_live_nautilus.py` | Modified | Added `_sanitize_finite()` recursive sanitizer; wired into `_build_snapshot()`, `_save_state()`, `_load_state()`, `_read_crash_recovery_state()`. |
| `backend_nautilus/tests/test_paper_per_session_files.py` | Modified | Added `TestSanitizeFiniteUnit` (11 tests) and `TestSanitizeFiniteIntegration` (10 tests) for non-finite JSON sanitization. |
| `backend_nautilus/signals/yaml_signal_strategy.py` | (unchanged) | Deferred — out of scope. |
| `backend_nautilus/api/live_routes.py` | (unchanged) | Deferred — out of scope. |
| `scripts/trading_supervisor.py` | (unchanged) | Deferred — out of scope. |

## Remaining Tasks
- [ ] 6.4: `yaml_signal_strategy.py` / live recorder sanitization (deferred — out of scope).
- [ ] Prepare commit/PR boundary (no commits yet).

## Workload / PR Boundary
- Mode: stacked PR slice.
- Boundary: no commits yet; cache untouched; 2 files changed (~120 lines added).
- Estimated review budget: ~120 changed lines (well under 400-line budget).
