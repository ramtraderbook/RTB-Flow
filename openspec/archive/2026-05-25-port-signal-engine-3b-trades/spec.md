# Spec: Fase 3b — Trade Lifecycle Parity (`port-signal-engine-3b-trades`)

## Purpose

Define what MUST be true after Fase 3b is applied. The change ports the exit
path (ExitManager + OpenPosition + ExitSignal + TradeSimulator) into the
Nautilus worktree, wires them into `YAMLSignalStrategy`, adds the position gate,
and proves trade-history parity against the master backtest.

---

## Requirements

### Requirement: FR-COPY-1 — Verbatim Module Copy

The system MUST copy `backend/signals/exit_manager.py` to
`backend_nautilus/signals/exit_manager.py` and `backend/backtest/simulator.py`
to `backend_nautilus/backtest/simulator.py` with ONLY import paths changed.
No logic, constant, or algorithm change is permitted.

#### Scenario: Exit manager copy is logic-identical

- GIVEN both files are copied with import-only edits
- WHEN a byte-diff is performed on all non-import lines
- THEN zero differences exist between master and worktree versions

#### Scenario: Simulator copy is logic-identical

- GIVEN `backend_nautilus/backtest/simulator.py` exists
- WHEN its logic (slippage model, fee calculation, partial close math) is compared
  to master
- THEN all numeric results are bit-exact for the same inputs

---

### Requirement: FR-POS-1 — Position Gate (Top-Level Return)

`YAMLSignalStrategy._evaluate()` MUST return early (before iterating strategies)
if `self._current_position` is not `None`.

#### Scenario: Active position blocks new signal evaluation

- GIVEN `self._current_position` is set (position open)
- WHEN `_evaluate()` is called
- THEN it returns immediately without invoking any strategy evaluator
- AND no new LONG or SHORT signal is appended

---

### Requirement: FR-POS-2 — In-Loop Break

Within the strategy iteration loop, the system MUST break immediately when
`self._current_position` becomes non-`None` during the current loop pass.

#### Scenario: Second strategy blocked mid-loop

- GIVEN two strategies are registered and the first emits a LONG signal
- WHEN `_current_position` is set after the first signal
- THEN the loop breaks and the second strategy is never evaluated
- AND total signals emitted equal exactly one per entry opportunity

---

### Requirement: FR-POS-3 — Position Lifecycle

`self._current_position` MUST be set via `OpenPosition.from_signal(signal, exit_config)`
immediately after a LONG or SHORT signal passes all checks. It MUST be cleared
(`None`) only when a full close (`close_pct >= 100`) is processed.
For partial close (TP1), `position.remaining_pct` is reduced and
`position.tp1_hit` is set to `True`; the position object remains non-`None`.

#### Scenario: Entry sets position

- GIVEN a LONG signal is emitted and passes risk checks
- WHEN the signal is appended
- THEN `self._current_position` is an `OpenPosition` instance immediately
- AND `_evaluate()` will return early on the next invocation

#### Scenario: Full close clears position

- GIVEN a position is open and ExitManager returns `close_pct = 100`
- WHEN `_process_exit` equivalent runs
- THEN `self._current_position` is set to `None`

#### Scenario: Partial close preserves position

- GIVEN a position is open and ExitManager returns `close_pct < 100` (TP1)
- WHEN the partial exit is processed
- THEN `self._current_position` remains non-`None`
- AND `position.tp1_hit` is `True`
- AND `position.remaining_pct` equals `100 - close_pct`

---

### Requirement: FR-EXIT-1 — Exit Check Cadence (3-Price Order)

In `on_bar(5min)`, if a position is open, the system MUST check three prices
IN ORDER before calling `_evaluate()`:

1. `ohlcv_5m_low` at `ts_first` (segment tick minimum)
2. `ohlcv_5m_high` at `ts_last` (segment tick maximum)
3. `ohlcv_5m_close` at `ts_last`

For each price: call `sim.on_price_update(price, ts)`, then
`pos.update_extremes(price)`, then `exit_manager.check_exit(...)`.
If the check returns a full close, stop iterating remaining prices.

#### Scenario: Exit check precedes evaluate

- GIVEN a position is open when `on_bar(5min)` fires
- WHEN the bar handler runs
- THEN exit check executes before `_evaluate()` is called

#### Scenario: Low-first — SL beats TP when both touched in same bar

- GIVEN a position with SL = 95 000 and TP2 = 96 000 open
- AND the bar has low = 94 900 and high = 96 100
- WHEN exit prices are checked in (low, high, close) order
- THEN SL fires on the low check
- AND the high check is never reached (loop broke)
- AND exit_reason is "stop_loss"

#### Scenario: Break on full close

- GIVEN exit fires with `close_pct >= 100` on the low check
- WHEN `_check_exit_at_price` returns True
- THEN the high and close checks are skipped

#### Scenario: Partial close continues checking

- GIVEN TP1 fires with `close_pct < 100` on the high check
- WHEN the high check completes
- THEN the close check still executes
- AND `position.tp1_hit` is True after the high check

---

### Requirement: FR-EXIT-2 — ExitManager Priority Order

ExitManager MUST evaluate exit mechanisms in this order: (1) fixed SL,
(2) TP1, (3) TP2, (4) trailing stop (update watermarks then check),
(5) context_invalidation, (6) max_hold_time, (7) tape_exhaustion.
`FreshnessTracker` MUST be `None` in backtest mode; all freshness checks
MUST pass automatically.

#### Scenario: Trailing stop fires after activation threshold

- GIVEN a position with trailing stop enabled and activation met
- WHEN price retraces past the trailing level
- THEN exit_reason is "trailing_stop"

#### Scenario: Context invalidation exits open position

- GIVEN a position is open and market context shifts to deny the position direction
- WHEN ExitManager evaluates context_invalidation
- THEN exit_reason is "context_invalidation" and close_pct is 100

#### Scenario: Max hold time exits position

- GIVEN a position has been open longer than `max_hold_seconds`
- WHEN ExitManager checks max_hold_time
- THEN exit_reason is "max_hold_time"

#### Scenario: tape_exhaustion with None FreshnessTracker is graceful

- GIVEN `FreshnessTracker` is `None` (backtest mode)
- WHEN ExitManager evaluates tape_exhaustion
- THEN no exception is raised and tape_exhaustion check is skipped

---

### Requirement: FR-PRICE-1 — Registry-Sourced Exit Prices (No Nautilus Bar OHLC)

Exit price checks MUST use `ohlcv_5m_low` and `ohlcv_5m_high` from the
indicator registry (tick-exact values computed from numpy `price_arr.min()`
and `price_arr.max()`). The system MUST NOT use `bar.low` / `bar.high`
from the Nautilus `Bar` object as exit price sources.

#### Scenario: Registry low/high equals numpy tick extremes

- GIVEN a completed 5-minute segment with N trades
- WHEN `ohlcv_5m_low` and `ohlcv_5m_high` are read from the registry
- THEN they equal `price_arr[s:e].min()` and `price_arr[s:e].max()` exactly
- AND no floating-point rounding difference exists between registry and numpy values

#### Scenario: Divergence fails loudly

- GIVEN a verification test comparing registry extremes to master numpy extremes
- WHEN any segment shows `abs(registry_low - numpy_low) > 0` or
  `abs(registry_high - numpy_high) > 0`
- THEN the test fails with a descriptive error identifying the divergent segment

---

### Requirement: FR-SIM-1 — TradeSimulator Integration

The system MUST instantiate `TradeSimulator` within `YAMLSignalStrategy` using
the same `BacktestConfig` (slippage_pct, taker_fee, maker_fee, sizing mode)
as the master run. `sim.on_price_update()` MUST be called before
`exit_manager.check_exit()` for MAE/MFE correctness. On strategy teardown
(force close at end of replay), the remaining position MUST be closed at
`seg_close`.

#### Scenario: Slippage applied identically

- GIVEN the same entry price and BacktestConfig
- WHEN a LONG position is opened in the Nautilus strategy
- THEN entry_price in the SimulatedTrade equals `price * (1 + slippage_pct)`,
  matching master output exactly

#### Scenario: Force close at end of replay

- GIVEN a position remains open when `on_stop` fires
- WHEN on_stop executes
- THEN the position is closed at the last known `seg_close` price
- AND a SimulatedTrade is recorded with exit_reason "force_close"

---

## Parity Acceptance Criteria

### Requirement: FR-PAR-1 — Signal A/B: Zero Extra Signals

After adding the position gate, the signal count produced by
`YAMLSignalStrategy` MUST equal the master signal count for the same
date range and strategy. Zero extra LONG/SHORT signals are permitted.

#### Scenario: No extra signals across a full day

- GIVEN master produces N entry signals for date D
- WHEN Nautilus strategy runs the same date with position gate active
- THEN Nautilus produces exactly N entry signals
- AND no signal timestamp pair (ts, direction) is present in Nautilus but absent
  in master

---

### Requirement: FR-PAR-2 — Trade A/B: History Matches Within Tolerance

`strategy.sim.trade_history` MUST match master `sim.trade_history` within:
- `exit_reason`: exact string match
- `exit_time`: within ±300 s
- `pnl`: within ±0.001% relative
- `exit_price`: within ±0.01 (absolute)
- Trade count: equal

Pairs are matched by `(entry_time, direction)`. TP1 produces TWO
`SimulatedTrade` entries (partial + remainder); both legs MUST be paired.

#### Scenario: Full-day trade A/B match

- GIVEN master and Nautilus both process date D with strategy S
- WHEN trade histories are sorted by (entry_time, direction) and paired
- THEN every pair satisfies all tolerance bounds
- AND unpaired trades count is zero

#### Scenario: TP1 partial pairing

- GIVEN a trade exits via TP1 partial then TP2 remainder
- WHEN trade_history is inspected
- THEN exactly 2 SimulatedTrade records exist for that entry
- AND the first has `is_partial = True` and exit_reason "take_profit_1"
- AND the second has `is_partial = False` and exit_reason "take_profit_2"

---

## Invariants (Must Not Regress)

- `git diff master -- backend/` MUST produce empty output (master is READ-ONLY).
- Fase 3a signal parity MUST remain intact (byte-exact indicator snapshot from 3a).
- `BacktestConfig` slippage/fee/sizing fields MUST not be modified in any copy.
