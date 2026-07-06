# Verify Report — Native Intrabar Bracket Exits (Option A)

**Change:** `native-intrabar-bracket-exits` · **Date:** 2026-06-30 · **Flag:** opt-in (default off)

## Gates

| Gate | Status | Evidence |
|---|---|---|
| Determinism (bracket mode) | ✅ PASS | `test_determinism_bracket_mode_triple_run_bounded_1d` — 3 identical runs, bit-identical metrics/trades/equity (b0d4132) |
| Adversarial review | ✅ 2× | Phase 3 OCO path (de7f1a6, 4 fixes) + Phase 3.3 partial path (ace795a, 5 fixes incl. C1) |
| Off-path safety | ✅ | All new branches gated by `native_bracket_exits`/`_sim is None`; off-path tests green |
| Cribado isolation | ✅ | Cache code never touched; `code_hash` unchanged; no rebuild |
| Fidelity oracle | ✅ | `test_native_bracket_exits` — native exits resolve SL/TP by tick order (vs the low→high→close heuristic) |

## 6.1 — Off vs On measurement

Same strategy/data, bar-close heuristic (flag OFF) vs native bracket intrabar (flag ON).

**Strategy `05152026_diagnostic_vwap_tap_fidelity`, 2026-03-10 (single day):**

| Metric | OFF (bar-close) | ON (native bracket) |
|---|---|---|
| Trades | 7 | 13 |
| PnL | **-7.26** | **~+0.4** (with 5.1 maker fees; total_fees 10.54) |
| Exit mix | sl/tp1/max_hold | stop_loss 4 / take_profit_1 8 / max_hold 1 |
| `same_bar_sl_tp` | 5.26% (1/19 exit-bars) | (resolved by tick order) |

**Reading:** the bar-close heuristic produced a pessimistic **-7.26**; the faithful
intrabar resolution gives ~breakeven/positive. The trade-count difference (7→13)
is from intrabar exits freeing the position lock faster (more rotation) — a
legitimate fidelity effect, not corruption. The single ambiguous bar (5.26%) is the
trade whose win/loss flipped between native and compat — exactly what bracket exits
resolve by real tick order.

> **Multi-day off-vs-on is PENDING** — a full multi-day replay in bracket mode is
> slow (>30 min for ~5 days; bracket mode adds native-order processing overhead).
> The single-day measurement + repeated identical smokes during dev establish the
> direction and determinism; a bounded multi-day sweep is a follow-up.

## Known debts (non-blocking, opt-in path)

- A trailing SL hit tags `stop_loss` (the native SL order), not `trailing_stop`.
- Partial-leg `entry_quantity` shows `None` in `trades.json` export (cosmetic).
- Live-mode: post-fill protective-order window (network round-trip) — inherent to
  post-fill submission; backtest window is zero (synchronous dispatch).
- Phase 4 trailing "into profit" not captured end-to-end on the test day (trailing
  didn't activate before TP1/SL); modify mechanism proven in a probe.

## Flip decision

Default stays OFF. The backtest-internal gates are met, but the bracket path makes a
fidelity claim to be validated against REAL fills (paper/testnet) before becoming
canonical. Re-evaluate the flip after paper validation; record the exact criterion in
`docs/STRATEGY_PROMOTION_WORKFLOW.md`.

## Addendum (post-report state)

- **Backtest default flipped to ON** (ADR-0008, PR #138): `native_bracket_exits`
  defaults to `True` in backtest; `--legacy-bar-exits` is the opt-out. The report
  header ("default off") reflects the original opt-in state at 2026-06-30.
- **Ledger attribution now covers TP1 AND TP2 terminal partials.** A full-qty
  terminal leg that partial-fills across thin slices before a sibling SL closes the
  remainder is SPLIT into two attributed rows (the leg's own `take_profit_1` /
  `take_profit_2` `is_partial` portion + a `stop_loss` remainder) instead of one
  merged mislabeled row. The TP1 case was fixed first (mem #2493); the TP2 case
  (TP2 always closes 100% of the remainder) extends the same proven predicate,
  guarded by `closing_reason` so a deferred TP2 is never split by its own later
  slice. Money always conserves (per-leg deltas sum to `Position.realized_pnl`);
  only per-reason attribution is recovered. Tests:
  `test_native_ledger_terminal_tp1_split.py`, `test_native_ledger_terminal_tp2_split.py`.
- **Fee-model divergence is by-design.** Native charges the true maker/taker fee per
  fill; compat uses fixed slippage. `total_fees` therefore diverges between the two
  lanes. The full-day compat-vs-native parity test asserts `trade_count` + `win_rate`
  structurally and treats the `total_fees` divergence as an intended warning
  (`test_native_parity.py::test_compat_vs_native_parity_full_day`).
- **LIVE stays legacy-pinned** (`native_bracket_exits=False`) pending owner validation
  of native brackets against real paper fills (Default B). Unchanged from the report.
