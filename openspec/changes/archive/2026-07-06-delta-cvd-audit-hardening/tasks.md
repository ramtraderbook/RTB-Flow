# Tasks: Delta/CVD Forensic Audit + Hardening

## Review Workload Forecast

| Field | Value |
|---|---|
| Estimated changed lines | ~180 (mostly tests) |
| 400-line budget risk | Low |
| Delivery | Single reviewable slice |

## Slice 1 — Hardening fixes

- [x] 1.1 Audit: map Delta/CVD in both engines + OSS checklist cross-reference.
- [x] 1.2 #1 — remove `delta_cumulative_session` from `semantic_catalog.yaml` (+ breadcrumb to `cvd_5m`).
- [x] 1.3 #2 — bound `DeltaActor._seed_all` by `clock.timestamp_ms()` when `replay_start_ms is None` (mirror CVD).
- [x] 1.4 #4 — make `CVDActor._on_daily_reset_timer` idempotent vs the day-crossing fallback.
- [x] 1.5 Tests: Delta seed future-exclusion (live + backtest bound).
- [x] 1.6 Tests: CVD daily timer idempotent-after-fallback + resets-normally-when-first.
- [x] 1.7 Tests: `delta_cumulative_session` absent from catalog, `cvd_5m` present.
- [x] 1.8 Regression: Delta/CVD parity, no-wall-clock gate, catalog-consuming tests.

## Verification

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_delta_cvd_audit_hardening.py \
  backend_nautilus/tests/test_delta_parity.py \
  backend_nautilus/tests/test_cvd_parity.py \
  backend_nautilus/tests/test_no_wall_clock_backtest_paths.py -q
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest \
  tests/test_delta_cumulative_session_removed.py \
  tests/test_catalog_serialize.py tests/test_role_hint_audit.py tests/test_vpin_llm_bridge.py -q
```
