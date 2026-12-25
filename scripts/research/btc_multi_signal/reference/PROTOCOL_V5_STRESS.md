# V5: stress test of the frozen btc_multi_signal v1. Fixed before computing.
Owner request, verbatim: «primero probemos verifiquemos que la idea funciona» and «si» to the proposed stress test (enter late, pay more commission, remove the best trades, change the settings a little, separate up/down/sideways markets, compare with just buying BTC).

Object: FROZEN_SPEC.md, unchanged. Reference window 2024-01-01..2026-12-15, decisions every 4 h, 6.5 bps per unit plus funding, simple (non-compounded) annualization as in evalu.py. First reproduce +19.3%/yr, Sharpe 1.32, drawdown 26.3%, years 28/1/29 (tolerance 0.1); otherwise stop.
Known before this test: the 2024-2026 years were used in development; the single-threshold version makes 96% of its profit in its best 10 of 151 trades; cost 10 bps and 2x leverage were printed before by v4avg.py. This test can lower confidence; it cannot prove the edge.

Gates (all on the 12-rule average position, base_dom):
- G1 LATE ENTRY. Same decisions executed 1 h later and 4 h later than the frozen 5 minutes. Pass: 1 h late keeps >= 70% of the annual return, and 4 h late is > 0.
- G2 COST. 13 bps per unit (double) plus funding. Pass: annual >= 8% and Sharpe >= 0.5.
- G3 CONCENTRATION. Episode = consecutive decisions with the same sign of the average position. Pass: annual return stays > 0 after setting to zero the net result of the 5 best episodes, and separately of the best calendar quarter.
- G4 NEARBY SETTINGS. Ten retrained variants, one change each, 5 seeds, everything else frozen: feature standardization window 45 d and 90 d; ridge alpha 2,000 and 12,500; trees depth 3 (7 leaves) and depth 5 (20 leaves); train on the last 24 months only; decision percentile window 120 d and 240 d (no retraining); targets 12/36/96 h (purge 97 h). Pass: at least 8 of 10 have Sharpe >= 0.5 and the median Sharpe is >= 0.8.
- G5 MARKET STATE. State at each decision from the BTC return of the previous 60 days, known at that time: up > +15%, down < -15%, sideways otherwise. Pass: positive net annualized result in at least 2 of 3 states and no state worse than -10% annualized while in it.
- G6 VERSUS HOLDING BTC. Long 1x BTC, funding paid, one entry cost, same window. Pass: Sharpe above BTC's, and alpha of the strategy's daily net return regressed on BTC's daily return with one-sided Newey-West (10 lags) t >= 1.65.

Verdict: HOLDS = 6 of 6. MIXED = 5 of 6 (paper is reasonable; the failed point is stated). FAILS = 4 or fewer.
Descriptive only, never used to choose: remove best 10 episodes; remove best and worst 5 together; long side and short side alone; volatility-matched BTC; stationary block bootstrap (20-day mean block, 10,000 draws) for the distribution of one-year results and drawdowns; the no-DOM version through G1-G3; the no-DOM model on 2021-2023 with the same trading rule.
One run. No change to the frozen model whatever the result. An independent verifier recomputes the gates.
