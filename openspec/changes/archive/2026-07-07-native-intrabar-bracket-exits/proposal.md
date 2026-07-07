# Proposal — Native Intrabar Bracket Exits (Option A)

**Change ID:** `native-intrabar-bracket-exits`
**Status:** PROPOSED
**Owner:** Ramiro (@ramTraderBook)
**Engine:** `backend_nautilus/` (canonical Nautilus)
**Carril:** B (Replay Nautilus / VALIDATED) — **does NOT touch Cribado / cache**

---

## Problem

In the canonical native path (`nautilus_trade_fill`), SL/TP/trailing exits are
**polled at 5-minute bar close** (`yaml_signal_strategy.on_bar` →
`_check_exit_at_price`, iterating `bar.low → bar.high → bar.close`). When SL and
TP both fall inside the same 5m bar's `[low, high]`, the outcome is decided by a
**fixed low→high→close priority heuristic**, not by the order the price actually
touched the levels in the tick stream.

This produces a measured, non-trivial fidelity bias:

- **Measured `same_bar_sl_tp` = 5.26%** of exit-decision bars on 2026-03-10
  (1 of 19 bars; diagnostic added in this session, runs on every backtest).
- That single ambiguous bar is the **same trade that flips win→loss** between the
  native (`SimulatedExchange`) and compat (`TradeSimulator`) fill models in
  `test_compat_vs_native_parity_full_day` — i.e. ~14% of that day's trades had
  their win/loss outcome decided by the heuristic rather than by real tick order.

The strategy comment already names this as a known debt and points to native
`SimulatedExchange` fills as the intended endpoint.

## Why it matters (fidelity is inviolable)

The backtester exists to find edge that will trade with real money. An exit
heuristic that resolves ~1 in 19 exit bars differently from how the market
actually fills means the detected edge on those marginal trades is partly an
artifact of the heuristic. For scalping (the project's #1 priority), where SL/TP
are tight and frequently reachable within one 5m bar, this is exactly where PnL is
most sensitive.

## Proposed solution (Option A — the professional choice)

On entry, submit **native reduce-only bracket orders** to the `SimulatedExchange`:
a **STOP_MARKET for the SL** and **LIMIT order(s) for TP1/TP2**, linked by OCO
contingency. The exchange matches them **intrabar against the real aggTrade tick
stream, in the true order the levels were touched** — eliminating the same-bar
SL+TP ambiguity, killing the LONG/SHORT priority asymmetry, and using the **same
order path in backtest, paper, testnet, and real** (the inviolable fidelity rule).

Trailing-stop updates and the macro `context_invalidation` / `max_hold` exits
(which are time/context conditions, not price levels) remain strategy-driven on
bar close, modifying or cancelling the native orders.

## Scope

**In scope**
- Native bracket submission (SL stop-market + TP limit, reduce-only, OCO) for
  `nautilus_trade_fill`.
- Partial TP1 → remaining qty (TP2 + SL) coordination.
- Trailing-stop expressed as native stop-order modification on bar close.
- Fee accounting reflecting actual maker/taker fill side from Nautilus events.
- Fidelity regression proving tick-order resolution of same-bar SL+TP.
- Opt-in rollout flag, then default flip after gates pass.

**Non-goals**
- Per-tick trailing recomputation (v1 keeps bar-close trailing cadence).
- Module 3.2 depth / L2 queue-position fills (`nautilus_l2_fill` stays separate).
- Any change to the **Cribado cache** path (`nautilus_cache_evaluator`,
  `build_cache_nautilus`) — explicitly untouched, no rebuild required.
- Changes to the compat (`TradeSimulator`) baseline.

## Success criteria

1. On a synthetic bar where ticks touch **TP before SL**, native exits at **TP**
   (heuristic would have exited at SL for a long) — and vice versa.
2. `same_bar_sl_tp` ambiguous bars are resolved by tick order, not priority.
3. Determinism tests pass (bit-identical metrics across two identical runs).
4. Per-trade `exit_reason` and entry timing remain structurally consistent.
5. Native-vs-real (paper/testnet) fill parity unaffected or improved.

See `design.md` for architecture and `tasks.md` for the implementation breakdown.
