# Apply Progress: Intrabar Footprint Value Area Publication

## Slice 1 — Intrabar Value Area Publication

Status: complete.

### Files changed

- `backend_nautilus/indicators/orderflow/footprint.py` (added `get_current_value_area`)
- `backend_nautilus/indicators/orderflow/footprint_actor.py` (publish value-area keys)
- `backend_nautilus/tests/test_footprint_intrabar_value_area.py` (new)
- `openspec/changes/intrabar-footprint-value-area/`

### TDD evidence

RED:

```text
pytest backend_nautilus/tests/test_footprint_intrabar_value_area.py -q
5 failed  (missing get_current_value_area / live value-area keys)
```

GREEN + regression/fidelity:

```text
pytest test_footprint_intrabar_value_area.py test_footprint_intrabar_publication.py \
       test_footprint_parity.py test_no_wall_clock_backtest_paths.py -q
19 passed, 2 skipped
```

### Implemented contracts

- `FootprintCalculator.get_current_value_area(tf)` reuses `_build_profile` — the
  same computation as `close_period`, so intrabar VAH/VAL are byte-identical to
  the close value for identical footprint state (proven by
  `test_intrabar_value_area_equals_close_value`).
- `FootprintActor._publish_live_indicators()` publishes
  `footprint_{vah,val}_live_{tf}` and `footprint_{single_prints,high_vol_nodes,
  low_vol_nodes}_live_{tf}` for all 5 TFs via the existing sim-time throttle.
- `<5 bins` warmup guard returns `0.0` VAH/VAL and empty node lists (matches
  `get_current_vpoc()` contract).
- Closed-bar keys remain bar-close-only; no wall-clock introduced.

### Notes

- `test_*_parity.py` files (sweep/funding/liquidation/aggressive/net_positions)
  fail at collection in the worktree due to missing `.env` (pydantic `Settings`
  validation). Environmental and pre-existing — unrelated to this change.
