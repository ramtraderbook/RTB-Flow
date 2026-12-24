# BTC multi-signal frozen candidate (research only)

**NOT approved for paper or real money.** This is a research candidate with a historical
backtest check; it is not in the Signal Engine, any launcher, YAML directory, Lab, Generator
or bot, and it does not touch the Cribado cache.

## What the model is

BTCUSDT perpetual, hourly bars, monthly walk-forward retraining on the past only with a
73 h purge. Features come from 1 m klines, footprint by trade size, daily/weekly value
areas, funding, open interest and long/short ratios, all standardized on their own trailing
60 days. A ridge model and a shallow gradient-boosted tree model (mean of 5 seeds) predict
forward 8/24/72 h returns. Their standardized predictions are averaged into one signal.

The position is the mean of 12 fixed threshold rules (entry 0.80/0.85/0.90/0.95 x exit
0.40/0.50/0.60), each sized `min(1, 20% / 30-day volatility)` at its own entry. It is
decided every 4 h and executed 5 minutes later. Research costs are 6.5 bps per unit
(including 1 bp slippage) plus funding.

The frozen candidate `v1` (2026-12-24) adds 31 DOM features from Binance `bookDepth`
(1, 2, 3 and 5% levels; the 0.2% level is not used) to the base model, as fixed in
`scripts/research/btc_multi_signal/reference/FROZEN_SPEC.md`. Rules, features and
hyperparameters are frozen.

## How it was validated (and what is weak)

The research result on 2024-01..2026-12-15 was about +19.3%/year net, Sharpe 1.32 and 26.3%
maximum drawdown, with yearly returns roughly 28% / 1% / 29%. 2025 is near zero, so the
result is not stable across years. `v1`/`v2` execution variants were failures or not
independent evidence, and many single-signal studies had no usable edge. The DOM addition
helped, but only marginally against 60 shifted fake DOM series (one-sided p about 0.033 for
annual return and 0.066 for Sharpe), which is at the edge after multiple tests. The audit
also shows the result is concentrated in a small number of trades and a few quarters: remove
the best quarter and it weakens sharply. These are warning signs of overfitting and
fragility, not a clean confirmation.

A realistic forward expectation, if the edge survives at all, is about +6% to +12% a year
at 1x before surprises, not the backtest headline; losses and long flat periods are likely.

## What the Nautilus replay proves and does not prove

The replay (`nautilus_replay_v1`, window 2025-11-01..2026-12-15) feeds the frozen target
schedule to the canonical Nautilus `BacktestEngine` (`nautilus_trade_fill` venue settings)
with fixed 100,000 USDT notional, MARKET orders, repo default 5.5 bps taker fees and the
research funding boundaries. It proves that:

- the exported schedule reproduces the frozen `v4avg.py` target path exactly;
- the event-driven engine produces the same number of position changes (414 orders, no
  skips), with fills close to the research 1m open at decision + 5 min (median absolute
  difference about 0.011 bps, 95th percentile about 0.017 bps);
- the replay annualized return (+22.30%) is within 0.04 percentage points of the
  fixed-quantity research recomputation (+22.33%) on that slice;
- sparse tick loading gives fills identical to feeding every tick on three full days
  (2025-11-01..2025-11-03);
- tests cover schedule equality/causality, order size/sign/flips/netting, minimum-notional
  skips, execution timing, funding boundaries, end flatten, live refusal, determinism and
  tampered-schedule refusal.

It does **not** prove the edge, live or paper fill quality, latency/slippage, queue
position, market impact, funding beyond the stored table, or future returns. Exact equality
with the original research is not expected: the original resets notional every 4 h and
charges 6.5 bps including 1 bp slippage; the replay holds fixed quantity between target
changes and pays 5.5 bps taker fees. The positive 2025-11..2026-12 slice is one window and
not a new validation.

## What is missing before paper trading

- A live builder for the footprint-by-size features and the DOM features (bookDepth is a
  REST snapshot about every 30 s; the model needs clean hourly aggregates and the trailing
  60-day standardization warmup).
- A live collector for the global long/short ratio (and consistent OI / funding history),
  currently available only as historical files.
- DOM staleness and price checks: timestamp freshness, gaps, sanity against near-price
  quotes, the 1-5% bucket definition, and refusal/degradation rules when snapshots are
  missing or stale.
- A paper-only live parity check of the hourly feature builder against the research
  reference, plus monitoring of data gaps and execution differences.

Until those exist and a separate paper validation succeeds, this candidate stays research
only and is **not approved for paper or real money**.
