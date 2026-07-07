# ADR-0008 — Native Exit Timing: Empirical Probe Result and Decision

> **Disambiguation — do NOT confuse with ADR-0009.** This ADR is the narrow, still-**BLOCKED** probe
> about *when* to clear the in-memory `_current_position` flag after a native full exit (async
> `on_position_closed` dispatch). It is NOT the shipped native bracket-exit feature. The **shipped**
> decision — submitting SL/TP/TP1/TP2 as native reduce-only orders filled intrabar (backtest default,
> `--legacy-bar-exits` escape hatch, live pinned to legacy) — lives in
> `ADR-0009-native-intrabar-bracket-exits.md`. If any doc cites "ADR-0008" for the shipped brackets,
> it means ADR-0009. Nothing below changes.

**Status:** BLOCKED — design assumption disproved; implementation deferred pending redesign  
**Date:** 2026-06-17  
**Change:** nautilus-validation-honesty-and-cache-resilience (PR-3, WS-C)  
**Related:** SDD tasks S3-A1, S3-A2

---

## Context

`yaml_signal_strategy._check_exit_at_price` (line 548–553) handles native full exits by:

```python
self._submit_native_exit(exit_sig, price, timestamp)  # calls close_all_positions
self._process_exit_inline(exit_sig)                   # immediately clears _current_position = None
```

The design (WS-C) identified an operational concern: for live async TradingNode,
`_current_position` is set to `None` before the exchange confirms the fill.  The
proposed fix (Path A) was to defer the clear to the `on_position_closed` handler,
which would make `_current_position = None` happen exactly when NautilusTrader
confirms the position is closed.

**Critical unverified assumption (ADR-5 in the design):** Path A is only safe if
`on_position_closed` fires *synchronously* within the same Python call stack as
`close_all_positions` — before `close_all_positions` returns — so that the next
bar's `on_bar` would see `_current_position = None` correctly.

---

## Empirical Probe — S3-A1 Result

**Test file:** `backend_nautilus/tests/test_native_exit_timing_probe.py`  
**Test runner:** `.venv-nautilus` Python, BacktestEngine with 5 synthetic BTCUSDT ticks  
**Date run:** 2026-06-17

### Procedure

Three probe strategies measured event dispatch ordering using call-stack flags:

1. `_ProbeCloseAllPositions`: BUY tick 1, `close_all_positions` tick 3 —
   set `_inside_close_all = True` before call, `False` after; record flag value
   in `on_position_closed`.

2. `_ProbeSubmitOrderFullClose`: same pattern via explicit `submit_order` (SELL).

3. `_PathASimulation`: simulates Path A by deferring `_current_position_sim = None`
   to `on_position_closed`; records whether it is None after `close_all_positions`
   returns.

### Result — ALL TESTS CONFIRM ASYNC DISPATCH

| Probe | Expected (assumption) | Actual | Pass |
|-------|----------------------|--------|------|
| `close_all_positions` sync? | `True` (sync) | `False` (async) | ✓ (ASYNC) |
| `submit_order` SELL sync? | `True` (sync) | `False` (async) | ✓ (ASYNC) |
| Path A safe in backtest? | `True` (safe) | `False` (unsafe) | ✓ (UNSAFE) |

**`on_position_closed` fires AFTER the current event handler (`on_trade_tick`) returns.**
NautilusTrader's BacktestEngine message bus queues fill events and drains them between
data events — not synchronously within the submitting handler's call stack.

---

## Decision

### Path A — Event-driven deferred clear (REJECTED)

Defer `_current_position = None` from `_process_exit_inline` to `on_position_closed`.

**Rejected because:** ASYNC dispatch means `_current_position` would remain non-None
until after the current event handler returns.  In `run_replay_loop`, `on_bar` is
emitted synchronously from within `on_trade_tick` when a period boundary is detected.
If tick N crosses a 5m boundary immediately after the exit is submitted, `on_bar`
fires within tick N's `on_trade_tick`, sees `_current_position is not None`, and
attempts a duplicate exit on an already-submitted-for-close order.  This would break
correctness and potentially double-exit.

### Path B — `live_mode` branch (BLOCKED PENDING POLICY DECISION)

Add `if self._live_mode: <defer clear>` branch to `_check_exit_at_price`.

**Blocked because:** CLAUDE.md explicitly states: *"No branches `if backtest_mode: ...`
within the logic of indicators."*  While this specific restriction is worded for
indicators, the broader architectural rule in CLAUDE.md (one code path for backtest
and live) applies to the signal strategy.  This cannot be resolved without an explicit
policy exception from the project owner.

### Path C — Pending-fill set (POSSIBLE ALTERNATIVE — not evaluated in this change)

Track submitted exit order `client_order_id` in a `_pending_exit_order_ids` set.
In `_check_exit_at_price`, after `close_all_positions`:
- Do NOT clear `_current_position` immediately
- In `on_order_filled` / `on_position_closed`, if the fill ID matches a pending exit,
  THEN clear `_current_position`
- If the next `on_bar` finds `_current_position is not None` but
  `_pending_exit_order_ids` is non-empty, skip the exit check (position close pending)

This avoids the `live_mode` branch while being safe for both BacktestEngine and
TradingNode.  It requires additional design work and is out of scope for this change.

---

## Status of Current Code

The **current inline-clear behavior is operationally correct for BacktestEngine**:

1. `close_all_positions` submits order (queued fill event)
2. `_process_exit_inline` clears `_current_position = None` immediately
3. The queued fill event is dispatched between ticks → `on_position_closed` fires,
   updates trade history (which is its only responsibility)
4. The next bar's `on_bar` sees `_current_position = None` and skips exit check ✓

The identified live-mode gap (step 2 precedes fill confirmation) is theoretical and
has **zero impact in BacktestEngine** (SimulatedExchange fills synchronously during
inter-tick dispatch, so `on_position_closed` fires before the next tick's data arrives).

For live TradingNode: the window between `_current_position = None` and the exchange
fill confirmation is the duration of one network round-trip.  During this window the
strategy cannot re-enter (entry guard checks `_current_position`), which is the
correct safe behavior.  The risk is a missed re-entry signal, not a duplicate close.

---

## Recommendation

**Keep current behavior. Close PR-3 as `blocked` (probe-gated).**

The gap is a live-mode correctness nuance, not a correctness bug in backtesting or
paper trading.  The correct fix (Path C) requires new design work.  Implementing
Path B without an explicit CLAUDE.md policy exception is not acceptable.

Future work: design Path C (pending-fill set) as a separate SDD change when live
execution (Paso 8) is scoped.

---

## References

- SDD tasks S3-A1, S3-A2: `sdd/nautilus-validation-honesty-and-cache-resilience/tasks` (engram #1714)
- Design WS-C: `sdd/nautilus-validation-honesty-and-cache-resilience/design` (engram #1712)
- Probe test: `backend_nautilus/tests/test_native_exit_timing_probe.py`
- Exploration finding: engram #1710 (WS-C note on `_process_exit_inline`)
