# Apply Progress: Intrabar Footprint Value Area Publication

## Slice 1 — Intrabar Value Area Publication

Status: complete.

### Files changed

- `backend_nautilus/indicators/orderflow/footprint.py` (added `get_live_scalars`, removed superseded `get_current_vpoc`)
- `backend_nautilus/indicators/orderflow/footprint_actor.py` (publish live scalar keys)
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

### Implemented contracts (final state after JD)

- `FootprintCalculator.get_live_scalars(tf)` derives ALL live scalars — VPOC,
  POC-delta, VAH/VAL, single_prints, high/low volume nodes — from a single
  `_build_profile` call, the same computation as `close_period`. Intrabar values
  are byte-identical to the close value for identical footprint state (proven by
  `test_intrabar_scalars_equal_close_value`) and the invariant `val <= vpoc <= vah`
  holds on the published keys (proven by `test_live_vpoc_within_value_area_on_volume_tie`).
- `FootprintActor._publish_live_indicators()` publishes the `get_live_scalars`
  keys for all 5 TFs via the existing sim-time throttle.
- `<5 bins` young-bar guard returns `0.0` for VPOC/VAH/VAL and empty node lists.
- Closed-bar keys remain bar-close-only; no wall-clock introduced.
- `get_current_vpoc` was removed (dead code after the unification); nothing in
  `backend_nautilus` called it once the live path moved to `get_live_scalars`.

## Judgment Day round 1 — findings addressed

Six-reviewer pass (2 blind judges Fable/Sonnet + 4R lenses). Outcome:

- **MAJOR (Sonnet)** — `footprint_vpoc_live_{tf}` (computed via insertion-order
  `max` in `get_current_vpoc`) could diverge from the VAH/VAL band (computed via
  price-sorted `max` in `_build_profile`) on a volume tie, letting a consumer see
  VPOC outside `[val, vah]` intrabar. **Fixed**: collapsed the live scalars into a
  single `FootprintCalculator.get_live_scalars(tf)` that derives VPOC, POC-delta,
  VAH/VAL and nodes from one `_build_profile` call. Invariant `val <= vpoc <= vah`
  now holds and `footprint_vpoc_live` is byte-identical to closed `footprint_vpoc`.
  This also corrected a latent gap in the merged intrabar-footprint slice where
  `vpoc_live` used a different tie-break than the closed VPOC.
- **MINOR (Fable)** — weak `>=` throttle-boundary assertion. **Fixed**: strict
  `== 84_500.0` on both VAH and VPOC after the boundary publish.
- **MINOR (Fable)** — vacuous single_prints/high_vol_nodes parity (trades one tick
  apart, no dominant level). **Fixed**: fidelity fixture now has a price gap and a
  dominant-volume level; the test asserts all three node families are non-empty
  before comparing.
- **Reliability suggestions** — added 4-bin boundary guard test and a volume-tie
  invariant test.
- **Resilience WARNING (no `try/except` around the per-tick publish loop)** —
  **rejected by design.** Wrapping the publish path to swallow exceptions would
  hide a fidelity divergence silently (and could differ between backtest and live),
  violating the project's determinism/fidelity rule. Fail-loud is the deliberate,
  pre-existing pattern; the correct guard is test coverage, not exception masking.

### Post-fix test evidence

```text
pytest test_footprint_intrabar_value_area.py test_footprint_intrabar_publication.py \
       test_footprint_parity.py test_no_wall_clock_backtest_paths.py \
       test_aggtrade_extras_footprint.py -q
29 passed, 2 skipped
```

### Notes

- The live path uses only `get_live_scalars`. The superseded `get_current_vpoc`
  was removed (dead code in `backend_nautilus`); the legacy engine keeps its own
  separate copy in `backend/indicators/orderflow/footprint.py`, untouched.
- Remaining known-minor (all reviewers, non-blocking, throttled 1s): for
  `1h/4h/1D`, `_build_profile` runs once in `get_live_scalars` and once in
  `get_live_indicators`. Not shared to avoid churning the merged `get_live_indicators`
  contract; bounded by the sim-time throttle.
- `test_*_parity.py` files (sweep/funding/liquidation/aggressive/net_positions)
  fail at collection in the worktree due to missing `.env` (pydantic `Settings`
  validation). Environmental and pre-existing — unrelated to this change.
