# V7: add reasoned information to btc_multi_signal. Fixed before computing.
Owner request, verbatim: «Quiero que sigas probando arreglos a lo que ya tenemos [...] agrégale algo más [...] Tenemos tantos indicadores tantas teorías. Mira qué es lo que hace toda esta lógica que tú estás implementando y lo que se relacione. [...] no cojas al azar y pongas cualquier indicador [...] utiliza un poquito de lógica si tienes que investigar, pues investiga y intentemos mejorar un poco más.»

Diagnosis (results/multi_signal/improve/attr.py, ridge 72 h, rank correlation of each feature group's contribution with the next 72 h): delta/footprint is the heaviest group and was +0.063 (2021-23), +0.095 (2024-01..2025-03), -0.106 (2025-04..2026-07), +0.023 after; DOM stayed positive in every period. So in the losing stretch perpetual aggression pointed the wrong way: it was absorbed or came from leverage. The model has no feature that can tell real aggression from absorbed aggression. This was seen on 2024-2026, which is therefore contaminated for the hypothesis; none of the features below has been computed or tested with this model on any period.

Families (theory first). Hourly, known at the hour close, each input standardized by its trailing 60 days and clipped at +/-4 like the rest (Z), unless a ratio is stated as already bounded. Missing values stay missing.
- F1 SPOT VERSUS PERPETUAL (is there real money behind the move, or leverage?). Binance spot BTCUSDT 1h klines and premium index 1h. Spot delta ratio over 4, 24, 72, 168 h; perpetual minus spot delta ratio over the same windows; spot share of total volume over 24 and 168 h; mean premium over 4, 24, 168 h; change of the 24 h mean premium over 24 h. 14 features.
- F2 FLOW RESPONSE (is price obeying the aggression?). Slope of hourly return on hourly delta ratio over 168 and 720 h; AGREE = correlation over 30 days between the 24 h delta ratio and the return of the following 24 h, completed pairs only, not standardized; products of AGREE with d_all24, d_all72, d_all168, d_big24, d_big72, absorb72; products of Z(168 h slope) with d_all24, d_all72, d_all168. 12 features.
- F3 TRAPPED TRADERS (who is losing and may be forced out?). From the 1-minute footprint: distance from price to the average price of aggressive buys, and of aggressive sells, over 24, 72, 168 h, divided by daily volatility and clipped at +/-6; share of aggressive buy volume done above the current price, and of aggressive sell volume done below it, and buy share minus sell share, over the same windows (bounded, centred at their trailing 60-day mean). 15 features.

Model, targets, hyperparameters, monthly retraining, purge, 5 tree seeds, averaging, 12-rule position, 5-minute delay, 6.5 bps plus funding: unchanged.

Step 1, choose on 2021-01-01..2024-01-01 only. Base A = the 101-feature `base` set (no DOM), rebuilt with 5 seeds. Each family is added alone. A family PASSES if all hold: Sharpe at least 0.05 above base; month-block bootstrap one-sided p of the daily net difference <= 0.20; annual return above base in at least 2 of 3 years. The final model adds ALL families that pass, and nothing else. If more than one passes, the combination must also be at least 0.05 above base on A. If none passes: NO IMPROVEMENT, step 2 is not run except as descriptive.
Step 2, once, on 2024-01-01..2026-12-15. Base B = frozen base_dom. Candidate = base_dom + the passing families.
- C1 Sharpe at least 0.10 above base and annual return not lower.
- C2 net 2025-04-01..2026-07-31 no worse than -4.4%/yr.
- C3 maximum drawdown not larger than base.
- C4 the added families beat 40 circular time shifts of themselves (>= 30 days, moved together, one tree seed for real and fakes): one-sided p of the Sharpe <= 0.10.
- C5 without its best 5 episodes the annual return is above base's 3.38%.
Verdict: IMPROVES = all five. PROMISING = C1, C4 and one more. Otherwise NOT CONFIRMED. In no case is the frozen v1 replaced without independent verification and the owner's approval.

Descriptive, never used to choose: every family on both windows; group contributions per period as in attr.py for the candidate; correlation of its profit with the base.
Count of ideas so far on these years, for honesty: V1, V2, V3 (DOM), the 12-rule average, six V6 overlays, and these three.
One run. No tuning afterwards. Known data caveat: Binance spot BTCUSDT had zero fees from 2022-07 to 2023-03, which inflated spot volume; it is kept and declared.
