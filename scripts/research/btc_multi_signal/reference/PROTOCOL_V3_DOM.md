# V3: does the order book (DOM) improve the model? Fixed before computing.
- Data: Binance bookDepth, BTCUSDT perp, about every 30 s, cumulative resting quantity within 1..5% of price on each side, 2023-01-01..2026-12-15. The 0.2% level appears only later and is not used.
- DOM features at each hour close, from snapshots stamped before it, standardized over their own trailing 60 days like the rest: bid/ask imbalance at 1, 2, 3 and 5% averaged over 1, 4, 24, 72 h; change of bid and of ask depth over 4 and 24 h; total depth; share of depth near the price (1% / 5%); aggressive net flow relative to the depth it hits (4, 24 h); imbalance minus price return and imbalance minus delta (24 h).
- Compared pair, same rows, months and code: BASE (all features of V1) and BASE+DOM. Models: ridge and boosted trees averaged over 5 seeds, targets 8/24/72 h, averaged as in V1. Also DOM alone, descriptive.
- Walk-forward monthly, test 2024-01..2026-12-15, trained only on the past. Trading rule V2 unchanged (extremes 0.90/0.10, exit 0.50, 20% volatility size), 6.5 bps per unit plus funding.
- DOM HELPS only if all hold: higher Sharpe than BASE in 2024-26 AND in 2025-26; month-block bootstrap one-sided p of the daily difference <= 0.10.
- Worth taking to Nautilus only if, in addition, BASE+DOM has circular-shift p <= 0.05 in 2024-26, all 3 years positive, and 2025-26 at least +8% a year.
- One run. No tuning afterwards.
