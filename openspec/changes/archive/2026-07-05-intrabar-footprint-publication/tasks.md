# Tasks: Intrabar Footprint Publication

## Review Workload Forecast

| Field | Value |
|---|---|
| Estimated changed lines | ~250 |
| 400-line budget risk | Low |
| Delivery | Single reviewable slice |

## Slice 1 — Intrabar Live Footprint Publication

- [x] 1.1 RED: create `backend_nautilus/tests/test_footprint_intrabar_publication.py` for scalar live key publication before bar close.
- [x] 1.2 RED: test sim-time throttle suppresses duplicate publishes under 1000 ms and allows publish at 1000 ms.
- [x] 1.3 RED: test closed-bar keys are not published by the intrabar tick path.
- [x] 1.4 GREEN: add `FOOTPRINT_LIVE_PUBLISH_THROTTLE_MS = 1000` and `_last_live_publish_ts_ms` to `FootprintActor`.
- [x] 1.5 GREEN: add `_publish_live_indicators(sim_ts_ms, ts_event, ts_init)` helper.
- [x] 1.6 GREEN: call helper from `on_trade_tick()` after `add_trade()`.
- [x] 1.7 TRIANGULATE: test rich live profile keys are limited to `1h`, `4h`, `1D`.
- [x] 1.8 Run targeted regression and no-wall-clock tests.
- [x] 1.9 Update apply progress and Engram.

## Verification

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_footprint_intrabar_publication.py \
  backend_nautilus/tests/test_footprint_parity.py \
  backend_nautilus/tests/test_no_wall_clock_backtest_paths.py -q
```
