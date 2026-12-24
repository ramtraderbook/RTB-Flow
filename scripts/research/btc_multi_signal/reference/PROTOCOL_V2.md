# V2 execution of the same predictions (fixed before computing)
Same 12 walk-forward predictions, same average signal. Only trading changes; motivated by V1 findings, so it is NOT independent evidence.
- Extremes: percentile of the signal in its own previous 180 days (current excluded). >= 0.90 enter LONG, <= 0.10 enter SHORT; close when the percentile crosses 0.50 against the position; an opposite extreme flips.
- Size: min(1, 20% / annualized volatility of the last 30 days), set at entry and kept until exit.
- Costs 6.5 bps per unit; also 4 and 2.
- Useful only if, versus V1: higher net Sharpe, drawdown under 35%, >= 5 of 6 years positive, 2024-26 positive. Otherwise the improvement is rejected.
