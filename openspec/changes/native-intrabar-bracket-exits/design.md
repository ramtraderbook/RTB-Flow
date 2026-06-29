# Design / Spec — Native Intrabar Bracket Exits (Option A)

**Change ID:** `native-intrabar-bracket-exits`
**Reads:** `proposal.md`

---

## 1. Current state (grounding)

| Concern | Today (`nautilus_trade_fill`) | File / anchor |
|---|---|---|
| Entry | `order_factory.market(...)` market order | `yaml_signal_strategy._submit_native_entry` (786) |
| SL/TP eval | Polled at 5m bar close, `low→high→close` heuristic | `on_bar` (517) → `_check_exit_at_price` (702) |
| Exit fill | Strategy submits `close_all_positions` (full) / reduce-only `market` (partial) | `_submit_native_exit` (888) |
| SL/TP levels | `OpenPosition.current_sl / tp1_price / tp2_price` | `exit_manager.py` |
| Trailing / context / max_hold | `ExitManager.check_exit` at bar close | `exit_manager.check_exit` (256) |
| Position lifecycle | `_current_position`, `_pending_native_exit`, cleared inline + `on_position_closed` | ADR-0008 |
| Diagnostic | `same_bar_sl_tp` counter (added this session) | `on_bar` exit loop |

The exits are **bar-granular**: the `SimulatedExchange` already fills the strategy's
*market* close intrabar, but the **decision of which level (SL or TP) to honor** is
made by the strategy at bar close using `bar.low/high/close`, not by the exchange
against the tick stream.

## 2. Target architecture

On entry-fill confirmation, the strategy submits **native reduce-only protective
orders** and lets the `SimulatedExchange` trigger them against ticks:

```
entry MARKET fill (on_order_filled, entry leg)
   └─► submit protective bracket (reduce-only):
         • SL  = STOP_MARKET @ current_sl           (full open qty)
         • TP1 = LIMIT @ tp1_price                   (tp1_close_pct of qty)
         • TP2 = LIMIT @ tp2_price                   (remaining qty)   [if configured]
       linked by OCO contingency (SL ⟷ TP group)
SimulatedExchange matches SL/TP against the aggTrade tick stream intrabar,
in the true touch order  ──►  on_order_filled (exit leg) / on_position_closed
```

Price-level exits (SL, TP1, TP2, trailing) become **exchange-owned**. Condition
exits (`context_invalidation`, `max_hold_time`) stay **strategy-owned** because
they are not price levels — they are evaluated on bar/context close and submit a
market close that the exchange fills.

## 3. Requirements & scenarios

### R1 — Intrabar SL/TP resolution by tick order (PRIMARY)
The exchange MUST decide SL vs TP by which price the tick stream touched first.

- **R1.1** GIVEN a LONG with SL and TP both inside a 5m bar's `[low, high]`,
  WHEN ticks touch **TP before SL**, THEN the position exits at **TP**
  (today's heuristic exits at SL — `low` first).
- **R1.2** Symmetric: ticks touch **SL before TP** → exit at **SL**.
- **R1.3** SHORT positions: same, with the asymmetry removed (no fixed priority).

### R2 — Partial TP1 then remainder
- **R2.1** WHEN TP1 (a LIMIT for `tp1_close_pct` of qty) fills, THEN the SL order
  qty is **reduced to the surviving qty** and TP2 (if any) remains active.
- **R2.2** The CLOSED partial leg and the surviving OPEN leg are recorded exactly
  as today (`is_partial` flag, split trade rows) — ledger semantics unchanged.
- **R2.3** WHEN the remainder later hits SL or TP2, THEN the position fully closes
  and `_current_position` is cleared on `on_position_closed`.

### R3 — Trailing stop as native order modification
- **R3.1** On each 5m bar close, the trailing logic (`breakeven` / `percentage` /
  `structure`) recomputes the stop level exactly as today, then **modifies the
  native STOP_MARKET order** to the new level instead of polling a price.
- **R3.2** Trailing only ever moves the stop in the favorable direction (existing
  invariant preserved). Cadence is **bar close** for v1 (per-tick trailing is a
  documented non-goal).

### R4 — Condition exits stay strategy-driven
- **R4.1** `context_invalidation` (4H macro) → on bar/context close, if invalid,
  strategy cancels protective orders and submits a market close.
- **R4.2** `max_hold_time` → on bar close, if elapsed, strategy cancels protective
  orders and submits a market close.
- **R4.3** These remain the macro safety net; they never depend on bar wicks.

### R5 — OCO / cleanup
- **R5.1** WHEN SL fills, THEN TP1/TP2 are cancelled (and vice versa) — no orphan
  working orders survive a closed position.
- **R5.2** WHEN a condition exit (R4) fires, THEN all protective orders are
  cancelled before/with the market close.
- **R5.3** Rejected/denied protective orders follow the existing bounded-retry
  path (`_handle_exit_rejection`); a position is never left unprotected silently
  (CRITICAL log if it cannot be protected).

### R6 — Lifecycle / ADR-0008
- **R6.1** `on_bar` MUST NOT poll SL/TP price levels anymore (the exchange owns
  them). It only: evaluates entries, recomputes trailing (R3), checks condition
  exits (R4). This **removes** the bar-close price-poll that motivated ADR-0008.
- **R6.2** `_current_position` is cleared authoritatively in `on_position_closed`
  (full close). The entry gate (`_evaluate`) MUST treat a position with live
  protective orders OR a pending close as blocked (no same-bar re-entry into a
  still-protected position).

### R7 — Determinism & fidelity (INVIOLABLE)
- **R7.1** Two identical runs MUST produce bit-identical metrics
  (`test_backtest_determinism` family). All triggers sim-time based.
- **R7.2** No `if backtest_mode` branch in exit logic; the bracket path is the
  same object code the paper/testnet/real `TradingNode` will submit.

### R8 — Fees
- **R8.1** Fee accounting MUST use the **actual maker/taker side** of each native
  fill from Nautilus commission events (a resting TP LIMIT may fill maker; an SL
  STOP_MARKET fills taker). This is a one-time, *more faithful* fee shift for all
  native runs — documented, not hidden.

### R9 — Cribado isolation (NON-GOAL, hard guarantee)
- **R9.1** No change to `nautilus_cache_evaluator`, `bar_snapshot_actor`,
  `build_cache_nautilus`, or any cache snapshot field. `code_hash` of the cache
  pipeline MUST NOT change. No rebuild required.

## 4. Hard parts / decisions

| # | Decision | Choice (v1) | Rationale |
|---|---|---|---|
| D1 | Atomic `order_factory.bracket()` vs post-fill submission | **Post-fill** submission of SL/TP after the entry fill confirms qty | Sizing/qty known at fill; partial-TP1 + trailing need strategy control; avoids bracket rigidity |
| D2 | TP order type | **LIMIT** reduce-only (not post-only) | A marketable TP should still fill; post-only could reject and miss the exit |
| D3 | Trailing cadence | **Bar close** modify | Matches current trailing recompute; per-tick is a non-goal |
| D4 | OCO with partial TP1 | Native OCO for SL⟷TP2; **manual SL qty reduce on TP1 fill** | Nautilus OCO assumes equal qty; partial needs explicit reduce |
| D5 | Rollout | **Opt-in flag** `--native-bracket-exits` (default off), flip default after gates | Mirrors the latency opt-in; protects golden/determinism during bring-up |
| D6 | Parity vs compat | Under bracket mode, native-vs-compat exit-outcome divergence is **expected/informational** | Different exit-decision models by design; native validated vs paper/testnet, not compat |

## 5. Rollout plan

1. Land behind `--native-bracket-exits` (off by default). Existing behavior and all
   golden/determinism/parity tests unchanged when off.
2. Run the fidelity regression + determinism + a real multi-day replay comparing
   off vs on; quantify PnL/win-rate delta and `same_bar_sl_tp` resolution.
3. Once green and reviewed, flip `nautilus_trade_fill` default to bracket exits;
   keep `--legacy-bar-exits` as an escape hatch for one release.
4. Update `NAUTILUS_STATUS.md` (exit-fidelity debt closed) and
   `NAUTILUS_BACKTESTER_USAGE.md` (new flag + fee-model note).

## 6. Test plan (fidelity oracle first)

- **T1 (oracle)** Synthetic day, one bar with SL & TP both reachable; craft tick
  order TP-before-SL → assert exit at TP; reverse tick order → assert exit at SL.
  This is the regression that *proves* the heuristic is gone. (pure-ish, real
  `BacktestEngine` like `test_native_exit_timing_probe`.)
- **T2** Partial TP1 → SL-qty-reduce → remainder hits TP2/SL; assert split legs +
  final close + `_current_position is None`.
- **T3** Trailing modify: stop moves favorably across bars; assert native order
  modified, never adverse.
- **T4** OCO cleanup: SL fill cancels TP (and reverse); no orphan working orders.
- **T5** Condition exits (context_invalidation, max_hold) cancel protective orders
  then market-close.
- **T6** Determinism: two identical bracket-mode runs → identical metrics hash.
- **T7** Cribado isolation: cache `code_hash` unchanged; a cache build + eval is
  byte-identical to pre-change.
- **T8** Off-by-default: with flag off, full metrics/trades are byte-identical to
  current `nautilus_trade_fill`.

## 7. Risks

- **OCO + partial-TP1 coordination** is the highest-complexity area (D4) — most
  likely source of orphan orders or double-close; covered by T2/T4.
- **Fee-model shift** (R8) changes historical native PnL one-time; communicate as
  a fidelity improvement, not a regression.
- **Wider native-vs-compat divergence** under bracket mode — managed by treating
  it as informational (D6); the count-based win_rate parity gate already absorbs
  marginal flips.
- **Reduce-only qty rounding / rejection** at small sizes — reuse existing
  `_safe_native_quantity` guards and bounded-retry.

## 8. Open questions (for review before tasks)

1. Trailing cadence: confirm **bar-close** is acceptable for v1 (vs per-tick).
2. TP as plain LIMIT (D2) vs post-only maker — accept occasional taker TP?
3. Default-flip criteria: what PnL/win-rate delta vs legacy is "expected" vs
   "needs investigation" before flipping the default?

## 9. Phase 1 oracle findings (BLOCKING — surfaced before implementation)

The fidelity oracle (`test_native_bracket_exits.py`) proved part of the contract
and uncovered a blocker that **re-opens the SL leg design**:

- **F1 (proven):** native **TP LIMIT** fills by tick order from `TradeTick`s — the
  "tick order decides" contract holds for the take-profit side. ✅
- **F2 (BLOCKER):** native **SL `STOP_MARKET` does NOT trigger from `TradeTick`s**
  with any venue config tried (`trigger_type=LAST_PRICE`, `reject_stop_orders=False`,
  `bar_execution=False`). The simulated venue evaluates stop triggers against
  book/quote state, which trade-only aggTrade data never populates. **This breaks
  the assumption behind the SL leg.** Resolution options to evaluate FIRST:
    - **(a)** Feed the `SimulatedExchange` **synthetic `QuoteTick`s derived from
      trades** (e.g. last trade as bid=ask) so stop triggers fire — keeps SL native
      and fully intrabar, but adds a data-shaping step to the replay venue.
    - **(b)** Keep **SL as a per-tick strategy-monitored** market close (check
      `current_sl` in `on_trade_tick`) while **TP stays a native LIMIT**. Hybrid:
      TP gets true intrabar-limit fidelity; SL gets tick-granular (not bar) but
      still strategy-submitted. Simpler, no venue data-shaping, partially closes
      the gap.
    - **(c)** Use `LIMIT`/`MARKET_IF_TOUCHED` constructions that DO fill from
      trades for the stop — needs verification.
  **Decision required before Phase 2 brackets.** Recommendation: prototype (a)
  first (most faithful); fall back to (b) if quote-shaping proves fragile.
- **F3 (test infra):** multiple `BacktestEngine`s in one process panic the Rust
  logger; bracket tests must isolate engines (one per process/subprocess).
