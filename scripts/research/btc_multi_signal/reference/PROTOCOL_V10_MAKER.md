# V10: can btc_multi_signal pay less to trade? Fixed before computing.
Owner request, verbatim: «solo BTC!!! busca algo mas en lo que pidamos mejorar nuestro modelo».

Why: V6 showed that about half of the loss in the worst stretch was trading cost, and that lower cost helps in every period. Execution does not try to predict better; it can be measured. Danger: a resting order fills more often when the price is about to move against it, and misses the trades that run away. That is what this study measures.

Orders: every change of the frozen 12-rule average position, on base A (no-DOM, 2021-01-01..2024-01-01) and base B (frozen base_dom, 2024-01-01..2026-12-15). Reference: the frozen execution, taker at the open of minute 5 after the decision, 6.5 bps per unit (5.0 fee plus 1.5 slippage).
Data: USDT-M perpetual 1-minute klines.

Maker rule: at minute 5 post a post-only limit at the minute-5 open. It fills only from minute 5 on, when a later traded price goes through the limit by at least 0.5 bps (minute low for buys, minute high for sells); a touch is not a fill. The fill price is the limit. Fee 2.0 bps, no slippage. If unfilled at the deadline, taker at the open of the deadline minute with 6.5 bps. All minutes of the fill rule are strictly inside [5, deadline). No order survives the next decision. Partial fills are not modelled: a fill is complete. Funding uses the real fill minute.
Policies, exactly four:
- P1 deadline 15 minutes after posting. P2 60 minutes. P3 until minute 5 of the next decision, 240 minutes (an unfilled change then becomes part of the next decision's order, never both).
- P4 re-posts at the current minute open every 15 minutes, up to 60 minutes, then taker.
Net cost of a change = fee, plus slippage if taker, plus the signed difference between its fill price and the reference minute-5 open, in bps. Saving = 6.5 minus net cost, averaged with weight |change|.

Step 1, choose on A: eligible if the saving is > 0 and strategy annual return and Sharpe are not below the frozen execution. Choose the highest weighted saving. None eligible: NO IMPROVEMENT, B is descriptive.
Step 2, on B once:
- E1 weighted saving >= 1.0 bps per unit.
- E2 month-block bootstrap one-sided p of saving <= 0 is <= 0.05.
- E3 strategy annual return and Sharpe above the frozen execution, drawdown not more than 1 point larger.
- E4 saving positive in each of 2024, 2025, 2026.
- E5 stress: saving still > 0 when the price must go through by 2 bps.
Verdict: IMPROVES = all five. PROMISING = E1, E3 and E5. Otherwise NOT CONFIRMED.
Descriptive, never used to choose: four policies on both windows, fill rate, saving of filled and of unfilled orders separately (adverse selection and runaway cost), by size of change, entries versus exits, maker fee 0 and 2.
One run, no tuning. Klines cannot show queue position; only paper or testnet orders can, so IMPROVES means worth measuring live, not proven. The signal is unchanged.
