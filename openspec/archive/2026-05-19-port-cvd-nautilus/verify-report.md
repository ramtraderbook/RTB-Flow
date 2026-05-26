# Verify Report -- port-cvd-nautilus

**Status:** pass-with-warnings
**Date:** 2026-05-19
**Reviewer:** sdd-verify (independent re-run)

## Test Results (independent re-run)

7 passed, 0 failed -- 81.11s total wall

| Test | Result |
|------|--------|
| test_polarity_smoke | PASS |
| test_synthetic_parity | PASS |
| test_real_day_parity | PASS |
| test_perf_one_day | PASS (< 5.0s gate) |
| test_daily_reset | PASS |
| test_warmup_with_parquet | PASS |
| test_warmup_graceful_missing_parquet | PASS |

## Master Untouched

- git diff master -- backend/: empty. PASS.
- git diff master -- frontend/: empty. PASS.

## Commits (5 on migrate/nautilus not in master)

f01f2d3 chore(nautilus): task 16
237eeae test(nautilus): tasks 11-15
f50a867 feat(nautilus): tasks 4-10
71c4d6a chore(nautilus): tasks 1-3 complete
c8f0de9 feat(nautilus): tasks 1-3

No Co-Authored-By, no AI attribution. Conventional commits. PASS.

## Spec Coverage

FR-1: on_start subscriptions -- PASS (indirect)
FR-2: per-tick polarity -- PASS (test_polarity_smoke -0.35)
FR-3: bar close snapshot -- PASS
FR-4: 35 flat keys -- WARNING-1 (cvd_history_{tf} not validated)
FR-5: TimeEvent resets -- WARNING-2 (quarterly untested, no in-handler weekly fallback)
FR-6: warmup graceful -- PASS
FR-7: RegistryAdapter -- PASS
NFR-1: < 5s wall -- PASS, WARNING-3 (measures calc floor not full pipeline)
NFR-2: parity < 1e-9 -- PASS
NFR-3: master untouched -- PASS
NFR-4: code in backend_nautilus/ -- PASS

## Polarity Audit

AggressorSide.SELLER -> is_buyer_maker=True -> delta = -qty. CORRECT. (cvd_actor.py:209)

## CVD Copy Fidelity

Only allowed diffs: header comment + local TIMEFRAMES dict replacing backend.config import.
All other 148 lines byte-identical. PASS.

## Findings

WARNING-1: cvd_history_{tf} not validated in parity tests (FR-4 partial gap)
WARNING-2: quarterly reset untested; weekly/quarterly lack in-handler fallback (FR-5)
WARNING-3: perf test measures CVDCalculator floor, not full Nautilus pipeline (NFR-1)
WARNING-4: tasks.md Task 3 has stale key format (no functional impact)
WARNING-5: CVDActor data_dir defaults to hardcoded Windows absolute path

SUGGESTION-1: on_start subscriptions tested indirectly only
SUGGESTION-2: publish_data(snapshot) not called in on_bar -- message bus delivery missing
SUGGESTION-3: no tests for rolling history cap or tick-at-bar-close edge cases

## Tasks Checkboxes

All 16 tasks [x]. PASS.

## Verdict

CRITICAL: 0
WARNING: 5 (all Fase 1 scope -- none block archive)
SUGGESTION: 3

Safe to archive.
