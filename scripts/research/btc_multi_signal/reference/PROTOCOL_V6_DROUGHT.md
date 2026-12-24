# V6: can the frozen btc_multi_signal lose less in its bad stretches? Fixed before computing.
Owner request, verbatim: «vamos con: B. Mejorar las rachas malas. Buscar cómo perder menos en períodos como abril de 2025 a julio de 2026».

Known before (results/multi_signal/drought/diag.py, 2024-2026 only): in 2025-04..2026-07 the signal's rank correlation with the next 72 h was -0.002 (0.136 before, 0.176 after); net -8.8%/yr, of which -4.6 is trading cost; turnover 71 units/yr versus 41-45 in good stretches; losses concentrate when 10-day trend efficiency is low. Therefore 2024-2026 is contaminated for this question: it can reject an idea, not prove it. Not computed before: any of these overlays on 2021-2023.

Bases, unchanged: A = no-DOM model (`all_*` columns of pred_real.parquet), 2021-01-01..2024-01-01. B = frozen base_dom, 2024-01-01..2026-12-15. Same 12-rule average position, 4 h decisions, 5-minute delay, 6.5 bps per unit plus funding (overlay turnover is charged).

Overlays, exactly these six, no parameter search. Every input uses only data known at the decision.
- O1 QUIET-MARKET HALF SIZE. ER = |10-day log return| / sum of |hourly log returns| over 10 days. Half position when ER is in the bottom third of its own previous 180 days. Updated once a day at 00:00 UTC.
- O2 NO NEW ENTRIES IN QUIET MARKET. Same condition, tested for each of the 12 rules at the moment of a new entry; a blocked rule stays flat until its next decision where entry is allowed. Open positions untouched.
- O3 LESS TRADING. Traded position changes only when the frozen average position differs from it by more than 0.10, or when the frozen average is zero or has the opposite sign.
- O4 SKILL BRAKE. Half position while the Spearman correlation over the previous 90 days between score and the realized next-24 h return (only returns already completed) is <= 0. Updated daily.
- O5 LOSS BRAKE. Half position while the frozen, un-braked strategy's own net result is more than 10 points below its running peak. Uses results completed before the decision. The peak starts at the window start.
- O6 = O1 then O3.

Step 1, selection on A only. Eligible: Sharpe not lower than A's base AND maximum drawdown at least 15% smaller AND annual return at least 80% of base. Choose ONE: the highest Sharpe among eligible. If none is eligible, the verdict is NO IMPROVEMENT and B is reported as descriptive only.
Step 2, the chosen overlay on B, once. All required:
- D1 net 2025-04-01..2026-07-31 no worse than -4.4%/yr (half the loss).
- D2 whole window Sharpe above base and annual return at least 85% of base.
- D3 maximum drawdown at least 15% smaller.
- D4 beats luck: 2,000 circular shifts (>= 30 days) of the overlay's daily multiplier or block mask, same base; for O3, against bands applied with a random phase of skipped changes at matched turnover. One-sided p of the Sharpe <= 0.10.
- D5 neighbours of the chosen overlay (four, one change each: O1/O2 windows 7 and 14 days, cut at bottom quarter and bottom 40%; O3 bands 0.05, 0.075, 0.15, 0.20; O4 60 and 120 days, 12 h and 72 h returns; O5 7, 8, 12, 15 points; O6 the O1 neighbours): at least 3 of 4 improve both Sharpe and drawdown on B.
Verdict: IMPROVES = all five. OTHERWISE = NOT CONFIRMED, frozen model stays as is.

Descriptive, never used to choose: all six on both windows; result at matched volatility (separates real improvement from simply being smaller); cost at 2, 3.25 and 4.5 bps per unit for the frozen model, to size what maker execution could save, with no claim about fills.
One run. A pass goes to independent verification before any use.
