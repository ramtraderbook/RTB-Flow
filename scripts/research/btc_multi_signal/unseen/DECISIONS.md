# V9 unseen BTC (2018-2019) — interpretation choices

Written 2026-12-25T10:53Z, after the protocol sha256 check
(`24244720ff71911956ced472c2dc4259b03008f41a0d216aa52d67f8ff7b1509`, matching
`PROTOCOL_V9_UNSEEN_BTC.sha256` in `D:/RTB-Flow/results/multi_signal`, first line
timestamp `2026-12-25T10:46:01Z`) and the byte-identical copy to
`scripts/research/btc_multi_signal/reference/PROTOCOL_V9_UNSEEN_BTC.md`, after
non-return inspection of the local spot 1-minute kline files and the frozen reference
modules, and BEFORE any return number, feature-return evaluation, model fit or gate
was computed. Ambiguous points are resolved below; where a stricter or more
conservative literal reading exists it is chosen and stated. Nothing here changes
after results.

## 1. Frozen inheritance

1. Data, grid, timing, decisions, returns, costs, position rule, metrics and episode
   definitions are imported unmodified from `scripts/research/btc_multi_signal/{stress,
   drought,improve,response}`: `stress/{features,train,pipeline,evaluate,gates}.py`,
   `drought/drought_core.py`, `improve/improve_core.py`, `response/response_core.py`.
   No file in those directories is edited. The frozen flow feature set is the 88-column
   `A` (`flow`) of `model.py`/`stress.features.build_features`; P (funding, OI, ratios)
   and the 31 DOM columns do not enter either exam. F2 is `improve_core.F2_COLUMNS`
   (12 columns) built with `improve_core.build_f2` unchanged.
2. Models: ridge `alpha=5000` on `np.nan_to_num(float32 matrix)` and LightGBM
   `stress.train.FROZEN_GBM` with `random_state=1..5` for the 5-seed results (seed 1
   only for the F2 fake test), `n_jobs=4`, one fit at a time, process priority
   BELOW_NORMAL set and verified. No BLAS environment override (frozen parity).
   Targets 8/24/72 h from `(log(o5[i+1+h]/o5[i+1]) / (vol[i]*sqrt(h))).clip(-5,5)`
   with `vol = log(pc).diff(1).rolling(720,min_periods=600).std()`, built on each
   series from that series' own `o5`, `pc`, `vol`; a target whose exit `i+1+h` is
   outside the series is NaN (never wraps or crosses the end).
3. Evaluation is the frozen pipeline on the 4 h decision grid (`hour % 4 == 0`, decision
   at hour close): 6-way signal = mean of `N(ridge_h)` and `N(mean of 5 gbm_h)` for
   `h=8,24,72`, `N(x)=x/rolling(1440,min_periods=168).std()`; 12-rule position
   (`entries 0.80/0.85/0.90/0.95 x exits 0.40/0.50/0.60`, first entry size
   `min(1, 0.2/av[i])`); causal percentile over 1080 previous 4 h decisions with
   `min_obs=180` on the same series' own decision grid; `av = r1.rolling(720).std() *
   sqrt(8760)` from that series' own hourly returns; execution 5 minutes after the
   decision (`o5[idx+1]`, exit `o5[nx+1]`); `R=(exit/entry-1)*1e4`; cost
   6.5 bps per unit of position change; spot has no funding (`fu=0`). `AN=2190`.
   For 1-seed runs the signal is the same 6-way mean with `gbm0` only (`seed=1`).

## 2. Step 0 data build (spot 2017-08-17..2019-12-31)

4. Downloads: Binance Data Vision spot monthly aggTrades
   `https://data.binance.vision/data/spot/monthly/aggTrades/BTCUSDT/BTCUSDT-aggTrades-YYYY-MM.zip`
   for every month 2017-08..2019-12, sequential, checksum verified against the
   published `.CHECKSUM` before parsing. Raw zip files are stored only in the new
   output scratch directory and deleted immediately after their daily parquet files are
   written atomically. Spot aggTrades columns are positional: agg_trade_id=0,
   price=1, quantity=2, first_trade_id=3, last_trade_id=4, transact_time(ms)=5,
   is_buyer_maker=6, is_best_match=7. The extra best-match column is parsed and ignored;
   a header row is detected exactly like the reference builder (first byte not a digit).
   Taker buy is `is_buyer_maker == false`; taker sell is the rest.
5. Footprint aggregation is the reference builder's: price bucket
   `floor(price/10 + 1e-9)*10` (USD $10), minute `transact_time // 60000`, per
   (minute,bucket) sums of buy/sell quantity and trade count (`.fp.parquet` columns
   minute_ms,bucket,buy,sell,n); size tiers by USD notional `price*qty` with thresholds
   `[1e4,1e5,1e6]` and `searchsorted(...,'right')` (tiers 0..3, buy/sell), per minute
   sums of quantity and count (`.sz.parquet` columns `q_buy_t0..q_sell_t3`,
   `n_buy_t0..n_sell_t3`). Files are split by UTC day of `minute_ms` and written to the
   new directory `D:/RTB-Flow/results/research_data/btcusdt/spot_footprint_1m`.
6. Hourly grid: `t[i] = 2017-08-17 01:00 UTC + i hours`, `n = 867*24 = 20808`, the
   close of each UTC hour from 2017-08-17 00:00 to 2019-12-31 23:00. The hourly builder
   applies `data.py` literally to spot files: hourly close `c` forward-filled then every
   minute 59; hourly high/low = nanmax/nanmin of each 60-minute block; `o5` = open at
   minute 5 after bfill+ffill; `T` = hourly sums of the 8 size-tier quantities; `ext` =
   per-hour buy/sell sums in the lowest/highest 20% bucket range of that hour; `lev` =
   each day's value area (`va`) plus low/high bucket; `wk` = value area of the last 7
   daily profiles on Sundays with day index >= 6, forward-filled; funding `F=0` and
   positioning `M=NaN(n,3)` (they do not exist for spot). Saved as
   `D:/RTB-Flow/results/multi_signal/unseen/v9/hourly_spot.npz` with the exact
   `hourly.npz` keys/dtypes (`pc,hi,lo,T,ext,lev,wk,F,M,o5`). Missing exchange minutes
   are never synthesized; no forward-fill other than the frozen `data.py` carries.
7. Outage listing: a missing minute is any minute in 2017-08-17 00:00..2019-12-31 23:59
   with no spot 1m kline row locally (and cross-checked against no trade minute in the
   built footprint). Every maximal contiguous missing interval longer than 60 minutes
   (strictly > 1 h) is listed with start/end/duration, together with any intra-day
   minute gaps from the local spot kline coverage. These are data facts, not gates.

## 3. Step 0 proofs

8. (a) Perpetual-builder proof: download one daily 2024 perpetual aggTrade zip, run the
   same aggregation code (perpetual 7-column mapping) and compare `.fp.parquet` and
   `.sz.parquet` exactly (columns, row order and numeric values) against the existing
   `footprint_1m` files for that day.
9. (b) Spot volume proof: on at least 20 pseudo-random days across 2017-08..2019-12,
   compare our spot footprint 1-minute buy+sell total and buy total against the local
   `spot_klines_1m` `volume` and `taker_buy_volume` (BTC units), matching by minute
   `floor(open_time/60000)*60000`; report per-day relative error and overall max.
10. (c) Hourly proof: apply the same hourly builder to existing perpetual
   `footprint_1m` and local 1m klines over a stretch of days at the start of 2024 and
   compare `pc,hi,lo,o5,T,ext` (and value areas for complete days) bit-for-bit/within
   1e-9 to `hourly.npz` on those rows.

## 4. Step 1 reproduction (before any exam number)

11. Build frozen `Bp`/`Dm` with `stress.features.build_features(hourly.npz,
   dom_hourly.parquet, W=1440)` and retrain `base_dom` for month 2024-01 exactly as
   `stress/reproduce.py`/V7: `month_starts=[2024-01-01]`, ridge alpha 5000, 5 GBM
   seeds, purge 73 h, odd rows, `ok_mask_for`. All 18 columns must match
   `pred_v3.parquet` `base_dom|h|ridge` and `base_dom|h|gbm0..4` on
   `t in (2024-01-01, 2024-02-01]` with max abs diff finite and `<= 1e-9`; the frozen
   `base_dom` headline on `[2024-01-01, 2026-12-15)` must match the known exact values
   (annual 19.320595475925682, Sharpe 1.3163464994955492, drawdown 26.290560457592147).
   Any failure stops before exams. Saved atomically as `reproduction.json`.

## 5. Spot features and causality

12. The 88-column frozen `flow` set is recomputed on the series passed to it from that
   series' own `pc,hi,lo,T,ext,lev,wk` with the exact formulas/column order of
   `stress.features.build_features` (including `Z` trailing 1440 h with
   `min_periods=1000`, clip ±4, `absorb` rolling 1440 cov/var shifted 1, `pos` raw,
   `rv`, `x_*` with `vol` rolling 720/min 600 and prior-day index, time-of-day/day-of-
   week from the actual UTC grid). A zero-variance rolling window produces NaN (missing),
   e.g. a constant 2018 $1M tier in `d_*`/`share_big`/`absorb` stays missing rather
   than a fabricated zero. Spot features use only spot inputs; perpetual features use
   only perpetual inputs. Trailing 60-day standardization and the 6-month percentile are
   always computed from the same series' own predictions/decisions.
13. F2 for each series uses `improve_core.build_f2(t_series, pc_series, T_series,
   base_flow_series)` unchanged (same 12 columns, 168/720 h slopes, 720 h AGREE aligned
   by completion, products with that series' own base columns, trailing 60-day Z on that
   series). No perpetual value enters spot features or vice versa.
14. Causality test: every feature/score/target at row `i` uses only inputs with
   timestamp `<= t[i]`. Proven by synthetic tests and by replacing all raw spot inputs
   after a cutoff with garbage and verifying earlier feature rows are identical (NaNs
   matching), and by verifying last-row target values are NaN rather than crossing the
   series end.

## 6. The two ways of training

15. BACKCAST (primary, both exams): train once on perpetual hourly `hourly.npz`
   2020-01..2023-12, never on 2024-2026: training rows satisfy the frozen mask
   (`finite y`, perpetual grid index `> 2200`, `ret168` finite), odd perpetual rows
   (`index % 2 == 0`), and `t <= 2024-01-01 00:00 - 73 h` (73 h purge, so no label uses
   data at/after 2024-01-01). One pooled ridge + 5 GBM fits per horizon (one GBM seed in
   the 1-seed F2 test). Apply the fitted model unchanged to the spot hourly feature
   matrix for every spot row (so the spot series supplies all prediction-scaling
   history) and evaluate decisions with `t in [2018-02-01, 2019-12-29)` (calendar
   2018-02-01..2019-12-28). Uses future years to judge past years by design; not a
   tradable simulation.
16. WALK-FORWARD (secondary): only spot features/targets; monthly retraining on the past
   73 h purged, month start dates `2018-01-01 .. 2019-12-01` (MS), training rows the
    same frozen mask (finite target, spot grid index `> 2200`, `ret168` finite, odd spot
   rows) and `t <= m - 73 h`; a month is skipped when it has fewer than 1000 training
   rows exactly as frozen `train.py`. Predictions are made for every month from the
   schedule forward; they are evaluated on decisions `t in [2018-07-01, 2019-12-29)`.
   Starting the schedule six months before the test gives the frozen N-scaling and
   percentile their spot-only history; no test-period data enters training.
17. Prices, volatility sizing, feature standardization, prediction N-scaling and the
   6-month percentile at the start of the spot exam all use the complete preceding spot
   history from 2017-08-17 (no restart at the exam date).

## 7. Exam 1 (core model, BACKCAST) — gates and verdict

18. M1: net annual return `> 0` AND Sharpe `>= 0.5` on the 5-seed BACKCAST spot result
   (6.5 bps per unit change, no funding).
19. M2: circular-shift timing test of the position vector (4 h decisions), 5,000 draws,
   shifts uniform with replacement over integer decision shifts `>= 30 days = 180
   decisions` and `<= len(position) - 180`, RNG `np.random.default_rng(20261225)`,
   preserving the same `R` and recomputing cost on the rolled position with the frozen
   `pnl_series`; statistic is mean per-decision pnl; one-sided
   `p = (1 + #{null_mean >= observed_mean}) / 5001`; pass iff `p <= 0.10`. No p-value is
   logged before all 5,000 draws are complete.
20. M3: Spearman rank correlation (imported `drought_core.spearman`, finite pairs) between
   the 5-seed BACKCAST signal score at the 4 h decisions and the next 72 h return
   `o5[idx+1+72]/o5[idx+1] - 1` (only pairs with `idx+1+72` inside the spot series),
   computed separately for decisions in calendar 2018 and calendar 2019; both must be
   strictly `> 0`. No crossing of the end of the spot series is allowed.
21. Verdict: GENERALIZES = 3/3; PARTLY = 2/3; FAILS = 0 or 1/3.

## 8. Exam 2 (flow response F2) — gates and verdict

22. Features are the spot/perpetual 88 `flow` columns plus the 12 `improve_core.F2`
   columns that series (built from that series' own pc, T and base flow columns).
   Same targets, models, signal, position, timings and cost as exam 1.
23. F1: BACKCAST 5-seed Sharpe with F2 strictly greater than BACKCAST 5-seed Sharpe
   without F2 (the same 88-feature model of exam 1).
24. F2: 200 circular time shifts of the 12 F2 columns, one GBM seed (seed 1) for real
   and fakes, ridge unchanged. Shifts are applied SEPARATELY inside each period, never
   across the period boundary or into another series: the training segment is the
   perpetual rows for calendar 2020-01-01..2023-12-31 (1461 days, `t in
   (2020-01-01 00:00, 2024-01-01 00:00]`, 35,064 rows) and the exam segment is the full
   spot grid rows for 2017-08-17..2019-12-31 (867 days, 20,808 rows). For each fake
   `j=1..200`, independently draw integer day shifts with replacement
   `k_train ~ Uniform{30..1431}` and `k_exam ~ Uniform{30..837}` from
   `np.random.default_rng(20261225)` (all 200 training shifts then all 200 exam shifts);
   roll all 12 columns together by `24*k` rows inside each segment (`np.roll` within that
   segment's row block, other columns and rows outside unchanged). The real uses
   unshifted F2. Statistic is the BACKCAST 1-seed Sharpe gain over the same 1-seed
   no-F2 base: `gain = Sharpe(F2_1seed) - Sharpe(base_1seed)`. One-sided
   `p = (1 + #{fake_gain >= real_gain}) / 201`; pass iff `p <= 0.05`. All 200 fake gains
   must be finite; no p-value is computed or logged before all 200 completed result files
   exist and validate.
25. F3: BACKCAST 5-seed F2 maximum drawdown `<=` the 5-seed no-F2 maximum drawdown
   (not larger).
26. F4: WALK-FORWARD 5-seed F2 Sharpe gain over the WALK-FORWARD 5-seed no-F2 base
   strictly `> 0` on the walk-forward test window `[2018-07-01, 2019-12-29)`.
27. Verdict: CONFIRMED = 4/4; MIXED = F1 and F2 pass (with fewer than 4 total); NOT
   CONFIRMED otherwise. CONFIRMED only makes F2 a v2 candidate pending independent
   verification and owner approval; v1 stays frozen.

## 9. Descriptives (never used to choose, never gates)

28. For the primary BACKCAST 5-seed core result (and F2 5-seed where available):
   annual return, Sharpe and maximum drawdown by calendar year (2018, 2019); the same
   by market state (`stress.evaluate.market_state_labels` on spot `pc` at the decisions:
   past 60-day return > +15% up, < -15% down, else sideways) with counts; buying and
   holding BTC over the same decision grid (constant long position from the first entry,
   same `R` series, gross and with one 6.5 bps entry cost, annual/Sharpe/DD and total
   return); no-cost result (cost 0 bps) and 13 bps cost result (same signal/position,
   cost 13.0); flow versus price feature groups by retraining BACKCAST 5-seed restricted
   models on perpetual and applying to spot:
   - FLOW = columns whose names start with `d_all, d_big, d_1m, d_small, d_big_small,
     absorb, agg_lo, agg_hi, vol, share_big` (delta/footprint/extremes/absorption/volume),
   - PRICE = all remaining 88 columns (`ret*`, `pos*`, `rv*`, `x_*`, `hs,hc,ds,dc`).
   Also report both training ways' metrics, score rank correlations, and buy-and-hold
   over the walk-forward window.

## 10. Runner, resume, order and logging

29. Runner lives in `scripts/research/btc_multi_signal/unseen/` and writes to
   `D:/RTB-Flow/results/multi_signal/unseen/v9`: `DECISIONS.md` copy, `plan.json`
   (fixed seeds/shifts before any fit), `reproduction.json`, `pred/pred_<run>.parquet`
   per fit run, `fakes/fake_<NNN>.json` per fake, `exam1.json` (written complete before
   exam 2 starts), `exam2.json`, `results.json`, `run.log`, helper scripts/logs, and
   `watch_v9.py`. Every write is atomic (temp file in the same directory then replace).
   Cached predictions are reused only if readable/full length/all expected columns;
   cached fake results only if valid JSON, `complete is true`, all required fields and
   finite values; leftover `.tmp` files are ignored.
30. Enforced order in code: hash/priority -> Step 1 reproduction -> Exam 1 all gates and
   verdict written atomically with `complete true` and timestamp to `exam1.json` ->
   require valid `exam1.json` (else `OrderViolation`) -> Exam 2 (F1/F3/F4/F2 with 200
   fakes) -> verdict/descriptives/results.json -> final `DONE`/`FAILED` log line.
   No early p-value key is logged before all fakes (5,000 for M2, 200 for F2) complete.
31. Supervisor `watch_v9.py` in the output directory restarts the runner if it exits
   before a final DONE/FAILED line or `STOP`, with a bounded fast-failure guard, and
   the study is monitored in bounded waits. One fit at a time, LightGBM `n_jobs=4`,
   BELOW_NORMAL priority verified in the log, under 6 GB RAM.
32. If a bug is found after a result is seen, only the bug is fixed, it is declared
   here with date/reason, and both the buggy and fixed numbers are reported. No feature,
   window, gate, hyperparameter or rule is tuned after seeing results.

## Honesty note

No feature, gate, hyperparameter, window or rule is changed after seeing any V9 result.
Even full passes only produce candidates pending independent verification and the
owner's approval; v1 stays frozen. Spot has no funding and shorting is assumed possible,
so this measures the signal, not a tradable spot strategy; 2018-2019 spot micro-twaps
and outages limit the evidence.


## Correction after a harness bug (2026-12-25T11:11Z)

The first runner pass completed Step 1 reproduction, Exam 1 (`exam1.json`) and the
Exam 2 5-seed fits (`back_f2`, `wf_f2`), then stopped in the fake loop setup before any
fake was trained: `train_exam_masks()` called `.to_numpy()` on an ndarray returned by a
DatetimeIndex comparison. Only that harness line was fixed (`np.asarray(..., dtype=bool)`);
no feature, formula, window, gate, hyperparameter, shift, feature matrix or evaluation
changed, and no number already computed was altered. The rerun reused the cached
prediction parquets and continued from the same plan; only the bug is fixed and the
throwaway run.log line "FAILED" belongs to that stopped pass. Both the pre-fix (stopped
pass) and post-fix numbers are identical for every metric computed in the stopped pass.


## Correction after independent verification (2026-12-25T11:37Z)

Item 10 above planned the hourly-builder proof on a stretch of days at the start of 2024,
but the proof actually run and saved in `data_proofs.json` used 2020-01-01..2020-01-14
(January 2020), starting from the first rows of `hourly.npz`. No formula, code or result
changed; only the date of the proof stretch differs from the wording of item 10. The proof
itself is exact on that January 2020 stretch (max abs diff 0.0 for every tested key).
