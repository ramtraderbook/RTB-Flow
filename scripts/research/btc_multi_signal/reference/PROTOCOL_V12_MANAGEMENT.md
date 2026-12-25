# V12: manage the open trade better. Fixed before computing.
Owner request, verbatim: «podemos replicar la decisión que se tomó en estas operaciones para que sea más repetitivo y aumentar la rentabilidad del modelo».

Known before (results/multi_signal/report/big.py, all three periods): the ten best trades supply more than all of the profit; nothing known at entry separates big winners from the rest (score, size, volatility, trend, delta: rank correlation with the result between -0.08 and 0.13). After entry they differ: median worst adverse move -0.9% for big winners, -2.7% for losers. That is hindsight and motivates these rules; no rule below was computed.

Position = frozen 12-rule average of v1. A trade = consecutive decisions with the same sign. d = daily volatility at the trade's entry (30-day hourly volatility times the square root of 24). move = return from the entry fill to the current decision close, in the trade's direction. Rules are checked only at the 4-hour decisions, executed 5 minutes later, never above 100% exposure, cost charged on every extra change. After an early exit the trade stays closed until the frozen position changes sign or passes through zero.
- R1 exit when move <= -1.0 d. R2 exit when move <= -2.0 d.
- R3 grow: 1.5 times the frozen size while the best move so far is >= 2 d.
- R4 protect: once the best move is >= 3 d, exit when half of it is given back.
- R5 prove first: half size until the best move is >= 1 d, then 1.5 times.
- R6 R1 and R3 together.
IN SAMPLE: 2018-02..2019-12 (spot, core model trained on 2020-2023) and 2021-2023 (perpetual, no DOM). Eligible: Sharpe not lower than the frozen model in each of the two, and annual return divided by maximum drawdown higher in each. Choose the highest mean Sharpe gain. None: NO IMPROVEMENT, the rest is descriptive.
OUT OF SAMPLE: 2024-01-01..2026-12-15, full v1, once:
- G1 Sharpe above frozen and annual return at least 95% of it. G2 drawdown at least 10% smaller. G3 net 2025-05-02..2026-11-18 above frozen.
- G4 beats 1,000 placebos that apply the same size multipliers shifted in time (>= 30 days), p of the Sharpe <= 0.10. G5 at least 3 of 4 neighbours (each threshold 25% and 50% smaller and larger, all thresholds of the rule scaled together) improve both Sharpe and drawdown.
Verdict: IMPROVES = all five; PROMISING = G1, G2 and G4; otherwise NOT CONFIRMED. One run, no tuning, v1 stays frozen; a pass needs independent verification.
