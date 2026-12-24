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

## Live score (display only)

**NOT approved for paper or real money.** `scripts/research/btc_multi_signal/live/` computes
the same v1 score and 12-rule target position on current data and writes it to a file. It
sends no order, has no exchange keys and nothing consumes it. It runs only when you run it
(no service, no scheduled task), with the research venv:

```bash
PY=D:/RTB-Flow/results/multi_signal/venv/Scripts/python.exe
CLI=scripts/research/btc_multi_signal/live/cli.py
$PY -B $CLI train     # once at the start of each month (about 1 minute)
$PY -B $CLI score     # one shot: score.json + one history.jsonl line per decision
$PY -B $CLI status
$PY -B $CLI parity --from 2026-12-01 --to 2026-12-15   # needs 2026-11 and 2026-12 models
```

State lives in `D:/RTB-Flow/results/multi_signal/live` (`--state-dir`); the research files
and the hourly-flow state are only read. A new month needs its `train`; a missing or
mismatched model is refused.

Reading `score.json`: `score_percentile` (0-100) places the score of the last closed hour
(`hour_ts`, the hour's end) against the previous 180 days; 90 or more is `compra fuerte`, 10
or less `venta fuerte`, anything else `neutral`. `target_exposure` (-1 to 1) is what the 12
rules hold since `decision_ts`; decisions happen every 4 h UTC, with a theoretical execution
5 minutes later. `contributions_ridge` shows which feature group pushes the linear half of
the score up or down; the boosted-tree half is not attributed. `data_quality` must be read
with the number: the score is `not_available` if the last hour lacks trades or prices, or if
more than 10% of the last 168 h lack trades or depth, and a decision taken in that state
keeps the previous position (`held_no_data`).

Inputs: stored research files, then local aggTrades/klines, Binance public REST (klines,
funding) and Binance Vision daily files (aggTrades, bookDepth), with the hourly-flow state
for hours not yet published (today) and its positioning files for open interest and ratios.

Parity measured on 2026-12-24:

- Archive inputs, 2026-12-01..15 (90 decisions, inputs truncated at each one): minimum
  prediction correlation 0.9999999999, maximum position difference 0.
- Live versus archive inputs, 120 hours from 2026-12-19: order flow, price and level
  features identical, positioning within 0.0014 z, order book mean difference 0.017 z (p95
  0.063, max 0.87); score percentile differs 0.37 points on average and 4.2 at most;
  position identical on all 30 decisions. The 2026-12-19..22 live hours were rebuilt from
  the recorded book and trades with the service's code, not read from what it stored.

Limits:

- Today's depth comes only from the hourly-flow service. If it is down, the last hours have
  no depth and after about 17 such hours the score becomes `not_available`.
- The service finalizes an hour about 10 minutes after it ends; run `score` after minute 12,
  otherwise the last hour has no depth (shown in `data_quality.last_hour`).
- Past hours are recomputed from the best data available, so a recent decision can change
  slightly when the Vision file replaces live depth; `history.jsonl` keeps what was first
  shown.
- As in the research code, one missing trade hour blanks the `absorb*` features for 60 days.
- Parity covers a short, quiet stretch (positions barely move). It shows the live code
  computes the research model, not that the model has an edge.

## What is missing before paper trading

- A supervised, continuously running collector and scorer with alerts; today the score is a
  manual one-shot and today's depth depends on the hourly-flow service staying up.
- A longer live-versus-archive record, including volatile days, position changes and data
  outages.
- Execution work: nothing here places, simulates or monitors orders, and the replay's
  fill-quality gaps above remain open.

Until those exist and a separate paper validation succeeds, this candidate stays research
only and is **not approved for paper or real money**.
