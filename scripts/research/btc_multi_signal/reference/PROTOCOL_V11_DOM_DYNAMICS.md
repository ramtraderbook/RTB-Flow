# V11: does the behaviour of the order book add to btc_multi_signal? Fixed before computing.
Owner request, verbatim: «me gustaria que pruebes para ver si podemos aumentar la rentabilidad [...] Se podría medir si las órdenes aguantan cuando las atacan, si se retiran antes del golpe y cuánto tardan en volver.» and «podemos utilizar algunos años para hacer in sample y otros para hacer out sample».

Data: Binance bookDepth BTCUSDT (about every 30 s, cumulative depth within 1% per side, 2023-01-01..2026-12-18) and taker flow per minute from the local footprint. v1 uses hourly averages of this depth only.
Building block: 5-minute bins. net = taker buy minus taker sell. A bin is an ATTACK on asks if net > 0, on bids if net < 0, and |net| is above the 75th percentile of the previous 24 h of bins. depth(side) = 1% depth of that side, last snapshot of the bin.
Measures per attacked side, each summarized as the mean over attack bins inside the trailing 4, 24 and 72 h, and used only as bid value minus ask value, standardized by its trailing 60 days, clipped at +/-4:
- HOLD: log change of the attacked side's depth during the attack bin.
- PULL: log change of the attacked side's depth over the 10 minutes before the attack bin.
- RECOVER: log change of the attacked side's depth from the end of the attack bin to 30 minutes later; used only once those 30 minutes have passed.
- FLICKER (all bins, no attack needed): standard deviation of the 30-second log changes of depth.
- PERSIST (not per side): share of snapshots whose 1% imbalance has the sign of the window's mean imbalance, times that sign.
15 columns. Stale book (depth unchanged for 10 minutes or more) counts as missing.

Candidates, two only: C1 all 15 columns; C2 only HOLD, PULL, RECOVER (9 columns). Added to the 132 inputs of v1; targets, models, 5 seeds, monthly past-only retraining, purge, 12-rule position, 5-minute delay, 6.5 bps plus funding unchanged.
IN SAMPLE 2024-01-01..2025-06-30: eligible if Sharpe is at least 0.05 above v1 and annual return not lower; choose the higher Sharpe. None: NO IMPROVEMENT, the rest is descriptive.
OUT OF SAMPLE 2025-07-01..2026-12-15, once:
- G1 Sharpe at least 0.10 above v1 and annual return not lower.
- G2 maximum drawdown not larger.
- G3 beats 100 circular time shifts (>= 30 days) of the added columns, one seed for real and fakes, p of the Sharpe <= 0.05.
- G4 still better than v1 without the 5 best episodes of each.
- G5 inputs 1 h stale keep a positive gain.
Verdict: IMPROVES = all five; PROMISING = G1, G3 and one more; otherwise NOT CONFIRMED.
Honesty: both periods were seen by earlier studies of this line; these 15 columns were never computed. This is idea number 11 on these years. One run, no tuning, v1 stays frozen; a pass needs independent verification.
