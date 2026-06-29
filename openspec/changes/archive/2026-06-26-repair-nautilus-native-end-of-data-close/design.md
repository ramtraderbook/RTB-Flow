# Design: Repair Nautilus Native END_OF_DATA Close

## Technical Approach

Implement a native-only, backtest-only reconciliation inside `YAMLSignalStrategy.on_stop()`. The compat lane keeps using `TradeSimulator.force_close_all()` unchanged. The native lane still attempts `close_all_positions()` for normal Nautilus event flow, then immediately closes the in-memory native ledger row when replay has ended and Nautilus cannot dispatch a later `PositionClosed` event. This satisfies NED-1..NED-6 without touching caches, data, fixtures, YAMLs, or live/paper/testnet runtime semantics.

## Architecture Decisions

| Option | Tradeoff | Decision |
|---|---|---|
| Reconcile in `on_stop()` | Single lifecycle site; must hard-gate live mode | Chosen: localizes END_OF_DATA behavior near existing compat force-close and native stop handling. |
| Reconcile in `engine_runner` after `engine.run()` | Safer live separation; duplicates strategy ledger knowledge outside strategy | Rejected: would split native ledger ownership and miss direct unit-testability. |
| Append a new synthetic trade | Easy to see synthetic close; duplicates already-recorded OPEN row | Rejected: native ledger records one dict per trade; mutate the existing OPEN row to CLOSED. |
| Mutate only when `not live_mode` | Depends on config correctness | Chosen with full gate: `_sim is None`, `execution_mode == "nautilus_trade_fill"`, `not live_mode`, open native row. |

## Data Flow

```text
Replay bars/ticks -> YAMLSignalStrategy
  5m on_bar: store last bar close price + sim timestamp
  on_stop:
    compat lane -> TradeSimulator.force_close_all(...)
    native backtest lane -> close_all_positions(...) -> synthetic ledger close
  native_trade_history -> native_trades_for_metrics() -> parity test
```

## File Changes

| File | Action | Description |
|------|--------|-------------|
| `backend_nautilus/signals/yaml_signal_strategy.py` | Modify | Add deterministic last-bar close tracking and `_force_close_native_end_of_data_if_backtest()` helper; call it from native `on_stop()` only. |
| `backend_nautilus/tests/test_paper_parity.py` | Modify | Remove `@pytest.mark.xfail` from `test_native_compat_structural_parity`; keep count/direction/reason/bar-window assertions. |
| `backend_nautilus/tests/test_run_backtest_nautilus.py` or `test_paper_parity.py` | Modify | Add focused live-mode guard test proving no synthetic `END_OF_DATA` ledger close when `live_mode=True`. |

## Interfaces / Contracts

New private fields/helper in `YAMLSignalStrategy`:

```python
self._last_bar_close_price: Optional[float] = None
self._last_bar_close_ms: float = 0.0

def _force_close_native_end_of_data_if_backtest(self) -> bool: ...
```

Exact synthetic-close gate:

```python
if not (
    self._sim is None
    and self._config.execution_mode == "nautilus_trade_fill"
    and not self._config.live_mode
    and self._native_open_trade is not None
    and self._native_open_trade.get("status") == "OPEN"
):
    return False
```

Price/time contract: update `_last_bar_close_price=float(bar.close)` and `_last_bar_close_ms=bar.ts_event // 1_000_000` for 5m bars. Close at `_last_bar_close_price` / `_last_bar_close_ms`; fallback only to `_get_current_price()` and `_last_eval_ms`, both sim-derived. Never call `time.*` or `datetime.*`.

Ledger contract: mutate the existing `_native_open_trade` dict already present in `native_trade_history` with `exit_time`, `exit_price`, `exit_reason="END_OF_DATA"`, `status="CLOSED"`, `exit_source="native_end_of_data_synthetic"`, then set `_native_open_trade=None`, `_current_position=None`, `_pending_native_exit=None`, `_pending_native_exit_reason=None`. Do not append a second trade and do not record equity/PnL without a Nautilus `PositionClosed` realized PnL event. If Nautilus later emits `on_position_closed`, `_native_open_trade is None`, so no duplicate close is recorded.

## Testing Strategy

| Layer | What to Test | Approach |
|-------|-------------|----------|
| Unit | Gate excludes live/paper/testnet | Instantiate native strategy with `live_mode=True`, OPEN native row, call helper/on_stop, assert no `END_OF_DATA` and row remains OPEN. |
| Unit | Native backtest synthetic close | `live_mode=False`, `execution_mode="nautilus_trade_fill"`, OPEN row, last bar close set; assert existing row mutates to CLOSED once. |
| Regression | Compat bit-exact | Run existing compat parity tests; no compat files/functions changed. |
| Integration | Structural parity | Promote `test_native_compat_structural_parity` by removing xfail; expected compat/native counts become 3/3 with final `END_OF_DATA`. |

## Migration / Rollout

No migration required. No cache rebuild, fixture regeneration, parquet/SQLite mutation, or application data change. Rollback: revert `yaml_signal_strategy.py` helper/fields/call site and restore the xfail decorator in `test_paper_parity.py`.

## Open Questions

None.
