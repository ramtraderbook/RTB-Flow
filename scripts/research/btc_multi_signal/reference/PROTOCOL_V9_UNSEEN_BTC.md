# V9: exam on BTC years this model has never seen (2018-2019). Fixed before downloading or computing.
Owner request, verbatim: «solo BTC!!! busca algo mas en lo que pidamos mejorar nuestro modelo».

Why: V6-V8 exhausted 2021-2026. New evidence must come from other BTC data. Binance spot BTCUSDT trades exist from 2017-08-17; the perpetual did not exist on Binance until late 2019. Only daily Donchian studies of this repository used 2017-2019 prices; no order-flow feature or model of this line did.

Data: Binance Data Vision spot aggTrades BTCUSDT 2017-08-17..2019-12-31, checksum verified, turned into the same inputs as hourly.npz (1-minute footprint in $10 buckets, taker buy and sell by the same USD sizes, prior day and week value areas, hourly close, high, low, open at minute 5). Missing exchange minutes stay missing or are carried as in data.py; every outage over 1 h is listed.

Model that can be examined: the 88-feature order-flow and price set (`flow` in model.py). DOM, funding, OI and ratios do not exist for those years, so this examines the core of v1, not all of it. Same targets, ridge and trees with 5 seeds, scaling, percentile, 12-rule position, 20% volatility sizing, 5-minute delay. Cost 6.5 bps per unit, no funding (spot); shorts are assumed possible, so this measures the signal, not a tradable spot strategy.

Two ways of training, both reported:
- BACKCAST (primary): trained once on the perpetual, 2020-01..2023-12, never on 2024-2026, and applied unchanged to spot 2018-02-01..2019-12-28. It uses the future to judge the past, which is no leak for this question (does the relation learned later also hold earlier?), but it is not a tradable simulation.
- WALK-FORWARD (secondary): monthly retraining on spot only, past only, 73 h purge, tested 2018-07-01..2019-12-28. Little training data; expected to be weaker.

Exam 1, the core model, on BACKCAST:
- M1 net annual return > 0 and Sharpe >= 0.5.
- M2 circular-shift timing test of the position (5,000 draws, >= 30 days): one-sided p <= 0.10.
- M3 rank correlation between score and the next 72 h return positive in 2018 and in 2019.
Verdict: GENERALIZES = 3 of 3; PARTLY = 2; FAILS = 0 or 1.

Exam 2, flow response (the 12 F2 features exactly as in V7, added to the 88), a real confirmation because the period is unseen:
- F1 BACKCAST Sharpe above the same model without F2.
- F2 that gain beats 200 circular time shifts of the 12 columns (>= 30 days, shifted separately inside the training period and inside the exam period), p <= 0.05, 1 seed for real and fakes.
- F3 maximum drawdown not larger than without F2.
- F4 the Sharpe gain is also positive in WALK-FORWARD.
Verdict: CONFIRMED = 4 of 4; MIXED = F1 and F2 pass; NOT CONFIRMED otherwise. CONFIRMED makes F2 a v2 candidate, pending independent verification and the owner's approval.

Descriptive, never used to choose: result by year and by market state, buying and holding BTC, no-cost result, flow versus price feature groups, 13 bps cost.
One run. No tuning. v1 stays frozen whatever happens; a FAILS on exam 1 must be reported to the owner as evidence against v1.
