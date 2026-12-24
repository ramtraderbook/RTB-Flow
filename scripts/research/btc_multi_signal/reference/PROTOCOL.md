# Multi-signal walk-forward on BTCUSDT (order flow, footprint, volume profile, positioning)

Fixed before computing any result.

- M1 Idea: no single tool showed an edge. Test whether ALL of them combined do, with a model that only learns from the past.
- M2 Data, hourly, 2020-01-01..2026-12-15: 1m klines; rebuilt footprint (delta, delta by trade size, aggression at the extremes of the hour, volume by price); prior day and week VAL/VAH/VPOC; funding; open interest and long/short ratios from 2020-09 (missing allowed).
- M3 Features at each hour close, windows 1, 4, 12, 24, 72, 168 h: return, delta ratio (all, large >=100k USD, >=1M, small <10k, large minus small), return not explained by delta (absorption), aggression at lows and highs, volume, large-trade share, realized volatility, position in range; distance to value-area levels; funding, OI change, ratios; hour and weekday. Every feature is standardized with its own trailing 60 days and clipped at +/-4. Metrics rows are lagged at least 10 minutes.
- M4 Targets: forward return over 8, 24 and 72 h from the open 5 minutes after the decision, divided by trailing volatility.
- M5 Models: ridge and shallow gradient-boosted trees, with fixed hyperparameters chosen by convention, not by search. Two feature sets: order flow and price only; plus positioning. 3 targets x 2 models x 2 sets = 12 models.
- M6 Walk-forward: retrain on the first day of each month with all earlier data, leaving a gap of 72 h plus 1 h before the test month. First test month 2021-01. Every prediction is out of sample.
- M7 PRIMARY strategy, one only: average of the 12 predictions, each divided by its own trailing 60-day standard deviation of predictions; position = clip(average / 1.0, -1, 1), decided every 4 h, changed only when it moves by more than 0.25; entry 5 minutes later; cost 6.5 bps per unit of change plus funding.
- M8 Pass, all required, on 2021-01..2026-12-15 net: annualized return > 0; circular-shift p <= 0.01 (5,000 draws, >= 30 days); positive in >= 5 of 6 years; positive in 2024-01..2026-12-15 as a whole; positive without its best calendar quarter.
- M9 Pipeline checks: the same pipeline with targets shuffled in 30-day blocks must give no edge; adding a feature that leaks the future must be exploited (proves the pipeline can learn).
- M10 The 12 single models, the two families and cost at 2 and 10 bps per unit are descriptive. They are never selected.
- M11 The years were seen by earlier studies, but the walk-forward never trains on the future. A pass still needs independent verification before being called a strategy.
