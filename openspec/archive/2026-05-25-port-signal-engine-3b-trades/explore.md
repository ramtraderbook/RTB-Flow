# Exploration: Fase 3b — Position Gate + ExitManager + Slim Simulator in YAMLSignalStrategy

> Backfilled from Engram observation #1089 (`sdd/port-signal-engine-3b-trades/explore`).

## Current State (old system — master READ-ONLY)

**Position gate** (engine.py:421-426):
```python
for name, strategy in self.strategies.items():
    if self._current_position is not None:
        break  # una posición a la vez
```
After a signal is emitted, `self._current_position` is set immediately (engine.py:459) via
`OpenPosition.from_signal(signal, exit_config)`. This is the gate that will eliminate the 2
extra signals/day from 3a. There is ALSO a top-level early return at engine.py:412 — `if
self._current_position is not None: return` — before CAPA 2 even starts.

**Exit check cadence** (precise/full mode, replay.py `_replay_precise` ~681-969):
- Replay iterates 5-min segments (`BASE_MS = 300_000`). Segmentation: `seg_ids = (ts_arr //
  BASE_MS) * BASE_MS`, contiguous runs via `np.diff`.
- For each segment with an open position, checks 3 prices IN ORDER:
  `(seg_low, ts_first), (seg_high, ts_last), (seg_close, ts_last)`.
- `seg_high = price_arr[s:e].max()`, `seg_low = price_arr[s:e].min()`, `seg_close =
  price_arr[s:e][-1]` — numpy min/max over the raw aggTrade ticks in the segment.
- Per price: `sim.on_price_update(check_price, check_ts)` then `_check_exit_at_price(...)`,
  breaking the price loop on full close.
- `signal_engine.evaluate()` runs every `indicator_update_interval` (5s precise) — SEPARATE
  from the exit check. Exits are checked on EVERY 5-min segment with an open position, from
  the replay loop, NOT from evaluate().
- Fast mode (replay.py:587-599): same order using kline `(price_low, price_high,
  price_close)`.

**Exit flow exact order** (`_check_exit_at_price`, replay.py:349-391):
1. `pos.update_extremes(price)` — update high/low watermarks.
2. `exit_sig = signal_engine.exit_manager.check_exit(position=pos, current_price=price,
   context=signal_engine._context, now_ms=float(ts))` → ExitSignal | None.
3. If ExitSignal: `self._exit_guard = True` → `sim.on_exit_signal(exit_sig, price, ts)` →
   `await engine._process_exit(exit_sig, price, ts)` → `self._exit_guard = False`.
4. Returns `exit_sig.close_pct >= 100.0` (full close → stop checking more prices this seg).

**_process_exit** (engine.py:700-766):
- Builds CLOSE_LONG/CLOSE_SHORT Signal, appends to signals.
- Full close: `await self._clear_persisted_position(); self._current_position = None`.
- Partial (TP1): `position.remaining_pct -= close_pct`, `position.tp1_hit = True`, persist.
- Logs + fires signal callbacks.

**ExitManager** (exit_manager.py, 740L):
- Stateless: all mutable state lives in OpenPosition.
- No async, no registry subscriptions. Reads registry values for trailing/exhaustion via
  `self.registry.get(module, key)` (two-arg form).
- Priority order: (1) SL fijo, (2) TP1, (3) TP2, (4) trailing, (5) context_invalidation,
  (6) max_hold_time, (7) tape_exhaustion.
- FreshnessTracker always None in backtest → all freshness checks pass.
- `_backtest_mode` flag only affects logging level. NO wall-clock anywhere.

**TradeSimulator** (simulator.py, 620L):
- Pure sync. Slippage: fixed `slippage_pct` from BacktestConfig. LONG entry `price*(1+slip)`,
  SHORT `price*(1-slip)`; exit reverses.
- Sizing: `fixed_usd` or `convergence` (from `Signal.position_size_pct`).
- Fees: `taker_fee`/`maker_fee` on notional, both entry and exit.
- Partial close (TP1): reduces `_remaining_notional`/`_remaining_entry_fee`, generates a
  separate `SimulatedTrade(is_partial=True)`. Full close after partial → another separate
  SimulatedTrade for the remainder.
- MAE/MFE updated in `on_price_update()`. No registry, no async, no wall-clock.
- API: `on_signal(...)`, `on_price_update(price, ts)`, `on_exit_signal(exit_sig, price, ts)`,
  `trade_history: List[SimulatedTrade]`, `position_open: bool`.

**Wall-clock leaks found**: NONE in ExitManager or TradeSimulator. Both pure sim-time.

## Worktree 3a State (nautilus)

`YAMLSignalStrategy` (yaml_signal_strategy.py):
- Produces only `self.signals[]` — no position gate, no positions, no exits.
- Evaluates on `on_bar(5min)` (correct cadence); refreshes context on `on_bar(4H)`.
- 5m bar via `BarSpecification(_5M_STEP, MINUTE, PriceType.LAST)`.
- Reads price from registry (`ohlcv_close`), NOT tick.price.
- No `_current_position`, `exit_manager`, `sim`.

**OHLCV indicator already present** (`indicators/general/ohlcv.py`): per-tick `_Bar.update`
maintains tick-exact `high`/`low` (same min/max algorithm as master numpy) and the actor
publishes `ohlcv_{tf}_high` / `ohlcv_{tf}_low` to the registry. At `on_bar(5min)` time the
registry holds the COMPLETED segment's extremes (reset on the next segment's first tick).

`BacktestExecutor` (backend/execution/backtest_executor.py in worktree) is the OLD master's
executor using BacktestReplay — NOT a Nautilus strategy, NOT the 3b target.

## Copy vs Rewrite

| Component | Decision | Rationale |
|-----------|----------|-----------|
| ExitManager (740L) | COPY VERBATIM | No async, no registry coupling beyond `.get()`, no wall-clock. Only imports change. |
| OpenPosition/ExitSignal | COPY VERBATIM | Pure dataclasses. |
| TradeSimulator (620L) | COPY VERBATIM | No async, no registry, pure math. Only BacktestConfig import. |
| Exit check loop | NEW GLUE (~30L) | Replicate replay.py per-segment loop inside on_bar(5min). |
| BacktestConfig | REUSE existing | Worktree already has backend/backtest/config.py. |

## A/B of Trades Approach

Old: `sim.trade_history` (list of SimulatedTrade.to_dict()). New: `strategy.sim.trade_history`
(same type after verbatim copy).
Match key `(entry_time, direction)`; tolerance exit_time ±300s, pnl ±0.001%, exit_price ±0.01,
exit_reason exact. TP1 partial = 2 SimulatedTrades in both → pairing must handle. Re-run signal
A/B to confirm position gate yields 0 extras.

## Red Flags (verified during propose)

1. `ContextState.allows_direction()` must exist in worktree context_state.py (used by
   `_check_context_invalidation`).
2. **bar.low/high vs segment true extremes** — PRIMARY RISK. Master uses numpy min/max of raw
   ticks. Resolved: read tick-exact `ohlcv_5m_low/high` from the registry at on_bar time
   instead of Nautilus `bar.low/high`. See proposal.
3. RegistryBridge must expose `get(module, key)` two-arg form for ExitManager.
4. Partial close pairing in A/B.
5. MAE/MFE timing: `sim.on_price_update()` BEFORE ExitManager check — preserve order.
