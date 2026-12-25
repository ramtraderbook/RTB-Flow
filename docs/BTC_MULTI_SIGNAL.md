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
$PY -B $CLI score     # one shot: score.json, history.jsonl, live hourly record, positions
$PY -B $CLI score --backfill-hours 168   # same, then fill missing last-7-day hours
$PY -B $CLI backfill --hours 168         # only fill missing hourly records (1..168, default 168)
$PY -B $CLI status
$PY -B $CLI parity --from 2026-12-01 --to 2026-12-15   # needs 2026-11 and 2026-12 models
```

State lives in `D:/RTB-Flow/results/multi_signal/live` (`--state-dir`); the research files
and the hourly-flow state are only read. A new month needs its `train`; a missing or
mismatched model is refused. `history.jsonl` keeps its one-line-per-decision format.

The scorer also maintains two atomic files in the same state directory:

- `model_history.jsonl` — one record per closed UTC hour keyed by `hour_ts` (at least 60
  days kept, duplicates replaced by hour; a `live` record is never overwritten by a
  recalculation). Each run writes the current hour with `source: "live"`; `backfill`
  fills missing hours of the last 1..168 h (default 168) with `source: "recalculated"`
  using only data up to that hour, skipping existing hours. Every record has
  `approved_for_trading: false`, `score_status`/`reason`, `score_percentile`, `label`,
  hour `price_close`/`price_high`/`price_low`, `forecasts` (`8h`/`24h`/`72h` percent),
  `contributions_ridge`, the last decision's `decision_ts`/`execution_ts`/
  `decision_score_percentile`/`decision_status`/`target_exposure`/`previous_exposure`/
  `rules` and compact observed `inputs` (large/small trade delta BTC, 24 h delta ratio,
  DOM imbalance 1 %/2 %, open interest, funding bps, top/global ratios, prior-day VPOC
  and distance %). Forecasts are `((ridge + mean(5 tree seeds)) / 2) * trailing hourly
  log-return volatility (rolling 720 h) * sqrt(horizon) * 100`; a missing input or model
  marks the hour `not_available` with a reason and null model fields, never an invented
  value. An hour's month model missing from `models/` marks it `not_available`
  (`model_not_available_for_month`). Existing decisions from `history.jsonl` are kept
  as the authoritative decision block so backfilled records match them exactly.
- `model_positions.jsonl` — one virtual per-decision record (`virtual: true`,
  `approved_for_trading: false`) with `decision_ts`, `execution_ts`, `execution_price`
  (minute-5 open: local `klines_1m`, then the first trade at or after minute 5 in the
  local trade tape/`aggTrades`, then the scorer's assembled minute-5 open),
  `exposure_before`/`exposure_after`, `rules`, `decision_score_percentile`,
  `decision_status`, `model_month` and `funding_bps` known over the holding interval
  (`null` if a settlement in the interval was missing). The hourly-flow service derives
  open and closed virtual trades (consecutive same-sign exposure) from these records,
  with entry, average entry, additions, 6.5 bps cost per unit exposure traded and known
  funding. A missing execution price never drops an interval: the previous exposure is
  valued from its last known price to the next known price (or the current price) and
  the trade carries `pending_execution_price: true`; unpriced entries/additions are
  flagged `entry_provisional`/`average_entry_provisional` (and addition `provisional`)
  instead of silently reusing the old average, and unknown funding marks
  `funding_complete: false`. When no price at all is available the percent fields are
  `null` with a `reason` (`no_price_available`, `no_current_price` or
  `no_price_after_pending_close`). Nothing here trades.

The hourly-flow service (port 8003, read-only GET) exposes the files as
`GET /api/hourly-flow/model-history?hours=168` (1..1440) and
`GET /api/hourly-flow/model-trades`; see `docs/HOURLY_FLOW.md`.

### Model page and results export (display only)

The frontend page `/modelo` (available from the Trading and Lab profiles, tab
in the URL: `?tab=decisiones`, `?tab=operacion`, `?tab=resultados`; default En
vivo) shows the live score, the 7-day hourly history, the per-hour
contributions, the simulated open operation and the results. It is lazy
loaded, polls every 60 s only while visible, and always shows `Informativo ·
no opera` with Paper and Real disabled.

The Results tab keeps two blocks apart: **Backtesting** (from
`GET /api/hourly-flow/model-results`) and **En vivo (simulado)** (computed in
the browser from closed `/api/hourly-flow/model-trades`). The results JSON is
read from `results/multi_signal/live/model_results.json` and built from
`results/multi_signal/report/{metrics.json,ui_data.json}` plus, when present,
`results/multi_signal/full_replay/stats.json` (absence is tolerated). Each block
carries `source` and `generated_at`. Build it to a scratch path first, or to the
live path only when the service should expose it:

```bash
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B \
  scripts/research/btc_multi_signal/live/export_results.py \
  --report-dir D:/RTB-Flow/results/multi_signal/report \
  --full-replay-stats D:/RTB-Flow/results/multi_signal/full_replay/stats.json \
  --out D:/Temp/model_results.json
```

With fewer than 10 closed simulated trades the En vivo block shows `muestra
insuficiente` instead of a ratio, and `Todavía no hay operaciones cerradas`
while there are none. Estimates are labelled `estimación, no promesa` and are
visually separated from the historical series. The Operación exit card and the
Decisiones votes follow the side: a long rule with exit X leaves when the score
falls below X (40/50/60), a short rule leaves when it rises above 100 − X
(60/50/40), with no fixed stop; with no open position only the entry zones are
shown. The decision table lists one row per 4 h decision, uses the decision's
execution price when available and otherwise labels the hourly close price.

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

## Pre-registered stress test (V5, 2026-12-24)

**Still NOT approved for paper or real money.** This test can lower confidence in the frozen
candidate; it cannot prove an edge. The protocol was sealed before any stress result
(sha256 `b51438e166741728506071dee0563f62662a9104f71a71deb74168aff3f753f7`, verified and
copied byte-identical to `scripts/research/btc_multi_signal/reference/PROTOCOL_V5_STRESS.md`),
and every ambiguous reading was written down before the affected number was computed
(`scripts/research/btc_multi_signal/stress/DECISIONS.md`, copied to the output folder).

Before the gates, the frozen result was reproduced: +19.32%/yr, Sharpe 1.316, drawdown
26.29%, yearly 28.41/1.19/28.78 (rounds to the published +19.3%, 1.32, 26.3%, 28/1/29). The
clean rebuild matches the reference code bit-for-bit, and retraining `base_dom` for one
month (2024-01) matches the frozen predictions to a maximum absolute difference of
2.8e-17. Window: 2024-01-01..2026-12-15, 6,474 four-hour decisions, 6.5 bps plus funding
unless a gate says otherwise.

| Gate | Test | Threshold | Observed | Result |
|---|---|---|---|---|
| G1 Late entry | same decisions 1 h and 4 h late (entry, exit and funding shifted) | 1 h: >= 70% of frozen annual; 4 h: > 0 | 1 h: 20.04%/yr (104% of frozen); 4 h: 16.48%/yr | **Pass** |
| G2 Cost | 13 bps per unit (double) plus funding | annual >= 8% and Sharpe >= 0.5 | 15.69%/yr, Sharpe 1.07 | **Pass** |
| G3 Concentration | zero the 5 best episodes; separately the best calendar quarter | annual still > 0 in both | +3.38%/yr after 5 best episodes; +11.45%/yr after best quarter | **Pass** |
| G4 Nearby settings | 10 one-change variants, 5 seeds; 2 percentile-window variants no retraining | >= 8 of 10 Sharpe >= 0.5 and median >= 0.8 | 10/10 >= 0.5; median Sharpe 1.349 (worst: train last 24 months, 0.983) | **Pass** |
| G5 Market state | past 60-day BTC return at the decision: up > +15%, down < -15%, else sideways | >= 2 of 3 states positive; no state < -10% while in it | up 17.37% (1,752 decisions), down 16.89% (1,240), sideways 21.17% (3,482) | **Pass** |
| G6 Versus holding BTC | 1x long BTC, funding paid, one entry cost; alpha t of strategy daily net on BTC daily net, Newey-West 10 lags, one-sided | Sharpe above BTC's and alpha t >= 1.65 | strategy 1.316 vs BTC 0.147; alpha 5.29 bps/day, t = 2.03 (beta 0.002) | **Pass** |

**Verdict: HOLDS (6 of 6 gates).**

The ten G4 variant Sharpes were: percentile window 120 d 1.528, 240 d 1.351; ridge alpha
2,000 1.403, 12,500 1.120; feature window 45 d 1.417, 90 d 1.207; train last 24 months 0.983;
targets 12/36/96 h 1.410; trees depth 3 / 7 leaves 1.348, depth 5 / 20 leaves 1.330 (their
annual returns were 22.33, 19.90, 20.63, 16.61, 20.00, 17.93, 14.23, 21.08, 20.00 and
19.73%/yr respectively). Nine of the ten variants have profit correlation 0.92-0.99 with
the frozen model, so they are not independent confirmations; `train_last_24m` (0.74) is
the only quite different one (Sharpe 0.98).

**Independent verification.** The verifier reproduced all gates and found no leak. Months
2024-01, 2024-09, 2025-07 and 2026-11 were retrained with zero difference; the
garbage-future test was clean; with 90 extra purge days the Sharpe was 1.49 (one seed);
and the original DOM files were not re-downloaded. Reading: the sealed verdict is HOLDS,
while the evidence of an edge is MIXED.

Descriptive results (never used to choose):

- Removing the best 10 of 413 episodes makes the annual result -5.13%/yr (Sharpe -0.44);
  removing the best and worst 5 together leaves +10.74%/yr. The best 5 episodes carry 82.5%
  of total net profit and the best 10 carry 126.5% (the rest loses money).
- Long side alone +8.19%/yr (Sharpe 0.81); short side alone +11.13%/yr (Sharpe 1.04).
- Volatility-matched BTC (in-sample scaling 0.309x): +2.16%/yr, Sharpe 0.15.
- Stationary block bootstrap (20-day mean block, 10,000 one-year draws): annual return p5
  -8.2%, median +18.5%, p95 +48.8%, probability of a non-positive year 13.2%; max drawdown
  median 12.6%, p95 23.8%, probability of a drawdown at least 26.3% is 2.7%.
- The no-DOM version (frozen `base` predictions) scores +13.11%/yr, Sharpe 0.90. Through
  G1-G3 it passes G1 (1 h late 13.91%/yr, 4 h late 10.49%/yr) and G2 (9.39%/yr, Sharpe
  0.65) but fails G3 (-2.77%/yr after the 5 best episodes; +6.24%/yr after the best quarter).
- The no-DOM model from `pred_real.parquet` on 2021-2023: +21.84%/yr, Sharpe 1.47,
  drawdown 15.28%, years 2021 +24.37%, 2022 -3.57%, 2023 +44.71%.

**Null comparisons (independent verifier).** Against circular shifts the p-value is 0.006,
against shuffled episode order 0.007, and against random direction 0.012; without the best
five of each path these are 0.012-0.015. These are optimistic because the same years were
used in development. Among lucky random paths earning at least 12%, the best five carry a
median 86-95% of profit, so concentration is normal for this type of strategy.

Limits of this evidence (read before trusting the HOLDS verdict):

- 2024-2026 was used during development, so every gate is in-sample. A stress test that
  passes lowers the risk of a trivial artifact; it does not establish a forward edge.
- Concentration is still high even though G3 only asks for `> 0`: after removing the best 5
  episodes the strategy makes just +3.38%/yr, and the best quarter (2026 Q4, only up to
  Dec 14) alone is 40.7% of all net profit. The 413 episodes cover 2.95 years; 192 of them
  are flat periods and only 26% of episodes make money, so a handful dominate.
- Period and drawdown weaknesses: April 2025 to July 2026 lost 8.8%/yr, January 2025 to
  September 2026 made about 3%/yr, and the worst drawdown ran from May 2025 and only
  recovered in November 2026.
- Episodes 4-6 (2026-10-18 to 12-09, short) are one BTC fall and that stretch is 41% of all
  profit. Counted as one trade with the next best four removed, the return is -1.27%/yr;
  removing the best 7 gives -1.04%; G3 with episodes merged across zero gives +1.27%
  (still passing); without the best 2 episodes the G6 t falls to 1.37.
- G1 shifted both entry and exit; the 1 h late result is slightly better (20.04%/yr), which
  is drift, not proof that late fills are safe. G4 uses the original 6.5 bps cost; G2's
  13 bps is still a flat assumption with no market impact, queue position, liquidity limit
  or funding beyond the stored table.
- G5's three states are mutually exclusive (their 60-day lookbacks overlap) and come from
  only three years; "down" is 19% of decisions, and the state annualization is simple and
  noisy. G6's t = 2.03 is only modestly above the
  1.65 cut-off and depends on the one-sided Newey-West (10 lags) convention; BTC's Sharpe
  in this window was low (0.147).
- The no-DOM version fails G3 on the same window, and the 2021-2023 no-DOM model is an
  earlier period/model, not an independent confirmation of v1. The bootstrap resamples the
  same three years and assumes stationarity.
- All of this is one backtest run with no paper, live, latency or execution evidence. The
  candidate remains research-only and **not approved for paper or real money**.

Full numbers, per-variant predictions and the run log are in
`D:/RTB-Flow/results/multi_signal/stress/` (`stress_results.json`, `variants/*.parquet`,
`run.log`, `DECISIONS.md`).

## Pre-registered drought overlay study (V6, 2026-12-24)

**Still NOT approved for paper or real money.** This study tested whether simple
risk/trading overlays could reduce losses in bad stretches without retraining the frozen
model. The protocol was sealed before any overlay result (sha256
`8dd3c1539fe9c5dfb18c605e1a744f607e8c2cff5cb8db3fd949e0a78344ebfe`, verified and copied
byte-identical to `scripts/research/btc_multi_signal/reference/PROTOCOL_V6_DROUGHT.md`).
Every ambiguous reading was written before the numbers in
`scripts/research/btc_multi_signal/drought/DECISIONS.md` (copied to the output folder).

**Diagnosis.** In the bad stretch 2025-04..2026-07 the frozen signal lost its predictive
power: its rank correlation with the next 72 h return was -0.002, versus 0.136 before and
0.176 after. The stretch lost -8.8%/yr net, about half of it trading cost (-4.6), with
turnover of 71 units/yr versus 41-45 in good stretches. Losses concentrated when 10-day
trend efficiency was low. Because 2024-2026 was used during development, that stretch can
reject an idea but cannot prove one; the six fixed overlays were therefore selected on
2021-2023 (window A) first, and only then looked at on 2024-2026 (window B).

**Bases reproduced** (tolerance 0.01; both match): A 2021-01-01..2024-01-01 +21.837%/yr,
Sharpe 1.469, drawdown 15.276%; B 2024-01-01..2026-12-15 +19.321%/yr, Sharpe 1.3163,
drawdown 26.291%. Same frozen 12-rule position, 6.5 bps per unit plus funding; every
overlay's own extra turnover is charged.

| Overlay | A annual | A Sharpe | A drawdown | A turnover | Eligible on A | B annual | B Sharpe | B drawdown | B turnover |
|---|---:|---:|---:|---:|:---:|---:|---:|---:|---:|
| Frozen base | 21.84% | 1.469 | 15.28% | 39.5 | — | 19.32% | 1.316 | 26.29% | 55.9 |
| O1 quiet-market half size | 19.68% | 1.462 | 13.16% | 40.9 | no | 16.65% | 1.237 | 23.65% | 54.9 |
| O2 no new entries in quiet market | 19.74% | 1.424 | 11.91% | 31.2 | no | 19.23% | 1.392 | 23.96% | 45.4 |
| O3 less trading (0.10 band) | 19.34% | 1.384 | 14.26% | 33.4 | no | 17.58% | 1.223 | 26.57% | 51.8 |
| O4 skill brake | 13.32% | 1.060 | 11.76% | 33.7 | no | 18.47% | 1.500 | 16.82% | 43.6 |
| O5 loss brake (10 points) | 19.99% | 1.385 | 16.48% | 37.9 | no | 16.61% | 1.293 | 19.90% | 47.7 |
| O6 = O1 then O3 | 17.70% | 1.365 | 12.75% | 33.8 | no | 14.43% | 1.093 | 23.67% | 50.1 |

**Selection and gates.** On A, eligibility required Sharpe not lower than A's base
(1.469), drawdown at least 15% smaller and annual return at least 80% of base. Every
overlay had a lower Sharpe than A's base, so **none was eligible** and the selection file
(marked `chosen: null`, timestamped 2026-12-24T23:40:53Z, written before any B overlay was
computed) selects nothing. Per protocol, gates D1-D5 were therefore **not evaluated**
(B is descriptive only): there is no chosen overlay to test for the 2025-04..2026-07 loss
threshold, whole-window Sharpe/return, drawdown, circular-shift luck p-value or
four-neighbour robustness. **Verdict: NO IMPROVEMENT.** The frozen model stays as is.

Descriptives (never used to choose): matched-volatility scaling keeps each overlay's
Sharpe unchanged and still shows smaller scaled drawdowns for most; the frozen B base at
costs 2 / 3.25 / 4.5 bps per unit gives +21.83 / +21.14 / +20.44%/yr (Sharpe 1.49 / 1.44 /
1.39), illustrating what cheaper execution could add, with no claim about fills. B's
2025-04..2026-07 subwindow loses -8.82%/yr for the base.

**Limits that weaken the null.** All six overlays lowered A's Sharpe, but several did
reduce A's drawdown (O1/O2/O4/O6), so the strict Sharpe eligibility rule was the binding
one. On B, descriptively, O2 and O4 had higher Sharpe and lower drawdown than B's base;
that is not a confirmation (no B gate, B is contaminated by development and strongly
negative in the drought), but it means this result does not prove such overlays can never
help. It proves only that under the preregistered selection on 2021-2023, none qualified
and no overlay is adopted. One run, no parameter search, no retraining, flat 6.5 bps plus
funding, no live or fill evidence; full numbers and log are in
`D:/RTB-Flow/results/multi_signal/drought/v6/` (`results.json`, `selection.json`,
`run.log`, `DECISIONS.md`).

## Pre-registered reasoned-information study (V7, 2026-12-25)

**Still NOT approved for paper or real money.** This study tested whether three
reasoned families of hourly information could improve the frozen candidate. The
protocol was sealed before any result (sha256
`78669041cae57aae43866949302115972a7a72528b945e7a5c07947db084f15b`, verified and copied
byte-identical to `scripts/research/btc_multi_signal/reference/PROTOCOL_V7_IMPROVE.md`),
and every ambiguous reading was written in
`scripts/research/btc_multi_signal/improve/DECISIONS.md` before any feature was evaluated
against returns.

**Diagnosis.** Reproducing `improve/attr.py` (ridge 72 h, rank correlation of each
feature group's contribution with the next 72 h) gave delta/footprint +0.063
(2021-23), +0.095 (2024-01..2025-03), -0.106 (2025-04..2026-07) and +0.023 after;
DOM stayed positive in every period (+0.017, +0.097, +0.042, +0.100). In the losing
stretch perpetual aggression pointed the wrong way, so the model lacked a feature to
tell real aggression from absorbed or leveraged aggression. Three families were added
to the 101-feature base model, all hourly and known at the hour close:
- **F1 spot versus perpetual (14 features):** is there real spot money behind the move?
  Spot/perpetual delta ratios (4/24/72/168 h), their difference, spot share of total
  volume (24/168 h), premium means (4/24/168 h) and its 24 h change, using Binance spot
  1 h klines and premium index.
- **F2 flow response (12 features):** is price obeying the aggression? Rolling slopes
  of hourly return on hourly delta ratio (168/720 h), a 30-day correlation between the
  24 h delta ratio and the following completed 24 h return (`AGREE`), and products of
  AGREE and of the 168 h slope with existing delta/absorption features.
- **F3 trapped traders (15 features):** who is losing and may be forced out? From the
  1 m footprint, distance of price to average aggressive buy/sell prices over
  24/72/168 h divided by daily volatility and clipped at +/-6, plus bounded shares of
  buys above and sells below current price (and their difference), centred on their
  trailing 60-day mean.

Model, targets, 5 seeds, monthly retraining, purge, 12-rule position, 5-minute delay,
6.5 bps plus funding were unchanged. Reproductions before selection: frozen B
+19.3206%/yr, Sharpe 1.31635, drawdown 26.2906% (within 0.01 of 19.321/1.3163/26.291);
the retrained `base_dom` month 2024-01 matched `pred_v3` to
2.8e-17 maximum absolute difference. Feature causality was proven by replacing all
inputs after 2024-06-15 12:00 with garbage: base, DOM, F1, F2 and F3 rows before the cut
were unchanged (max difference 0.0); F3 rolling bucket sums matched an independent
brute-force calculation on two real hours to 2.6e-14. One alignment bug was found after
the first A_F1 number (parquet microsecond timestamps made F1 all NaN); only that bug
was fixed, both numbers are in `DECISIONS.md` and `results.json`, and the reported run
is the fixed one. Data caveat kept and declared: Binance spot had zero fees from
2022-07 to 2023-03, inflating spot volume; missing spot/premium hours stay missing.

**Step 1 on A (2021-01-01..2024-01-01, 6,570 decisions, no DOM, base rebuilt with 5
seeds).** A family passes only if all three hold: Sharpe at least 0.05 above base,
month-block bootstrap one-sided p of the daily net difference <= 0.20, and annual
return above base in at least 2 of 2021/2022/2023.

| Model on A | Annual | Sharpe | Drawdown | 2021 / 2022 / 2023 | p | Years > base | Pass |
|---|---:|---:|---:|---|---:|---:|:---:|
| Base (101 features, 5 seeds) | 22.72% | 1.516 | 16.11% | 25.07 / -4.01 / 47.11 | — | — | — |
| + F1 spot/perp | 19.59% | 1.348 | 17.27% | 25.55 / -5.86 / 39.10 | 0.789 | 1/3 | no |
| + F2 flow response | 21.95% | 1.567 | 10.02% | 15.92 / 7.20 / 42.74 | 0.557 | 1/3 | no |
| + F3 trapped traders | 22.36% | 1.462 | 13.57% | 25.73 / -3.65 / 45.01 | 0.569 | 2/3 | no |

**Selection and Step 2 on B.** No family passed all A criteria, so the selection file
(`chosen: null`, passed families `[]`, timestamped 2026-12-25T02:48:29Z, written before
any B candidate/gate/descriptive computation) selects nothing. Per protocol, gates
C1-C5 were therefore **not evaluated** (there is no candidate) and B is descriptive
only. Window B is 2024-01-01..2026-12-15, 6,474 decisions; the frozen base and the
three family-augmented models trained with the frozen schedule were:

| Model on B | Annual | Sharpe | Drawdown | 2024 / 2025 / 2026 | 2025-04..2026-07 |
|---|---:|---:|---:|---|---:|
| Frozen base_dom | 19.32% | 1.316 | 26.29% | 28.41 / 1.19 / 28.78 | -8.82% |
| base_dom + F1 | 16.21% | 1.166 | 15.15% | 23.80 / -4.74 / 30.21 | -2.73% |
| base_dom + F2 | 25.66% | 1.711 | 18.59% | 30.49 / 6.52 / 40.67 | -0.04% |
| base_dom + F3 | 18.44% | 1.235 | 28.04% | 25.25 / -2.71 / 33.47 | -8.14% |

**Verdict: NO IMPROVEMENT.** The frozen model stays as is.

**Limits that weaken the null.** F2 alone actually had a slightly higher Sharpe than
base on A (1.567 vs 1.516, only +0.051, just over the 0.05 threshold) and lower
drawdown, and descriptively on B it looks much better (25.66%/yr, Sharpe 1.71, and only
-0.04%/yr in the 2025-04..2026-07 drought versus base's -8.82%/yr). It missed the
preregistered A p-value (0.557 > 0.20) and the 2-of-3-years criterion (1/3), so it cannot
be adopted or tested on B as a candidate; that B look is one descriptive window, and
2024-2026 had already been used in the diagnosis that motivated the families. This
study therefore does not prove flow response adds nothing; it proves the three families
did not qualify under the preregistered 2021-2023 selection. It is one run, no
parameter search after results, flat 6.5 bps plus funding, no fill/live evidence. For
honesty, this is another three ideas on the same 2021-2026 years, on top of V1, V2, V3
(DOM), the 12-rule average and the six V6 overlays (13 candidate ideas/studies so far
listed by the protocol). Full numbers, features, per-run predictions, selection, logs
and the preserved buggy-F1 artifacts are in
`D:/RTB-Flow/results/multi_signal/improve/v7/` (`results.json`, `selection.json`,
`features.parquet`, `pred_*.parquet`, `run.log`, `DECISIONS.md`).

## Post-hoc flow-response test (V8, 2026-12-25)

**Still NOT approved for paper or real money; v1 is unchanged.** F2 was examined again even
though it failed V7 because of what was seen afterwards: on A its Sharpe was 1.567 versus
1.516 and drawdown 10.0% versus 16.1%; on B it was 25.66%/yr versus 19.32%, Sharpe 1.711
versus 1.316, drawdown 18.6% versus 26.3%, and -0.04%/yr versus -8.82% in the
2025-04..2026-07 drought. That makes V8 a post-hoc test of the best of three V7 families on
years already used, not new evidence. The protocol was sealed before any V8 result and
copied byte-identical to
`scripts/research/btc_multi_signal/reference/PROTOCOL_V8_RESPONSE.md`.

| Gate | Test | Threshold | Observed | Result |
|---|---|---|---|---|
| R1 Luck | 100 paired circular shifts of all 12 F2 columns (same shift on A and B, one tree seed); mean Sharpe gain over the frozen base on A and B | one-sided p <= 0.033 | real gain +0.1649; p 0.1089 | **Fail** |
| R2 Nearby versions | 8 nearby versions, each on A and B: positive mean Sharpe gain; lose less than base in 2025-04..2026-07 | at least 6 of 8 on each count | 7 of 8 positive; 8 of 8 lose less | **Pass** |
| R3 Not one trade | annual return after zeroing the 5 best episodes, candidate versus base | above base on A and B | A 8.16% vs 7.43%; B 5.84% vs 3.38% | **Pass** |
| R4 Stale input | F2 delayed by 1 h, 5 seeds, mean Sharpe gain over base on A and B | strictly positive | +0.2224 (24 h descriptive: +0.1929) | **Pass** |
| R5 Smaller falls | maximum drawdown below base on A and B, and at equal volatility too | strictly below on both windows | A 10.02% vs 16.11% (equal-vol 10.72% vs 16.11%); B 18.59% vs 26.29% (equal-vol 18.20% vs 26.29%) | **Pass** |

**Verdict: LUCK CANNOT BE EXCLUDED.** V2 CANDIDATE required all five gates and WEAK
required R1 plus two more; R1 failed, so neither applies. F2 is not adopted and the frozen
v1 model stays as is. Descriptively, the separate one-sided p-values are 0.386 on A and
0.040 on B, with drawdown p-values 0.089 on A and 0.109 on B. The apparent gain sits in
2024-2026, which is the contaminated window already used to motivate F2; A's gain is small
and its separate p-value is high, and the paired combined test fails. Among the eight
neighbours, 7 of 8 have a positive mean gain; slopes alone are negative (-0.0969), so
AGREE carries the signal. The agree-only variant looks strongest (+0.3063) but was seen
after the fact and must not be promoted. This is one more look at the same years: before
V8, 13 candidate ideas/studies had already been tried on these 2021-2026 data (V1, V2, V3
DOM, the 12-rule average, six V6 overlays, and the three V7 families), and V8 is a 14th
post-hoc look at one of them; more searching on these same years has little value because
it would mostly fit noise. Only new data can confirm an edge. The run stopped once after a
process crash during shift 011 and resumed from saved state; all 100 shift result files are
complete, match the fixed shift plan, and were produced once. Full numbers and logs are in
`D:/RTB-Flow/results/multi_signal/response/v8/` (`results.json`, `plan.json`, `run.log`,
`shifts/`, `pred/`, `DECISIONS.md`).

## Unseen BTC years 2018-2019 (V9, 2026-12-25)

**Research check only; NOT approved for paper or real money; v1 is unchanged.** It passed
the sealed gates, but the profit comes from three trend trades and is not separable from
plain trend. The protocol was sealed before any download or result and copied byte-identical
to `scripts/research/btc_multi_signal/reference/PROTOCOL_V9_UNSEEN_BTC.md` (sha256
`24244720ff71911956ced472c2dc4259b03008f41a0d216aa52d67f8ff7b1509`).

Why this period: V6-V8 had used all of 2021-2026, so new evidence had to come from other
BTC data. Binance spot BTCUSDT aggTrades exist from 2017-08-17, while the USDT perpetual
did not exist on Binance until late 2019; no order-flow feature or model of this line had
used 2018-2019. The spot 1-minute footprint (checksum-verified files, same $10 buckets and
USD size tiers) and `hourly_spot.npz` were built for 2017-08-17..2019-12-31. The builder
was proven on one 2024 perpetual day (rows/columns/dtypes equal, max numeric difference
3.7e-13, within 1e-9), on spot 1-minute volume and taker-buy volume against the local
`spot_klines_1m` files on 30/30 random days (max minute difference 5.2e-13), and on a
14-day stretch of `hourly.npz` starting 2020-01-01 (all keys bit-identical; the proof was
run on January 2020, not on 2024 as item 10 of `DECISIONS.md` had planned, and this is
corrected there). Fifteen spot outages longer than 1 h were listed; only one exceeded 30 h,
the 2,010-minute gap around 2018-02-08 (full list in `data_proofs.json`). Outages blank
`pos*` for up to about 15 days, not 60. The long gap 2019-01-15..2019-05-09 is in `d_1m*`,
probably because there were no trades over $1M. Stored candles on 2018-02-09/10 are offset
about 15 s, a negligible effect. The first runner pass stopped before any fake fit on a
harness mask conversion bug; only that line was fixed and declared, all earlier numbers
were unchanged, and the resumed pass finished.

What can and cannot be examined: only the frozen 88 order-flow and price features (`flow`
of `model.py`) exist for spot 2018-2019. DOM, funding, open interest and long/short ratios
do not exist for those years, so this tests the core of v1, not the full 101-feature base
or the 31 DOM features. There is no funding cost, shorts are assumed possible, and the
cost is 6.5 bps per unit change; this measures the signal, not a tradable spot strategy.
BACKCAST trains once on the perpetual 2020-01..2023-12 (never 2024-2026) and applies that
model to spot 2018-02-01..2019-12-28. It uses later years to judge earlier years, which is
not a leak for the question "does the relation learned later also hold earlier?", but it is
not a tradable simulation. WALK-FORWARD retrains monthly on spot only, past only, 73 h
purged, tested on 2018-07-01..2019-12-28; training data are small and its result is
secondary.

Exam 1, core model on BACKCAST (5 seeds; gates fixed in advance):

| Gate | Test | Threshold | Observed | Result |
|---|---|---|---|---|
| M1 | net annual return and Sharpe on spot 2018-2019 | annual > 0 and Sharpe >= 0.5 | +20.68%/yr, Sharpe 1.265 | **Pass** |
| M2 | 5,000 circular shifts of the position (>= 30 days), one-sided | p <= 0.10 | p 0.0154 (observed mean +0.944 bps/4h, null -0.150) | **Pass** |
| M3 | Spearman of score vs next 72 h return, by year | positive in 2018 and 2019 | 2018 +0.0734 (2,004 pairs), 2019 +0.0686 (2,172) | **Pass** |

**Exam 1 verdict: GENERALIZES (3 of 3), but read it with the concentration and plain-trend
checks below.** The backcast result was +20.68%/yr, Sharpe 1.265, drawdown 11.32%; years
2018 +16.21% / 2019 +24.81%. Over the window there were 192 episodes and +39.4% total
profit; the three best trades made +41.4% together: a short from 2018-11-15 (+17.0%), a
long from 2019-04-02 (+14.2%) and a long from 2019-05-09 (+10.2%). Without the best 3
episodes the result is -1.0%/yr; without the best 5 it is -5.2%/yr. 2018 profit was all
short and 2019 profit all long. Plain-trend benchmark (verifier, after the fact): past
return through the same 12 rules gives Sharpe 1.24 (72 h), 1.26 (168 h), 1.12 (336 h),
0.93 (720 h); the model's alpha over BTC plus these trends is +6.9%/yr, t 0.77, so it is
not separable from plain trend on this sample. On 2024-2026 v1's alpha over plain trend is
+15.9%/yr, t 1.92, in the development years.

Significance and sensitivity (verifier and after-the-fact checks): the study's frozen M2
gave p 0.0154; the verifier's own shift check gave p 0.010; block bootstrap p 0.02-0.05;
M3 per-year shift p 0.12 and 0.17, both years combined 0.048. Models trained on shifted
targets pass M1 22% of the time, so M1 is a weak gate. 1 h and 4 h late execution give
Sharpe 0.84 and 0.88; trained on 2021-2023 only gives Sharpe 0.66 with shift p 0.14.
WALK-FORWARD Sharpe 0.11 is ordinary for that little training (13 perpetual periods of
equal length: mean 0.59, range -0.93 to 2.23); it neither contradicts nor supports the
signal. Descriptively (never used to choose): no cost +24.07%/yr, Sharpe 1.47; 13 bps cost
+17.30%/yr, Sharpe 1.06; buying and holding BTC over the same window is -28.97% total,
CAGR -16.4%, drawdown -72.7%; by 60-day market state up +48.75% (813 decisions), sideways
+5.87% (1,912), down +24.48% (1,451). Price versus flow, after the fact: spot 1.83/1.03,
perpetual 2021-2023 0.04/1.14, 2024-2026 0.69/0.50; the split does not hold, so there is no
reason to change the model. The 88-feature core alone has Sharpe 0.43 on 2024-2026;
funding, OI, ratios and DOM bring it to 1.32, and this exam cannot test them. Secondary
WALK-FORWARD on spot was +1.88%/yr, Sharpe 0.107, drawdown 21.46%, years 2018 -29.81% /
2019 +17.99%.

Exam 2, flow response (the 12 F2 features of V7 added to the 88) on the same unseen period:

| Gate | Test | Threshold | Observed | Result |
|---|---|---|---|---|
| F1 | BACKCAST 5-seed Sharpe with F2 above without F2 | strictly above | 1.038 vs 1.265 (gain -0.227) | **Fail** |
| F2 | 200 circular shifts of the 12 F2 columns (>= 30 days, separate shifts inside the training and exam periods), one tree seed, one-sided | p <= 0.05 | real 1-seed gain -0.439; fakes mean -0.330, max +0.650; 127/200 >= real; p 0.6368 | **Fail** |
| F3 | maximum drawdown with F2 not larger than base | <= base | 10.11% vs 11.32% | **Pass** |
| F4 | WALK-FORWARD Sharpe gain with F2 positive | strictly positive | -0.689 vs +0.107 (gain -0.797) | **Fail** |

**Exam 2 verdict: NOT CONFIRMED (1 of 4).** CONFIRMED required 4 of 4 and MIXED required
F1 and F2; both failed, so F2 is not adopted and v1 stays frozen. F2's apparent gain in
V7/V8 did not appear on 2018-2019; its timing carried no useful information here. The real
and shifted fake models share the same no-F2 base, and the fakes mostly scored above the
real feature set.

Confidence in v1: slightly higher. Keep the +6% to +12% per year expectation at 1x before
surprises; losses and flat periods remain likely. Still not approved for paper or real
money. Limits: two years only; 2018-2019 spot liquidity and microstructure differ from
2020-2026 perpetual; 1-minute spot data were reconstructed from aggTrades and validated
against local klines, not exchange-native estimation; the fixed 2018-2019 spot series has
no funding and shorting is assumed; BACKCAST is not a tradable simulation and WALK-FORWARD
is noisy and negative in 2018; a positive Exam 1 is evidence that the core relation held on
old spot data, mostly through three trend trades, not a new approved strategy. Full numbers,
decisions, proofs, predictions, fakes and logs are in
`D:/RTB-Flow/results/multi_signal/unseen/v9/` (`results.json`, `exam1.json`, `exam2.json`,
`reproduction.json`, `data_proofs.json`, `causality_proof.json`, `DECISIONS.md`,
`run.log`).

## Maker execution study (V10, 2026-12-25; corrected after verification)

**A cost saving, not a new edge.** Posting post-only limit orders at the minute-5 open can cut trading cost on the frozen signal. The sealed saving metric left out changes carried because price ran away, which favoured P3 in advance: its sealed saving was 4.5 bps by construction and gates E1, E2, E4 and E5 could not fail. With honest saving (total profit difference against the frozen execution divided by frozen turnover), P3 is still best and passes the B gates on honest numbers (E1 3.45 bps, E2 p=0.0001, E3 pass, E4 3.84/3.19/3.43, E5 2.78); on A with 2 bps penetration P3 adds only +0.26 points a year (p 0.26).

| Window | Policy | Honest saving (bps/unit) | Annual gain (points) | Fill rate |
|---|---|---:|---:|---:|
| A 2021-2023 | P1 | 1.37 | 0.54 | 92.7% |
| A | P2 | 1.89 | 0.74 | 96.4% |
| A | P3 | 2.40 | 0.95 | 98.3% (994/1011) |
| A | P4 | 1.40 | 0.55 | 100.0% |
| B 2024-2026 | P1 | 2.62 | 1.46 | 92.4% |
| B | P2 | 2.98 | 1.67 | 95.9% |
| B | P3 | 3.45 | 1.93 | 98.5% (1030/1046) |
| B | P4 | 2.90 | 1.62 | 99.9% |

P3 had 17 and 16 carries, none of which helped; fees add 1.78 and 2.51 points a year, carries cost 0.83 and 0.59. The reference charges 1.5 bps of taker slippage that real small orders do not show (+0.03, -0.10, -0.27 bps at 1, 5, 30 s); against a 5.0 bps taker P3 adds +0.36 points on A (p 0.12) and +1.09 on B (p < 0.001), so planning value is about 0.8 points a year (range 0.4 to 1.1).

A tick replay (2025-11..2026-12-14, 414 orders) gives 3.76/3.53/2.98 bps at 1 tick/0.5/2 bps with a 1 s delay, close to klines (3.51/2.78 at 0.5/2 bps); 98-99% filled, median wait 6-9 s, a 9 BTC queue changes nothing at this size, and 35-62% of posts would be rejected and must be re-posted at once. Three deliberately bad months lost up to 8 bps per unit: tail risk. The gain nearly disappears at 3 bps penetration; without the 5 best episodes A rises 6.93 to 7.79% and B 3.38 to 5.23%; in 2025-04..2026-07 it is still losing (-8.82 to -6.46%/yr). Flips are weak on A only; on B all 29 filled.

P3 with immediate re-posting is the candidate execution for paper. Carries are about 5 a year, so a few months cannot measure the tail; paper fills are simulated and testnet has its own book, so only small real orders show the queue. Measure real fees, taker slippage at size, rejection rate and re-post time, fill rate and wait, partial fills, and profit difference per unit including carries against a shadow taker at the same second.

## What is missing before paper trading

- A supervised, continuously running collector and scorer with alerts; today the score is a
  manual one-shot and today's depth depends on the hourly-flow service staying up.
- A longer live-versus-archive record, including volatile days, position changes and data
  outages.
- Execution work: nothing here places, simulates or monitors orders, and the replay's
  fill-quality gaps above remain open.

Until those exist and a separate paper validation succeeds, this candidate stays research
only and is **not approved for paper or real money**.
