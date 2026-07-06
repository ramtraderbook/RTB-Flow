# Tasks: Intrabar Footprint Value Area Publication

## Review Workload Forecast

| Field | Value |
|---|---|
| Estimated changed lines | ~120 |
| 400-line budget risk | Low |
| Delivery | Single reviewable slice |

## Slice 1 — Intrabar Value Area Publication

- [x] 1.1 RED: create `backend_nautilus/tests/test_footprint_intrabar_value_area.py`
      asserting live VAH/VAL/node keys publish before bar close after 5 bins.
- [x] 1.2 RED: test `<5 bins` warmup guard returns `0.0` VAH/VAL and empty node lists.
- [x] 1.3 RED: test intrabar VAH/VAL equal the close value for identical footprint state
      (fidelity: intrabar == close on same input).
- [x] 1.4 RED: test intrabar path does not publish closed value-area keys (`footprint_vah_5m`).
- [x] 1.5 RED: test sim-time throttle governs value-area publication (reuse throttle constant).
- [x] 1.6 GREEN: add `FootprintCalculator.get_current_value_area(tf)` reusing `_build_profile`
      with the same `<5 bins` guard as `get_current_vpoc()`.
- [x] 1.7 GREEN: publish value-area keys for all 5 TFs from `_publish_live_indicators()`.
- [x] 1.8 Run targeted regression, footprint parity, and no-wall-clock tests.
- [x] 1.9 Update apply progress and Engram.

## Verification

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_footprint_intrabar_value_area.py \
  backend_nautilus/tests/test_footprint_intrabar_publication.py \
  backend_nautilus/tests/test_footprint_parity.py \
  backend_nautilus/tests/test_no_wall_clock_backtest_paths.py -q
```
