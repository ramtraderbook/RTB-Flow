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
`config.live_mode=True` unless the paper/testnet opt-in `--native-brackets` is passed (see
"Live opt-in" below; mainnet refuses it), until the owner explicitly validates in paper that the
native bracket fills replicate real paper fills within tolerance. This is "Default B": ship the
native brackets in backtest where they are deterministic and reviewable, keep live on the known
legacy behavior until validated against real fills.

Zero impact on Cribado (screening) — cache screening only answers "does it signal?", never PnL.

---

### Live opt-in for paper/testnet (`--native-brackets`, default OFF)

`scripts/run_live_nautilus.py --native-brackets` enables these native bracket
exits in a live **paper** or **`--testnet-exec`** session, so live manages SL/TP
the same way the backtest does. The flag is off by default, so live keeps the
bar-close heuristic unless it is passed. With `--real`/`--mainnet-exec` the
runner exits with code 2 before building the node; mainnet keeps the bar-close
exits and its gate chain. Bracket orders are not persisted, so at `on_start`
(after Nautilus reconciles venue state) any open order or position latches the
session fail-closed: no entries, exits still allowed. Promotion to the live
default requires testnet sessions compared trade by trade with
`scripts/compare_fills_vs_backtest.py` against a Replay of the same capture.

## Consequences

- Backtest exit fills now match the real intrabar tick order — the "exits no-tick" debt is closed
  for backtest.
- Backtest and live temporarily use different exit models (documented, gated) until paper
  validation lifts the live pin.
- `total_fees` is not comparable across `nautilus_trade_fill` and `compat_fixed_slippage`.

---

## Known limitations (deferred)

- **Replay Nautilus (native brackets) is NOT bit-identical to LIVE (legacy bar-close MARKET) — honesty caveat.**
  The backtest default (native intrabar bracket exits, `nautilus_trade_fill`) and the LIVE path
  (paper/testnet/real, pinned to the legacy bar-close MARKET heuristic via Default B) resolve exits
  through **different models**. They are therefore NOT bit-identical for the same signal. Measured
  per-trade exit gap (audit run over the committed 50k aggTrades fixture, comparing the native-bracket
  fill vs. what the legacy bar-close heuristic would book):
    - **Normal conditions** (SL/TP not straddled inside a single fast bar): small — cents to low
      single-digit USDT per trade, and tens of seconds of exit-time difference. Immaterial for
      scalping aggregate PnL.
    - **Fast SL events** (price sweeps through the stop mid-bar): larger — the native bracket fills
      **intrabar at the real tick that crossed the level**, while the legacy heuristic books at the
      5m bar's `low→high→close` resolution, so on a violent wick the two can diverge by a
      materially larger amount (and the native fill is the more realistic of the two).
  This gap is **by design and already accepted**: it is exactly why native brackets are BACKTEST-only
  and LIVE stays legacy until Default B validation. **Do not treat a Replay Nautilus PnL as
  bit-for-bit predictive of live PnL until the native brackets are paper-validated (Default B).**
  Per-reason WR breakdowns are now label-consistent across the two lanes for a trailing-raised stop
  (both book `trailing_stop`): FIX G aligns the bar-close/live lane in `ExitManager.check_exit`
  step 1 (`exit_manager.py`) AND the DEFAULT native on-fill lane in `on_order_filled`
  (`yaml_signal_strategy.py`, via the `_bracket_sl_trailing_raised` flag — the trailing modify
  reuses the same SL client_order_id, so the flag is what distinguishes a raised SL from the
  initial one). But label parity is not fill parity — the price/time (and thus PnL) gap above
  still stands until Default B.

- **Bar-cadence trailing recompute is optimistic on a same-bar breach — GATED, not open code debt.**
  `_recompute_bracket_trailing` (in `backend_nautilus/signals/yaml_signal_strategy.py`)
  recomputes the trailing SL at bar close off the bar's FAVORABLE extreme, then checks
  only `seg_close` for a breach within that same bar. In a high-then-low (LONG) / low-then-high
  (SHORT) bar, a real tick-level trailing stop could have exited on the intrabar ADVERSE
  extreme; the `seg_close`-only check lets the position survive (optimistic survival vs. an
  *idealized tick-level* stop).

  **Why this is NOT a standalone fix (and why the current state is fidelity-correct):**
  `_recompute_bracket_trailing` runs ONLY on the native intrabar bracket path, which is
  **backtest-only** — `_native_bracket_exits = (not config.live_mode) and native_bracket_exits`
  pins it OFF in live (`yaml_signal_strategy.py`), and live is pinned to the legacy bar-close
  exit heuristic (see "Terminología canónica" in CLAUDE.md, Default B). Since the fidelity rule
  is backtest ↔ **live**, and live's trailing is itself bar-cadence (not tick-level), making the
  backtest native path tick-level in isolation would make the backtest exit on intrabar moves
  that live never produces → a NEW fidelity divergence, worse than the current bounded optimism.
  The honest resolution is therefore **gated on the native-bracket-vs-live reconciliation
  (Default B):** enabling native brackets in LIVE and validating them against real paper fills.
  Until that gate opens, the `seg_close`-only trailing is the correct, fidelity-preserving state
  (it matches live's bar-cadence behavior), not open debt to "just fix".

  When the Default B gate opens, the faithful design is a **native Nautilus `TRAILING_STOP`
  order** submitted to the venue (backtest `SimulatedExchange` AND live), so the exchange ratchets
  and fills the stop per-tick at the real trigger — eliminating both the bar-cadence approximation
  and any post-hoc ledger cap. Structure trailing (VPOC/VWAP) stays bar/indicator-cadence by
  nature. A prior cap-based attempt (`_pending_stop_exit_cap`) that market-closed and re-booked
  the ledger price was reverted for generating same-bar-re-entry ledger races (JD R4) — do NOT
  revive the cap approach; use native trailing-stop orders instead.

- **Stale-freshness gate × `skip_condition_exits` interaction is unreachable-by-construction
  (documented, no code change).** `ExitManager.check_exit`'s step-0 stale-aggTrade branch
  (`backend_nautilus/signals/exit_manager.py`) evaluates the price-independent condition exits
  (context_invalidation / max_hold — Group D) WITHOUT consulting the `skip_condition_exits` flag
  that the C2 debias (#212) uses to defer condition exits to the `seg_close` pass. This looks like
  a bias hole but it cannot fire: the `skip_condition_exits` seg-sweep runs only in the BACKTEST
  compat/cache lanes, where the freshness tracker is `None` (`_price_fresh` is always `True`) so
  the stale branch is never entered; and the LIVE path never uses the seg-sweep (`skip_condition_exits`
  is always its default `False`). There is no reachable code path where honoring the flag inside the
  stale branch changes behavior. Touching Group D (live-critical: max_hold MUST fire under a stale
  stream) for this unreachable case is net-negative risk, so it is intentionally left as-is.
  **If a future change ever wires a live-style freshness tracker into the backtest seg-sweep, the
  stale branch must be updated to honor `skip_condition_exits` at that time.**

---

## References

- Archived change: `openspec/changes/archive/2026-07-07-native-intrabar-bracket-exits/`
- Status matrix row: `docs/NAUTILUS_STATUS.md` §4 (Exits intrabar nativos)
- Operational usage: `docs/NAUTILUS_BACKTESTER_USAGE.md`
- ADR-0008 (`_current_position` clear-timing probe — separate, BLOCKED)
