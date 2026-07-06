# Apply Progress: Intrabar Footprint Publication

## Slice 1 — Intrabar Live Footprint Publication

Status: complete.

### Files changed

- `backend_nautilus/indicators/orderflow/footprint_actor.py`
- `backend_nautilus/tests/test_footprint_intrabar_publication.py`
- `openspec/changes/intrabar-footprint-publication/`

### TDD evidence

RED:

```text
pytest backend_nautilus/tests/test_footprint_intrabar_publication.py -q
ImportError: cannot import name 'FOOTPRINT_LIVE_PUBLISH_THROTTLE_MS'
```

GREEN:

```text
pytest backend_nautilus/tests/test_footprint_intrabar_publication.py -q
4 passed in 1.10s
```

Regression/fidelity:

```text
pytest backend_nautilus/tests/test_footprint_intrabar_publication.py \
  backend_nautilus/tests/test_footprint_parity.py \
  backend_nautilus/tests/test_no_wall_clock_backtest_paths.py -q
15 passed in 17.39s
```

### Implemented contracts

- `FOOTPRINT_LIVE_PUBLISH_THROTTLE_MS = 1000`.
- `FootprintActor.on_trade_tick()` publishes live scalar VPOC/Poc-delta keys for all TFs via sim-time throttle.
- Rich `footprint_live_*` profile keys publish intrabar only for `1h`, `4h`, `1D`.
- Closed-bar keys remain bar-close-only.
