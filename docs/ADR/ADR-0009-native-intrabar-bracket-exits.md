# ADR-0009 — Native Intrabar Bracket Exits

**Status:** ACCEPTED — shipped; default in BACKTEST
**Date:** 2026-07-04
**Change:** `native-intrabar-bracket-exits` (archived at `openspec/changes/archive/2026-07-07-native-intrabar-bracket-exits/`)
**Related:** PR #138 · `docs/NAUTILUS_STATUS.md` §4 · ADR-0008 (a SEPARATE, still-blocked probe — see Disambiguation)

---

## Disambiguation vs ADR-0008

ADR-0008 (`ADR-0008-native-exit-timing.md`) documents a different, narrower and still-**BLOCKED**
question: *when* to clear `_current_position` after a native full exit, given that
`on_position_closed` dispatches **asynchronously** in the BacktestEngine message bus. That probe is
about deferring an in-memory flag; its BLOCKED status is honest and unchanged.

THIS ADR (0009) records the **shipped** decision: submitting SL/TP/TP1/TP2 as native reduce-only
orders that fill intrabar. The two are independent. Any doc/code citing "ADR-0008" for the shipped
bracket exits is a mis-citation — the shipped brackets have always been this ADR.

---

## Context

The legacy exit model decided SL/TP exits at the **close of the 5m bar**, walking the bar with a
`low → high → close` heuristic. This is the "exits no-tick" debt: exits were resolved on aggregated
bar geometry, not on the real intrabar tick order. For strategies whose edge lives in the exit
(tight targets, bracket ordering, partial take-profits), the bar-close heuristic diverges from how
a real venue would fill the orders.

NautilusTrader's `SimulatedExchange` already fills native orders intrabar in real tick order. The
opportunity was to stop simulating exits heuristically and instead let the exchange fill them.

---

## Decision

Submit stop-loss and take-profit legs as **native reduce-only orders** to the `SimulatedExchange`,
which fills them **intrabar, in the real order of the ticks**:

- **OCO / cancel**: sibling legs are linked; when one fills, the others are cancelled.
- **Partial fills**: a terminal full-qty leg can partial-fill in fine slices while a sibling SL
  closes the remainder.
- **Condition exits**: keep their single ledger row.
- **Trailing**: native, via order `modify`.
- **Determinism**: verified ×3; two adversarial reviews.

`native_bracket_exits` is **default `True` in backtest**. The reversible escape hatch is
`--legacy-bar-exits` (equivalently `native_bracket_exits=False`), which restores the legacy
`low → high → close` bar-close heuristic.

### Ledger attribution

When a **terminal** full-qty leg (`take_profit_1` or `take_profit_2`) partial-fills in fine slices
and a sibling SL closes the remainder, the ledger **separates** the trade into two attributed rows
(the leg's `is_partial` portion + the `stop_loss` remainder) rather than one mislabeled merged row.
This now covers **both TP1 and TP2** (TP2 always closes 100% of the remainder). Money always
conserves — the per-leg deltas sum to `Position.realized_pnl`; only the per-reason attribution is
recovered.

### Fees diverge by design

Native exits charge maker/taker per real fill, so `total_fees` diverges from
`compat_fixed_slippage` **by design**. The full-day parity test validates `trade_count` + `win_rate`
and treats the fee divergence as an intentional warning, not a failure.

---

## Scope boundary: BACKTEST only — LIVE stays legacy ("Default B")

This decision applies **only to BACKTEST**. The **LIVE path (paper/testnet/real) stays pinned to
the legacy bar-close heuristic** (`native_bracket_exits=False`) regardless of
`BacktestConfig.native_bracket_exits`. `YAMLSignalStrategy` pins `_native_bracket_exits=False` when
`config.live_mode=True`, without exception, until the owner explicitly validates in paper that the
native bracket fills replicate real paper fills within tolerance. This is "Default B": ship the
native brackets in backtest where they are deterministic and reviewable, keep live on the known
legacy behavior until validated against real fills.

Zero impact on Cribado (screening) — cache screening only answers "does it signal?", never PnL.

---

## Consequences

- Backtest exit fills now match the real intrabar tick order — the "exits no-tick" debt is closed
  for backtest.
- Backtest and live temporarily use different exit models (documented, gated) until paper
  validation lifts the live pin.
- `total_fees` is not comparable across `nautilus_trade_fill` and `compat_fixed_slippage`.

---

## Known limitations (deferred)

- **Bar-cadence trailing recompute is optimistic on a same-bar breach.**
  `_recompute_bracket_trailing` (in `backend_nautilus/signals/yaml_signal_strategy.py`)
  recomputes the trailing SL at bar close off the bar's FAVORABLE extreme, then checks
  only `seg_close` for a breach within that same bar. In a high-then-low (LONG) / low-then-high
  (SHORT) bar, a real tick-level trailing stop could have exited on the intrabar ADVERSE
  extreme; the `seg_close`-only check lets the position survive (optimistic survival →
  slightly overstated edge). Deferred: a faithful fix needs either a tick-level trailing
  stop or a leak-free SL-capped market close. A prior cap-based attempt (`_pending_stop_exit_cap`)
  was reverted for generating same-bar-re-entry ledger races (JD R4).

---

## References

- Archived change: `openspec/changes/archive/2026-07-07-native-intrabar-bracket-exits/`
- Status matrix row: `docs/NAUTILUS_STATUS.md` §4 (Exits intrabar nativos)
- Operational usage: `docs/NAUTILUS_BACKTESTER_USAGE.md`
- ADR-0008 (`_current_position` clear-timing probe — separate, BLOCKED)
