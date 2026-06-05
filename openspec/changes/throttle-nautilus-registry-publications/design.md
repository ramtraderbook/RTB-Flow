# Design: Throttle Nautilus Registry Publications

## Technical Approach

Throttle only flat `RegistryAdapter` writes in canonical `backend_nautilus/`; keep `BarStatsCalculator` and `OHLCVCalculator` tick-by-tick. `YAMLSignalStrategy` evaluates only on 5m bars and refreshes context on 4h bars, so actors publish a fresh snapshot on bar events before the strategy reads.

## Architecture Decisions

| Decision | Choice | Alternatives / rationale |
|---|---|---|
| Actor flags | Add `_throttle_registry_writes: bool = True`, `_registry_seeded: bool = False`, `_last_result: dict[str, dict] | None = None` to both actors. Constructor arg `throttle_registry_writes: bool = True`. | Default throttled for production speed; tests can opt out explicitly. `_last_result` avoids recomputing and preserves calculator as source of truth. |
| Publish helper | Add `_publish_registry_values(result: dict[str, dict] | None = None, *, force: bool = False, closed_tf: str | None = None) -> None`; public `force_flush_registry()`. | One helper prevents drift between first-tick, bar-close, and final flush paths. `force` documents intentional publication even while throttled. |
| Force flushes | Publish on first tick, every actor `on_bar`, and optional replay finalization via `force_flush_registry()` before `strategy.on_stop()`. | First tick seeds startup reads; bar events guarantee evaluation freshness; final flush improves reporting/cache completeness but does not affect signal decisions. |
| `RegistryAdapter.set_multi` | Defer. Do not add now. | Profiling shows raw `set()` cost is small (~0.87s/6.4M); the main win is skipping loops/calls. A batch API adds surface area without solving the dominant cost. |

## Data Flow

```text
TradeTick ──→ actors update calculators every tick ──→ cache _last_result
   │
   └─ first tick: publish once

BoundaryTracker.feed(ts) ──→ emit_bars(closed_tfs)
   ├─ OHLCVActor.on_bar: force publish current flat keys + ohlcv_close for 5m
   ├─ BarStatsActor.on_bar: force publish cached flat keys + bar_stats_4h_history
   └─ YAMLSignalStrategy.on_bar LAST: reads fresh registry, exits, evaluates
```

Important ordering: `engine_runner` emits bars before the boundary-crossing tick is routed to `on_trade_tick`, and `actors_with_bar` lists indicators before strategy. Therefore the force publish must use the current in-memory bar state / cached last result from the just-finished segment, not wait for the crossing tick to close history.

## File Changes

| File | Action | Description |
|---|---|---|
| `backend_nautilus/indicators/general/ohlcv_actor.py` | Modify | Add throttle fields/helper; `on_trade_tick` updates `_last_result`; throttled mode skips per-tick writes except seed; `on_bar` force-publishes flat OHLCV keys and `ohlcv_close` before publishing `OHLCVSnapshot`. |
| `backend_nautilus/indicators/general/bar_stats_actor.py` | Modify | Add same throttle fields/helper; `on_bar` becomes force-flush path for cached BarStats keys and `bar_stats_4h_history`. |
| `backend_nautilus/backtest/engine_runner.py` | Modify | Keep actor instantiation default throttled; call `force_flush_registry()` on actors at finalization if present. Raw actor builder inherits same defaults. |
| `backend_nautilus/tests/test_ohlcv_parity.py` | Modify | Existing per-tick byte-exact tests instantiate with `throttle_registry_writes=False`; add throttled-vs-unthrottled boundary snapshot parity. |
| `backend_nautilus/tests/test_bar_stats_parity.py` | Modify | Same opt-out for per-tick parity; add boundary snapshot parity. |
| `backend_nautilus/tests/test_backtest_determinism.py` or new test | Modify/Create | Compare throttled/unthrottled runs for identical signals/trades/metrics on bounded replay. |

## Interfaces / Contracts

```python
def __init__(..., throttle_registry_writes: bool = True) -> None: ...
def force_flush_registry(self) -> None: ...
```

Contract: throttling MAY make registry values stale mid-bar; production consumers MUST read these actors' flat keys only after actor bar flushes. Internal indicator state MUST remain per-tick.

## Testing Strategy

| Layer | What to Test | Approach |
|---|---|---|
| Unit | Existing per-tick calculator parity | Pass `throttle_registry_writes=False`. |
| Fidelity | Boundary snapshots | Feed identical ticks to throttled/unthrottled actors; at 5m/4h boundaries compare all consumed keys. |
| Integration | Strategy outputs | Run same bounded backtest with throttle on/off; assert identical `signals`, `trade_history`, deterministic metrics. |
| Performance | Replay speed and set volume | Re-run 50k profiling; expect large drop in registry writes and no metric drift. |

## Migration / Rollout

No data migration. Rollback is one-line: set constructor default to `False` or pass `throttle_registry_writes=False` in `engine_runner`. Measure before/after with the existing 50k Nautilus profiling command and keep rollback if savings are negligible or parity fails.

## Open Questions

- [ ] None blocking.
