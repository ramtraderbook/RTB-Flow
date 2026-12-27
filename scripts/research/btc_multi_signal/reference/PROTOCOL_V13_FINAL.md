# V13: last sweep of what the program can add to btc_multi_signal. Fixed before computing.
Owner request, verbatim: «Estamos completamente seguros de que ya no podemos agregar nada más al modelo [...] cualquier indicador lógico [...] que nos permita mejorar esta rentabilidad disminuir este tiempo de estancamiento [...] Haz la última [...] evaluación más para ver si es que podemos hacerla pero no corrompas [...] lo que ya tenemos».

Basis: an inventory of the program's 27 canonical and 12 depth actors against the 132 model inputs. Families already covered or rejected are excluded; so are those without history (liquidations, raw order-book walls, layering, spoofing, flipping, refilling: recorded only since 2026-07) and intraday-only ones (trade speed, VPIN, 5-minute sweeps). What is left, plus two ideas from what this line learned (profit comes from moves of about 10 days; losses come in long flat stretches):

All features hourly, known at the hour close, own trailing 60-day standardization and clip +/-4 unless stated as a distance (divided by daily volatility, clipped +/-8) or bounded. d = 30-day hourly volatility times the square root of 24.
- A SLOW ANCHORS: distance from price to the volume-weighted average price of the last 7, 30 and 90 days; 24 h change of each average divided by d. 6 columns.
- B OLD LEVELS: distance to the previous calendar month's VAL, VAH and VPOC; distance to the nearest daily VPOC above and below that price has not traded since its day ended (last 90 days, missing if none); number of such levels above minus below within 5 d. 6 columns.
- C FALSE BREAKS: over the last 24, 72 and 168 h, number of hours in which price traded beyond the previous day's (and separately the previous week's) high and closed back inside, minus the same at the low. 6 columns.
- D PRICE VERSUS CUMULATIVE DELTA: position of price in its range of the last 7, 14 and 30 days minus the position of cumulative delta in its own range; bounded, not standardized. 3 columns.
- E FOOTPRINT STRUCTURE: stacked diagonal imbalance (three or more consecutive $10 buckets with one side at least 3 times the diagonal opposite, hourly bars), buy minus sell stacks over 4, 24, 72 h; hourly POC position in the hour's range averaged over 24 and 72 h; unfinished highs minus unfinished lows over 24 and 72 h. 7 columns.
- F MARKET REGIME: 14-day ADX on daily bars completed; trend efficiency over 10 and 30 days; volatility of 5 days over 30 days; daily RSI 14; share of the last 30 days spent inside the previous day's value area. 6 columns.
- G LONGER VIEW: no new inputs; targets of 168 and 336 h added to 8, 24 and 72 (purge 337 h for those two), five targets averaged.
- H EVERYTHING: A to F together.
- I TREND PARTNER: half v1, half a plain trend position (336 h return through the same percentile and 12 rules, same volatility sizing).

Unchanged: models, hyperparameters, 5 seeds, monthly past-only retraining, scaling, percentile, 12 rules, 5-minute delay, 6.5 bps plus funding.
Step 1, choose. Window A = 2021-2023, walk-forward, no DOM. Window S = 2018-02..2019-12 spot, trained once on 2020-2023 as in V9. Eligible: Sharpe gain >= 0.05 on A, >= 0 on S, longest stagnation (days) not longer on the sum of the two windows. Choose ONE: highest mean Sharpe gain. None: NO IMPROVEMENT, the rest is descriptive.
Step 2, once, on 2024-01-01..2026-12-15 against v1:
- G1 Sharpe at least 0.10 higher and annual return not lower. G2 drawdown not larger. G3 longest stagnation at least 10% shorter.
- G4 not luck: 100 circular time shifts (>= 30 days) of the added columns (for I, of the trend position; for G, of the predictions of the two long targets), one seed for real and fakes, p of the Sharpe <= 0.05.
- G5 better than v1 without the 5 best episodes of each.
- G6 better than v1 in each half (2024-01..2025-06 and 2025-07..2026-12).
Verdict: IMPROVES = all six; PROMISING = G1, G3 and G4; otherwise NOT CONFIRMED.
Nine candidates are tried here, after twelve earlier ideas; the single use of step 2 is what protects against picking luck, and 2024-2026 has been seen by earlier studies. After this run no further additions are searched on 2018-2026 history; new ideas wait for new data. v1 stays frozen; a pass needs independent verification and the owner's approval.
