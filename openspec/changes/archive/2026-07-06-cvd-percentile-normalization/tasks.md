# Tasks: CVD Percentile Normalization

## Slice 1 — cvd_percentile_{tf}

- [x] 1.1 Add `_percentile_rank` + `get_cvd_percentile` + `cvd_percentile_{tf}` key
      to `cvd.py` (both engines, byte-identical).
- [x] 1.2 Publish from canonical Nautilus: `CVDSnapshot` field + `set_snapshot` flat key.
- [x] 1.3 Extend the CVD parity test to cover `cvd_percentile_{tf}` (None-safe equality).
- [x] 1.4 Dedicated tests: rank, ties (strict <), `<5 prior` → None, no-look-ahead
      (current excluded), Legacy↔Nautilus byte-identity.
- [x] 1.5 Semantic-catalog entries for the 5 TFs.
- [x] 1.6 Regression: CVD parity, Delta parity, no-wall-clock, catalog consistency.

## Verification

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_cvd_percentile.py \
  backend_nautilus/tests/test_cvd_parity.py \
  backend_nautilus/tests/test_delta_parity.py \
  backend_nautilus/tests/test_no_wall_clock_backtest_paths.py -q
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest \
  tests/test_catalog_serialize.py tests/test_role_hint_audit.py -q
```
