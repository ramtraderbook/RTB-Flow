# Tasks: Imbalance/Footprint Forensic Audit

## Slice 1 — Cross-engine invariant lock

- [x] 1.1 Audit: map Imbalance + Footprint in both engines + OSS checklist.
- [x] 1.2 Add cross-engine footprint parity test (byte-identity for non-boundary trades).
- [x] 1.3 Lock the intentional `period_end_ms` boundary divergence in the same test.
- [x] 1.4 Regression: imbalance parity/diagonal/warmup + footprint parity/intrabar.
- [x] 1.5 Persist findings #2–#5 as backlog (Engram).

## Verification

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_footprint_cross_engine_parity.py \
  backend_nautilus/tests/test_footprint_parity.py \
  backend_nautilus/tests/test_imbalance_parity.py \
  backend_nautilus/tests/test_imbalance_diagonal_fix.py \
  backend_nautilus/tests/test_imbalance_warmup.py \
  backend_nautilus/tests/test_no_wall_clock_backtest_paths.py -q
```
