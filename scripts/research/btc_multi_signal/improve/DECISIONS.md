# V7 reasoned-information study — interpretation choices

Written 2026-12-25T02:14Z, after the protocol sha256 check
(`78669041cae57aae43866949302115972a7a72528b945e7a5c07947db084f15b`, matching
`PROTOCOL_V7_IMPROVE.sha256`) and the byte-identical copy to
`scripts/research/btc_multi_signal/reference/PROTOCOL_V7_IMPROVE.md`, after read-only
data inspection, and BEFORE any feature was evaluated against returns or any model was
trained. Ambiguous points are resolved below. Where a stricter or more conservative
literal reading exists it is chosen and stated; nothing here is changed after results.

## 1. Data, timing and evaluation primitives

1. Grid and timing. Hourly rows are `t[i] = 2020-01-01 01:00 UTC + i hours` (the close
   of the hour that starts at `2020-01-01 00:00 + i hours`), `n = 61056`, the exact index
   of `hourly.npz` / `pred_v3.parquet` (last row `2026-12-19 00:00`, i.e. the 2026-12-18
   hour close; the protocol says "hourly.npz ends 2026-12-18"). Decisions are the frozen
   4 h grid (`t[idx].hour % 4 == 0`), window A decisions `t in [2021-01-01, 2024-01-01)`,
   window B `t in [2024-01-01, 2026-12-15)`. Returns, funding, costs, position rule and
   metrics are imported unchanged from
   `scripts/research/btc_multi_signal/stress/{features,train,pipeline,evaluate,gates}.py`
   and `drought/drought_core.py` where useful (no file there is modified).
   Annual return/Sharpe/drawdown use `evaluate.stats` (`AN = 2190` four-hour periods per
   year, simple annualization in %), 6.5 bps per unit of position change plus funding.
2. Kline alignment. Binance 1 h klines are indexed by `open_time`; a kline with
   `open_time = H` covers `[H, H+1h)` and is known only at its close `H+1h`. Therefore
   the kline whose `open_time` is `2020-01-01 00:00 + i hours` is row `i` of the hourly
   grid and its close is known at decision time `t[i]`. Spot kline and premium-index
   rows are reindexed by that open_time onto `i = 0..61055`; rows after the hourly end
   (`open_time` 2026-12-19 00:00 and later) are ignored. Any missing hourly row stays
   missing (NaN); no forward fill.
   - Checked: spot has 61,121 rows, no duplicate open_time, 31 missing hours inside
     `2020-01-01..2026-12-18` (gaps of 1-5 h, all before or in 2021 except one hour in
     2023-03-24); premium has 60,959 rows, no duplicates, 193 missing hours (2020-12-01
     1 h, 2021-07-01 24 h, 2021-07-24..27 96 h, 2022-10-02 24 h, 2023-02-24 24 h,
     2026-06-29 24 h). The last row of both files is `2026-12-22 23:00` open_time with
     `close_time = open_time + 3599999 ms` (complete hour), beyond the hourly grid end;
     no partial hour is used. Footprint: every daily `.fp.parquet` from 2020-01-01 to
     2026-12-18 exists (2,544/2,544), every inspected day has 1,440 minutes; the files
     extend to 2026-12-22 but only rows through 2026-12-18 are aligned to `hourly.npz`.
     Files have columns minute_ms, bucket (multiple of $10), buy, sell, n; no negative
     volumes. `hourly.npz` has no NaN/zero in pc/hi/lo/o5, T/M finite.
   - The owner-declared Binance spot zero-fee period 2022-07..2023-03 is kept in the
     spot data and declared; it is not repaired or excluded.
3. "Known at the hour close". A feature at row `i` uses only inputs whose timestamp is
   `<= t[i]`: hourly rows `<= i` (including `pc[i]`), footprint minutes of hour `i`
   (minutes in `[t[i]-1h, t[i])`), spot/premium klines with `open_time <= t[i]-1h`
   (closed by `t[i]`). Every rolling window ends at `i`. Causality is proven by
   replacing all inputs after a date with garbage and checking earlier features are
   bit-identical (synthetic test and real-data run proof).
4. Features are float32 in the saved feature parquet, but computed in float64 and
   concatenated with the frozen base features for training. Family feature counts are
   asserted exactly 14 (F1), 12 (F2), 15 (F3). Duplicate/overlapping names with the
   frozen 101 base and 31 DOM columns are prevented by prefixes `F1_`, `F2_`, `F3_`.

## 2. Standardization Z and missing values

5. Z is exactly the frozen transform: `m = x.rolling(1440, min_periods=1000).mean()`,
   `s = x.rolling(1440, min_periods=1000).std()`, `((x - m) / s).clip(-4, 4)`. Thus a
   missing input value at row `i` stays NaN at row `i` (the numerator is NaN), while
   rolling mean/std can use the finite observations in the trailing 1,440 hours
   (pandas skip-NaN behaviour, same as the frozen code). No forward fill, no
   interpolated value, no fill before the Z.
6. Raw rolling windows over new inputs use `min_periods = w` (full window required), so
   any missing hour in a window makes that raw window value missing; this is the
   literal "missing values stay missing" and matches the frozen `rat()`/rolling sums.
   Zero-volume guards: any new ratio/share/price average whose denominator volume is
   `<= 0` (or non-finite) returns NaN rather than 0.
7. The exception "unless a ratio is stated as already bounded" is read literally: it
   applies only where the protocol explicitly states bounded/not standardized, namely
   the three F3 share measures ("bounded, centred at their trailing 60-day mean") and
   F2's AGREE ("not standardized"). All other new inputs, including F1 spot/perpetual
   delta ratios, spot share, premium means and F2 slopes, receive Z with clip ±4.
   Products in F2 are not re-standardized.

## 3. The three families (theory first)

### F1 — spot versus perpetual (14 features)
8. Spot taker buy `b_s = taker_buy_volume`, spot taker sell `s_s = volume -
   taker_buy_volume` (base BTC units, the kline's native unit; `quote_volume` is not
   used). Perpetual buy/sell totals `tb = sum_j T[:,j]`, `ts = sum_j T[:,4+j]` come from
   the frozen size-bucketed footprint arrays (same source as the frozen model).
   Perpetual delta ratio over `w` is the frozen raw ratio
   `rat(tb, ts, w) = (sum_w tb - sum_w ts)/(sum_w tb + sum_w ts + 1e-9)` (missing guard
   if total <= 0). Spot delta ratio over `w` is
   `(sum_w b_s - sum_w s_s)/(sum_w b_s + sum_w s_s + 1e-9)` (NaN if total <= 0), for
   `w in {4, 24, 72, 168}`. Feature `F1_spot_delta_{w} = Z(spot_ratio_w)`;
   `F1_perp_minus_spot_{w} = Z(perp_ratio_w - spot_ratio_w)`.
9. Spot share of total volume over `w in {24, 168}`:
   `sum_w(spot volume) / (sum_w(spot volume) + sum_w(perp volume))`, NaN if total <= 0,
   then Z (clipped ±4).
10. Premium index: use the kline `close` column (premium at hour close, known at
    `t[i]`). Mean premium over `w in {4, 24, 168}` is the rolling mean (min_periods=w),
    Z-transformed. Change of the 24 h mean premium over 24 h is
    `mean_prem24 - mean_prem24.shift(24)` (so comparing the last completed 24 h with
    the 24 h before), Z-transformed.

### F2 — flow response (12 features)
11. Hourly log return `r1 = log(pc).diff(1)` (same as frozen). Hourly raw delta ratio
    `delta1 = (tb - ts)/(tb + ts + 1e-9)` (raw, not Z; NaN if total <= 0). Slope over
    `w in {168, 720}` is the trailing OLS slope
    `rolling_w.cov(r1, delta1) / rolling_w.var(delta1)` ending at `i` (min_periods=w,
    no shift; covariance/variance treat that hour's return and delta as known at its
    close), NaN if variance is 0/non-finite. Feature `F2_slope168 = Z(slope168)`,
    `F2_slope720 = Z(slope720)`.
12. AGREE. Pair at hourly row `j`: `x_j = rat(tb, ts, 24)` (raw 24 h perpetual delta
    ratio, not Z) and `y_j = pc[j+24]/pc[j] - 1` (simple close-to-close 24 h return
    following the hour `j` close). The pair completes at `t[j+24]`. At row `i` only
    pairs with completion `<= t[i]` are used: align by completion `c`: `x_al[c] =
    x_{c-24}`, `y_al[c] = y_{c-24}`; AGREE at `i` is the Pearson correlation of
    `(x_al, y_al)` over the trailing 720 completed rows ending at `i`
    (min_periods=720, all finite pairs in that window; NaN if fewer). It is not
    standardized. This automatically excludes the last 24 h of pairs at each decision
    (completed pairs only).
13. Products, no extra Z or clip, missing propagates:
    `AGREE * d_all24`, `AGREE * d_all72`, `AGREE * d_all168`,
    `AGREE * d_big24`, `AGREE * d_big72`, `AGREE * absorb72` (the frozen base columns,
    already Z or residual as frozen), and
    `Z(slope168) * d_all24`, `Z(slope168) * d_all72`, `Z(slope168) * d_all168`.

### F3 — trapped traders (15 features)
14. Footprint hourly aggregation: 1 m footprint rows with
    `minute_ms in [2020-01-01 00:00 UTC + i hours, + 1 hour)` belong to hourly row `i`
    (same convention as `data.py`: `(minute_ms - t0)//3600000`). The $10 bucket price
    used for averages and comparisons is the bucket midpoint `bucket + 5.0` (bucket is
    `floor(price/10)*10` in the live code).
15. For each trailing window `w in {24, 72, 168}` ending at row `i` (hours
    `i-w+1..i`), with current price `pc[i]`:
    - average aggressive buy price `avg_buy = sum(bucket_mid * buy)/sum(buy)` (NaN if
      buy volume <= 0); average aggressive sell price analogously.
    - daily volatility is the frozen hourly volatility `vol[i] = r1.rolling(720,
      min_periods=600).std()` times `sqrt(24)` (NaN if non-finite or <= 0). Distance
      feature uses the literal signed distance from price to average:
      `F3_dist_buy_{w} = clip((pc[i] - avg_buy)/daily_vol, -6, 6)`,
      `F3_dist_sell_{w} = clip((pc[i] - avg_sell)/daily_vol, -6, 6)` (so a buy average
      above price is negative and a sell average below price is positive).
    - `buy_above_share = sum(buy at bucket_mid > pc[i]) / sum(buy)` (NaN if buy <= 0);
      `sell_below_share = sum(sell at bucket_mid < pc[i]) / sum(sell)` (NaN if sell
      <= 0); `buy_minus_sell = buy_above_share - sell_below_share` (NaN if either NaN).
      Strict inequalities; a bucket with midpoint exactly equal to `pc[i]` is in
      neither.
    - The three share measures are bounded and are centred (not divided by std, no
      extra clip) by subtracting their own trailing 60-day mean
      `rolling(1440, min_periods=1000).mean()` (pandas skip-NaN as in Z; if the mean is
      NaN the value is NaN).
16. Efficient construction: hourly per-bucket buy/sell volumes are aggregated in $10
    buckets; rolling 24/72/168 h window sums are maintained bucketed (add current hour,
    subtract expired hour). A brute-force check recomputes random hours from raw
    footprint rows and must agree (`allclose` rtol=1e-9, atol=1e-9; NaN match).

## 4. Models, targets, training, evaluation

17. Reuse unchanged: frozen model family (ridge alpha 5000 + LightGBM `FROZEN_GBM`
    mean of 5 seeds random_state 1..5), targets 8/24/72 h from
    `stress.features.build_targets`, ok mask `ok_mask_for` (`index > 2200`,
    `ret168` finite), odd hour rows for training, 73 h purge, monthly retraining,
    percentile/12-rule/sizing pipeline (`stress.pipeline.evaluate_signal`), 5-minute
    execution delay, 6.5 bps plus funding. No hyperparameter is changed. LightGBM
    `n_jobs=4`, one fit at a time, process priority BELOW_NORMAL (set and verified).
18. Window A base (protocol: "101-feature `base` set (no DOM), rebuilt with 5 seeds"):
    features `Bp` (101 columns) from `stress.features.build_features(z, dom_path)`;
    months `2021-01-01..2023-12-01` (predictions needed for A months 2021-01..2023-12;
    each month trains only on rows `t <= m - 73h`). Base A and each family-augmented
    model use exactly the same training schedule, ridge and 5 GBM seeds. Signal is the
    frozen 6-way mean: for each `h`, `N(ridge)` and `N(mean of 5 gbm)` where
    `N(x) = x / rolling(1440, min_periods=168).std()`; signal at row `i` uses only
    predictions and N scaling up to `i`.
19. Window B models use the frozen schedule `2023-07-01..2026-12-01` (months through
    2026-12, including the partial December window). Frozen base B is
    `pred_v3.parquet` column set `base_dom`. A candidate trained on B is `Bp + Dm +
    passing family columns`. Family-alone descriptive B models are `Bp + Dm + Fk`.
20. Reproduction before any selection/step-2 computation:
    - Frozen B: `signal_v3(pred_v3, 'base_dom')` on B window must match annual 19.321,
      Sharpe 1.3163, drawdown 26.291 within 0.01 absolute (`drought_core.
      check_reproduction`, stop on failure).
    - Retrained month: use `Bp + Dm`, retrain 2024-01 with the frozen schedule (`m =
      2024-01-01`), ridge and 5 GBM seeds; max absolute difference to the corresponding
      `pred_v3` columns on that month must be `<= 1e-9` (report the exact maximum).
      Stop on failure.

## 5. Step 1 on A, selection, combination rule

21. For each family Fk alone: features `Bp + Fk`, retrain on A schedule with 5 seeds,
    evaluate on A decisions. Pass requires ALL:
    - Sharpe `>=` base A Sharpe + 0.05 (unrounded);
    - month-block bootstrap one-sided p `<= 0.20` of the daily net difference
      (family pnl minus base pnl, both on identical A decisions, cost 6.5 bps plus
      funding). Daily net difference = sum per UTC date of decision timestamp. Month
      blocks are calendar months (year-month) of those dates; 10,000 resamples of whole
      months with replacement, seed 20261225; statistic = `sum(sampled daily diffs) /
      sum(sampled days) * AN / 100` (annualized %); one-sided p =
      `(1 + count(stat <= 0)) / 10001`. Observed annualized daily difference is
      reported too;
    - annual return strictly above base A annual return in at least 2 of the 3 years
      2021, 2022, 2023 (calendar year of decision timestamp).
22. "The final model adds ALL families that pass, and nothing else." Let P be the set
    of passing families. If |P| = 1, candidate = that family. If |P| > 1, also train
    the combination `Bp + all columns of P` with the same A schedule/5 seeds and
    evaluate on A; the combination is accepted only if its Sharpe `>=` base A Sharpe +
    0.05 (the protocol's stated condition; only Sharpe is required for the
    combination). If |P| > 1 and the combination fails that Sharpe condition, no
    candidate is selected (treated as NO IMPROVEMENT; B is descriptive only). If
    |P| = 0, no candidate; verdict NO IMPROVEMENT; step 2 is not run except the
    protocol-mandated descriptives (every family on B and candidate-related
    descriptives only if a candidate exists; no C1-C5 gates are evaluated).
23. Order is enforced by code. Stage 1 reproduces frozen B and the retrained month;
    any failure stops. Stage 2 computes only A base/family/combination models and
    writes an atomic timestamped `selection.json` (UTC timestamp, chosen candidate
    name/list, passing families, all A metrics, p-values, year checks, eligibility).
    Only after that file exists and validates (has timestamp and chosen field) does
    the program compute any B candidate/family/gate/descriptive number; attempting to
    run the B stage without a valid selection file raises an order error.

## 6. Step 2 gates on B and verdict

24. Candidate B evaluated on B decisions (frozen pipeline). Base B = frozen
    `pred_v3` base_dom on the same decisions. Gates use unrounded floats:
    - C1: candidate Sharpe `>=` base Sharpe + 0.10 AND candidate annual `>=` base
      annual.
    - C2: candidate annualized net in decisions with `t in [2025-04-01, 2026-08-01)`
      (i.e. 2025-04-01..2026-07-31 inclusive) `>= -4.4` %/yr.
    - C3: candidate maximum drawdown `<=` base maximum drawdown.
    - C4: 40 circular shifts of ALL added family feature columns together (same shift
      for every added family, base_dom columns unchanged), shifts drawn uniformly
      (with replacement) as integer days in `[30, 2544-30]` on the full 61,056-row
      hourly axis (`np.roll` by `24*k` rows; NaNs roll with the columns), seed
      20261225. For the real candidate and every fake shift, retrain the candidate on
      the same B schedule and pipeline with ONE tree seed (LightGBM random_state=1,
      ridge unchanged) and evaluate its Sharpe on B decisions. One-sided p =
      `(1 + count(fake Sharpe >= real one-seed Sharpe)) / 41`; pass `p <= 0.10`.
      The 5-seed candidate is used for C1-C3/C5.
    - C5: candidate B per-decision net pnl with the 5 best episodes zeroed
      (`evaluate.remove_episodes(x, position, n_best=5, n_worst=0)`; episode = maximal
      run of equal `np.sign(position)`, as in V5/V6) has annual return strictly
      `> 3.38` %/yr (the protocol's quoted base value).
    Verdict: `IMPROVES` iff C1-C5 all pass; `PROMISING` iff C1 and C4 pass and at least
    one of C2/C3/C5 also passes; otherwise `NOT CONFIRMED`. With no selected candidate
    the verdict is `NO IMPROVEMENT`. In no case is the frozen v1 replaced.

## 7. Descriptives (never used to choose)

25. On A: the table base/F1/F2/F3/combination with annual, Sharpe, drawdown, years, p,
    pass (already required by Step 1). On B (after selection file exists):
    - base frozen and each family `base_dom + Fk` trained with the B schedule/5 seeds
      and the candidate (if any), reported with annual, Sharpe, drawdown, per-year
      2024/2025/2026 and 2025-04..2026-07 subwindow annual/Sharpe/DD;
    - group contributions per period exactly in the style of `improve/attr.py`:
      ridge 72 h only, `M0 = nan_to_num(X)`, monthly `ms 2021-01-01..2026-12-01`,
      odd training rows, ok mask, alpha 5000, targets from `stress` (W=1440); for each
      monthly model contribution of group columns = `M0[te][:, group] @ coef[group]`;
      groups are attr.py's groups for base+DOM plus one group per added family; report
      Spearman rank correlation of each group contribution with the 72 h target and
      weight `sd(group)/sd(total)` over periods `[2021-01-01,2024-01-01)`,
      `[2024-01-01,2025-04-01)`, `[2025-04-01,2026-08-01)`,
      `[2026-08-01,2026-12-12)` (the last end exactly as attr.py). Reproduce the
      frozen base_dom diagnosis too;
    - correlation of candidate's B per-decision pnl with base B pnl: Pearson (primary)
      and Spearman (also reported).
26. Outputs in `D:/RTB-Flow/results/multi_signal/improve/v7`: `features.parquet`,
    predictions per run (`pred_*.parquet`), `selection.json`, `results.json`,
    `run.log`, `DECISIONS.md`. Resumable: an existing prediction parquet for a run is
    loaded and reused instead of retrained. One fit job at a time, LightGBM `n_jobs=4`,
    process BELOW_NORMAL priority verified in the log.

## Honesty note

No feature, gate, hyperparameter, selection rule or protocol is changed after seeing
any result. This file was written before any feature-return evaluation, model fit or
backtest number. If a bug is found after seeing results, only the bug will be fixed,
it will be declared, and both the buggy and fixed numbers will be reported.


## Correction after a bug found once an A result was seen (2026-12-25T02:39Z)

The first run trained A_base and then A_F1, and logged A_F1 metrics identical to
A_base (annual 22.7237%, Sharpe 1.5158, drawdown 16.1050%, bootstrap p 1.0,
years_above 0, pass False). Inspection showed the bug: `align_klines_to_decision`
used `DatetimeIndex.asi8 // 1_000_000` assuming nanoseconds, but the pred_v3 index
from parquet had microsecond resolution, so every aligned spot/premium row was NaN
and all 14 F1 columns were missing. The run was stopped before selection/B and the
buggy proof/parquet/log were kept as `*_bug_F1_allnan.*`.

Only the bug was fixed: convert the decision index to nanoseconds
(`as_unit("ns")`) before computing the matching open_time; a regression test for a
naive (timezone-less) index was added. No feature formula, name, window, gate,
hyperparameter or selection rule was changed. The fixed run then gave
A F1 annual 19.5948%, Sharpe 1.3479, drawdown 17.2653%, p 0.7885, years_above 1,
pass False; the buggy run's F1 was effectively the base model and also failed.
The reported study uses the fixed features (causality proof with all five blocks
exactly unchanged, max abs diff 0.0; brute-force F3 max abs diff 2.6e-14).
