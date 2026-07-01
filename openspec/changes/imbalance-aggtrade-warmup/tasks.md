# Tasks: Imbalance AggTrade Warmup

## Review Workload Forecast

| Field | Value |
|---|---|
| Estimated changed lines | 500-900 if fully wired |
| 400-line budget risk | Medium/High |
| Delivery | Split into helper slice, then runtime wiring slice |

## Slice 1 — Pure Warmup Helper

- [x] 1.1 RED: create `backend_nautilus/tests/test_imbalance_warmup.py` with synthetic pre-start trades and canonical boundaries.
- [x] 1.2 RED: test boundary exclusion: `timestamp >= replay_start_ms` is not processed during warmup.
- [x] 1.3 RED: test deterministic history equality across two warmup runs.
- [x] 1.4 GREEN: create `backend_nautilus/indicators/orderflow/imbalance_warmup.py` with helper using `ImbalanceCalculator.add_trade()` and `close_period()`.
- [x] 1.5 GREEN: expose a small API returning warmed calculator or warmed history without touching runtime actor wiring.
- [x] 1.6 TRIANGULATE: test no warmup trades -> cold state + explicit status.

## Slice 2 — Actor / Engine Wiring

- [ ] 2.1 Add optional warmup seam to `ImbalanceActor` or `engine_runner`.
- [ ] 2.2 Ensure warmup config is bounded and can be disabled.
- [ ] 2.3 Ensure no future data leak from parquet loader filters.
- [ ] 2.4 Add integration tests for warmed first published imbalance values.
- [ ] 2.5 Include warmup settings in cache identity or block cache build until supported.

## Slice 3 — Docs / Verification

- [ ] 3.1 Update `manual/INDICATOR_MODULES_3X.md` to say klines are still forbidden, aggTrades warmup is supported if implemented.
- [ ] 3.2 Run targeted regression.
- [ ] 3.3 Save apply progress to Engram.

## Verification

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_imbalance_warmup.py \
  backend_nautilus/tests/test_imbalance_parity.py \
  backend_nautilus/tests/test_warmup_boundary_fidelity.py \
  backend_nautilus/tests/test_no_wall_clock_backtest_paths.py -q
```
