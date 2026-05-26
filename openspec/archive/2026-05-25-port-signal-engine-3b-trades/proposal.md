# Proposal: Fase 3b — TRADES parity (ExitManager + OpenPosition + position gate + slim simulator)

## Intent

Fase 3a ported the Motor de Señales to `YAMLSignalStrategy` and PROVED signal parity (0%
mismatch), but with a known scope artifact: 2 extra signals/day because there is no position
gate and no exit lifecycle. Fase 3b closes the loop: port the exit path (ExitManager +
OpenPosition + ExitSignal), add the position gate, copy the slim TradeSimulator, and prove
**trade-level parity** against master via a real A/B run. Re-running the signal A/B must then
show **0 extras** — confirming the gate is the sole cause of the 3a delta.

This is **paridad-con-lo-viejo**: the goal is bit-for-bit equivalence with master's
slippage/fee TradeSimulator. Fase 3c will swap TradeSimulator for Nautilus's real matching
engine. 3b must NOT change economics — only relocate the same logic into the Nautilus Strategy.

## Scope

### In Scope
- Copy VERBATIM `backend/signals/exit_manager.py` → `backend_nautilus/signals/exit_manager.py`
  (carries `OpenPosition` + `ExitSignal` dataclasses). Only import-path edits.
- Copy VERBATIM `backend/backtest/simulator.py` →
  `backend_nautilus/backtest/simulator.py` (`TradeSimulator` + `SimulatedTrade`). Only the
  `BacktestConfig` import edit.
- Extend `YAMLSignalStrategy` (~80-100 LOC glue): `_current_position` field, top-of-loop
  position gate, slim `TradeSimulator` init, per-5min-segment exit loop inside `on_bar(5min)`,
  inline `_process_exit` equivalent (clear/partial-update `_current_position`), end-of-replay
  force-close on `on_stop`.
- A/B trade harness: run both systems same date/strategy/config; pair `trade_history` by
  `(entry_time, direction)`; assert exit_reason exact, exit_time ±300s, pnl ±0.001%,
  exit_price ±0.01. Handle TP1 → 2 SimulatedTrades pairing.
- Re-run the 3a signal A/B → assert 0 extras.
- Verify tick-exact segment low/high (see Approach — primary risk).

### Out of Scope
- Real Nautilus matching engine / OrderFactory / fills → **Fase 3c**.
- Live eval cadence decision → **Fase 6**.
- Depth (Módulo 3.2) exits / `full` mode → later phase.
- Risk manager / PositionManager wiring (`can_open_position`, daily_pnl, margin) — master
  guards it behind `self._position_manager is not None`; backtest path runs with PM=None, so
  no port needed for trade parity.
- ANY change to `master` (`git diff master -- backend/` must stay empty).

## Capabilities

### New Capabilities
- `nautilus-trade-lifecycle`: position gate + exit-check loop + slim trade simulation inside
  `YAMLSignalStrategy`, producing a `trade_history` byte-comparable to master's.

### Modified Capabilities
- None. (3a's signal capability is unchanged at the spec level; the gate only removes the
  documented scope artifact — behavior converges TO the existing master spec, not away.)

## Approach

### 1. Verbatim copies (confirmed safe)
`ExitManager`/`OpenPosition`/`ExitSignal` and `TradeSimulator`/`SimulatedTrade` are pure-sync,
no async, no wall-clock, no Nautilus coupling. The ONLY edits are import paths
(`backend.signals.* → backend_nautilus.signals.*`, `BacktestConfig`,
`from ...freshness import FreshnessTracker` → worktree). Pre-flight checks before copy:
- `RegistryBridge.get(module, key)` two-arg form exists (ExitManager trailing/exhaustion reads).
- `ContextState.allows_direction(direction)` exists (context_invalidation exit).
- `BacktestConfig` exposes `slippage_pct`, `taker_fee`, `maker_fee`, sizing fields.

### 2. Exit-check cadence — EXACT order (load-bearing)
Master segments precise mode by `BASE_MS = 300_000` (5 min) and, per segment with an open
position, calls in THIS order:
```
for (check_price, check_ts) in [(seg_low, ts_first), (seg_high, ts_last), (seg_close, ts_last)]:
    sim.on_price_update(check_price, check_ts)
    if _current_position is not None:
        fully_closed = _check_exit_at_price(...)   # update_extremes → check_exit → on_exit_signal → _process_exit
        if fully_closed: break
```
This maps cleanly to `on_bar(5min)`: the 5-min bar fires once per segment, after all Actors
processed the segment's ticks (3a already relies on this ordering for signal parity). The glue
inside `on_bar(5min)`, BEFORE `_evaluate`, replicates the 3-price loop with the SAME order.
**Order matters**: low is checked first (favors SL-before-TP within a bar for a LONG), so a bar
that touches both SL and TP resolves to SL — replicating this exactly is required for parity.
`ts_first` for the low and `ts_last` for high/close mirror master's timestamps; on_bar exposes
`bar.ts_event` (= ts_last). For `ts_first` we use `segment_start_ms = (ts_last_ms // 300000) *
300000` (the only consumer is MAE/MFE timestamping + ExitSignal.exit time, both tolerance-
matched within ±300s, so a 5-min-boundary timestamp is within tolerance).

### 3. PRIMARY RISK — segment low/high fidelity, and the mitigation
Master's `seg_low/seg_high` are `numpy price_arr[s:e].min()/.max()` — the TRUE extremes of every
aggTrade tick in the segment. The naive Nautilus approach reads `bar.low`/`bar.high` from the
5-min time bar. Those are produced by Nautilus's internal `TimeBarAggregator` over the SAME
`PriceType.LAST` tick stream, bucketed by the same fixed 5-min windows — so in principle they
are identical. BUT this is not guaranteed and is the make-or-break for SL/TP parity: a single
tick of difference in either extreme can flip whether SL or TP fires, which cascades into a
totally different trade and downstream divergence.

**Decision: do NOT rely on Nautilus `bar.low/bar.high`.** The worktree already has an OHLCV
indicator (`indicators/general/ohlcv.py`) whose `_Bar.update` maintains tick-exact `high`/`low`
with the IDENTICAL min/max algorithm as master, publishing `ohlcv_5m_high` / `ohlcv_5m_low` to
the registry. At `on_bar(5min)` time (after the segment's last tick, before the next segment's
first tick) the registry holds the COMPLETED segment's tick-exact extremes. The Strategy reads
`ohlcv_5m_low` / `ohlcv_5m_high` / `ohlcv_5m_close` from the bridge — same source already proven
byte-exact in 3a — eliminating the bar.low/high uncertainty entirely.

**Verification (mandatory, even with the mitigation):** a test that, over a real day, compares
the registry's `ohlcv_5m_low/high` at each on_bar against master's `price_arr[s:e].min()/.max()`
for the same segment. Expected: byte-identical (both min/max over the same tick set, float64).
If they diverge → that is a deeper segmentation/timing bug to fix before trade parity is
claimed; do NOT paper over it with `bar.low/high`.

### 4. Position lifecycle (replicate master exactly)
- Set: after a LONG/SHORT signal in `_evaluate`, `_current_position =
  OpenPosition.from_signal(sig, exit_config)` (engine.py:457-459).
- Gate: top-level `if self._current_position is not None: return` before CAPA 2, plus the
  in-loop `if self._current_position is not None: break` (engine.py:412, 425-426).
- Clear: inline `_process_exit` equivalent — full close → `_current_position = None`; partial
  (TP1) → `remaining_pct -= close_pct`, `tp1_hit = True`, keep position. No DB persistence in
  backtest (skip `_persist_position`/`_clear_persisted_position`; they are crash-recovery only).
- End-of-replay: `on_stop` force-closes any open position at last `seg_close` so trade_history
  is complete (match master's final-flush behavior).

### 5. Slippage / fees / sizing
Identical to master via the SAME `BacktestConfig`. The verbatim `TradeSimulator` guarantees
identical math. A/B uses the same config object for both systems.

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend_nautilus/signals/exit_manager.py` | New | Verbatim copy + import edits (~7 lines). |
| `backend_nautilus/backtest/simulator.py` | New | Verbatim `TradeSimulator` copy + import edit. |
| `backend_nautilus/signals/yaml_signal_strategy.py` | Modified | +position gate, +sim, +exit loop in on_bar(5min), +force-close on_stop (~80-100 LOC). |
| `backend_nautilus/registry/bridge.py` | Verify | Confirm `get(module, key)` two-arg form for ExitManager. |
| `backend_nautilus/tests/` | New | A/B trade harness + ohlcv_5m extremes verification test. |
| `master backend/` | NONE | `git diff master -- backend/` must be empty. |

### Slim simulator location
`backend_nautilus/backtest/simulator.py` — mirrors master's `backend/backtest/simulator.py`,
keeps the BacktestConfig import natural, and keeps `signals/` for engine logic only.

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| Nautilus `bar.low/high` ≠ tick extremes → SL/TP flips | High (if used) | Do NOT use bar OHLC. Read tick-exact `ohlcv_5m_low/high` from registry; verification test vs master numpy min/max. |
| Exit-price-order subtlety (low vs high first within a bar) | Medium | Replicate exact `(low, high, close)` order; break on full close; covered by trade A/B. |
| TP1 partial pairing breaks A/B comparison | Medium | Pair by `(entry_time, direction)` then split partial vs remainder by `is_partial`; assert both legs. |
| RegistryBridge `.get()` / `ContextState.allows_direction` signature mismatch | Low | Pre-flight verify before copy; adapt the ~7 import lines only, never the logic. |

## Rollback Plan

All work is additive in the `backend_nautilus/` tree on `migrate/nautilus`. Rollback =
`git revert` / delete the new files and the `YAMLSignalStrategy` additions. 3a signal parity is
unaffected (the gate only removes extras; reverting restores the documented 3a behavior).
Master is never touched, so production is risk-free regardless.

## Dependencies

- 3a complete + archived (DONE — observation #1088, 0% signal mismatch).
- Worktree `BacktestConfig`, `RegistryBridge.get`, `ContextState.allows_direction`,
  `FreshnessTracker` stub present (verify in spec/design).

## Success Criteria

- [ ] `exit_manager.py` + `simulator.py` copied verbatim (only import lines differ).
- [ ] Signal A/B: 0 extras (position gate works).
- [ ] Trade A/B: `trade_history` matches master by `(entry_time, direction, exit_reason,
      exit_time ±300s, pnl ±0.001%, exit_price ±0.01)`, partials included.
- [ ] `ohlcv_5m_low/high` verified == master `price_arr[s:e].min()/.max()` (or divergence fixed).
- [ ] `git diff master -- backend/` empty.
- [ ] Byte-exact indicators + 3a signal parity intact.
