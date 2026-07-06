# Design: Intrabar Footprint Publication

## Technical Approach

Use the already-existing live state in `FootprintCalculator`. Add a lightweight publication path in `FootprintActor.on_trade_tick()` that publishes live keys into `RegistryAdapter` without changing `FootprintCalculator` formulas or closed-bar lifecycle.

## Architecture Decisions

| Decision | Choice | Rationale |
|---|---|---|
| Publication location | `FootprintActor.on_trade_tick()` | Actor owns registry publication; calculator remains source-agnostic. |
| Timing source | `tick.ts_event // 1_000_000` | Preserves sim-time fidelity. |
| Throttle | `FOOTPRINT_LIVE_PUBLISH_THROTTLE_MS = 1000` | Avoids copying live profile every tick. |
| All-TF scalar keys | Publish `get_current_vpoc(tf)` for all TFs | Cheap and useful for scalping. |
| Rich profile keys | Publish `get_live_indicators(tf)` only for `1h`, `4h`, `1D` | Matches existing manual/UI convention and avoids noisy fast-TF payloads. |
| Closed bar behavior | Unchanged | Prevents parity regression. |

## Data Flow

```text
TradeTick(ts_event, price, qty, side)
    │
    ▼
FootprintActor.on_trade_tick
    │
    ├── FootprintCalculator.add_trade(trade_dict)
    │
    └── if sim_ts_ms - last_live_publish_ms >= 1000:
            ├── for all TFs: publish get_current_vpoc(tf)
            └── for 1h/4h/1D: publish get_live_indicators(tf)
```

`on_bar()` remains the only path for closed footprint keys.

## File Changes

| File | Action |
|---|---|
| `backend_nautilus/indicators/orderflow/footprint_actor.py` | Add throttle constant/state + intrabar publish helper. |
| `backend_nautilus/tests/test_footprint_intrabar_publication.py` | Add RED/GREEN tests for live key publication and throttle. |
| `docs/ORDERFLOW_COVERAGE_MATRIX.md` | Document intrabar live keys if needed. |
| `manual/INDICATOR_MODULES_3X.md` | Clarify Nautilus live publication cadence if needed. |

## Interfaces

New/confirmed constant:

```python
FOOTPRINT_LIVE_PUBLISH_THROTTLE_MS = 1000
```

No new public key names are introduced; existing live names are used:

- `footprint_vpoc_live_{tf}`
- `footprint_poc_delta_live_{tf}`
- `footprint_live_*_{tf}` for `1h`, `4h`, `1D`

## Testing Strategy

RED first:

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_footprint_intrabar_publication.py -q
```

Regression/fidelity:

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_footprint_intrabar_publication.py \
  backend_nautilus/tests/test_footprint_parity.py \
  backend_nautilus/tests/test_no_wall_clock_backtest_paths.py -q
```

## Rollback

Revert the actor/test/docs commit. Closed-bar behavior and calculator state are untouched, so rollback does not affect existing footprint parity.

## Risks

- Heavy rich profile publication can hurt replay speed; mitigated by throttle and high-TF-only rich profile.
- Existing `get_current_vpoc()` returns `0.0` for young bars with fewer than 5 bins; this is current contract, not changed here.
