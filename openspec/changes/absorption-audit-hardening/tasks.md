# Tasks: Absorption Forensic Audit + Hardening

## Slice 1 — Hardening fixes

- [x] 1.1 Audit: map Absorption in both engines (aggressive + passive) + OSS checklist.
- [x] 1.2 #3 — publish `absorption_*_live_{tf}` intrabar from `AbsorptionActor` (sim-time throttle).
- [x] 1.3 #5 — clarify `ABSORPTION_LOOKBACK` comment (percentile window is a fixed 20).
- [x] 1.4 #6 — cluster strength filter `is not None` (both engines, parity-preserved).
- [x] 1.5 #1 — regression test locking `find_unsupported_nautilus_indicators` flags `absorption_fade`.
- [x] 1.6 Tests: intrabar publish (absent-before / buy-live / throttle) + cluster P0 + gate.
- [x] 1.7 Regression: absorption parity, symmetric band, no-wall-clock.

## Verification

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_absorption_audit_hardening.py \
  backend_nautilus/tests/test_absorption_parity.py \
  backend_nautilus/tests/test_absorption_symmetric_band.py \
  backend_nautilus/tests/test_no_wall_clock_backtest_paths.py -q
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest \
  tests/test_absorption_fade_gated_in_nautilus.py -q
```
