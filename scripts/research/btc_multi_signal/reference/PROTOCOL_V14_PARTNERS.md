# V14: partner strategies for btc_multi_signal, aimed at stagnation. Fixed before computing.
Owner request, verbatim: «realiza la última revisión, algún indicador alguna lógica, alguna herramienta debemos tener y nos permita aumentar la rentabilidad y bajar los tiempos de estancamiento [...] realiza una investigación profunda [...] 535 días de estancamiento es bastante [...] con qué podríamos complementar? [...] investigación profunda e inteligente no pruebas al [azar]».

Relation to V13: V13 closed the search for ADDITIONS INSIDE v1 and stays closed. This study does not touch v1. It asks a different question the owner has explicitly asked for: which SEPARATE source of return, run beside v1, shortens stagnation. v1 makes few large bets of one kind; only a different kind of bet can fill its flat stretches.

Partners, exactly six, each with one fixed form taken from published work or from this line's findings, no parameter search:
- P1 TREND ENSEMBLE (Zarattini, Pagani, Barbon 2025, SSRN 5209907): the nine Donchian lookbacks and mid-channel trailing exit as published, averaged; daily bars; long only as in the paper; size min(1, 20%/30-day volatility); rebalance threshold 20% as published. Source to be read before coding; deviations declared.
- P2 FAST MODEL: v1's own inputs (101, no DOM on 2021-2023; 132 on 2024-2026), same learners and seeds, targets of 1, 2 and 4 hours, purge 5 h, decided every hour with the same percentile and 12 rules, percentile window 180 days of hourly scores, forced exit after 24 hours without a new entry signal.
- P3 REVERSAL (De Nicola 2021: negative 1 to 4 hour autocorrelation, stronger after large moves): when the last 4-hour return exceeds 2 of its 30-day standard deviations, take the opposite side for 4 hours; checked hourly, one position at a time.
- P4 NIGHT WINDOW (published 21:00-23:00 UTC effect, sample ending 2022-02): long from 21:00 to 23:00 UTC every day.
- P5 SIDEWAYS SPECIALIST: v1's inputs, 8-hour target, trained only on hours when 10-day trend efficiency was in the bottom third of its previous 180 days, and allowed to trade only in such hours; same percentile and rules.
- P6 FUNDING CARRY on idle capital: long spot and short perpetual in equal size, always on, 40% of capital; it receives funding and bears basis moves.
Costs: 6.5 bps per unit for every perpetual trade plus funding; also reported at 4 bps for maker entries. P6: 0.30% of size for the round trip of both legs, spread as an entry and an exit.

Step 1, each partner alone, on 2021-01-01..2024-01-01 and, where data exist, on 2018-02..2019-12 spot (P1, P3, P4 directly; P2 and P5 trained once on 2020-2023 as in V9). Eligible: net Sharpe >= 0.5 on 2021-2023, net return >= 0 on 2018-2019, and daily correlation with v1's daily result <= 0.3 on 2021-2023. P6 eligible: net positive every year 2021-2023.
Portfolio rule, fixed: v1 at full size plus every eligible directional partner, each scaled so that its trailing 90-day volatility is half of v1's trailing 90-day volatility (scale between 0 and 2, past data only); total net exposure capped at 100%; P6 added on top if eligible with its margin check: at every hour, spot value plus margin for all perpetual positions must fit in capital with a 20% buffer, otherwise P6 is reduced.
None eligible: NO PARTNER FOUND, the rest is descriptive.

Step 2, once, on 2024-01-01..2026-12-15, v1 alone versus the portfolio:
- G1 annual return not lower. G2 Sharpe at least 0.15 higher. G3 longest stagnation at least 25% shorter. G4 maximum drawdown not larger.
- G5 not luck: 2,000 joint circular shifts (>= 30 days) of the directional partners' positions, p of the portfolio Sharpe <= 0.05. If P6 is the only partner, G5 is instead: positive carry in each year.
- G6 better Sharpe than v1 in each half (2024-01..2025-06, 2025-07..2026-12). G7 with double cost on partner trades the Sharpe is still above v1's.
Verdict: IMPROVES = all seven; PROMISING = G2, G3 and G5; otherwise NOT CONFIRMED.
Known before: a half-and-half mix with a plain 336 h trend was seen in V13 (Sharpe 1.60 and stagnation 441 days on 2024-2026, worse than v1 on 2021-2023), and a rough estimate of P6 (about +3 points a year on 2024-2026 at 50%, falling to about 1.6 in 2026, stagnation unchanged). So P1 and P6 are not blind ideas. 2024-2026 has been seen many times.
Descriptive, never used to choose: every partner and every pair on all periods; average time under water; stagnation of the portfolio at the volatility of v1. One run, no tuning. A pass needs independent verification and then new data; nothing is adopted automatically.
