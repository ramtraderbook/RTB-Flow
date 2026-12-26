# V13 final sweep — interpretation choices (written before any return number)

Written 2026-12-26T01:31Z, after the protocol sha256 check
(`f0860295253b2da2bc39659be365449953d6c0c2e622ebc462b7b707020e60e6`, first line of
`PROTOCOL_V13_FINAL.sha256` = `2026-12-26T01:24:41Z`) and the byte-identical copy to
`scripts/research/btc_multi_signal/reference/PROTOCOL_V13_FINAL.md` (`cmp` identical),
after read-only inspection of the inputs, and **before any number involving returns,
any feature-return evaluation, any model fit or any gate**. Ambiguous points are
resolved below; where a reading exists that does not favour the candidates (stricter or
more literal) it is the one chosen and stated. Nothing here changes after results.

## 1. Frozen inheritance (reused by import, never modified)

1. Imported unmodified: `stress/{features,train,pipeline,evaluate,gates}.py`,
   `drought/drought_core.py`, `improve/improve_core.py`, `response/response_core.py`,
   `unseen/unseen_core.py`, `management/mgmt_core.py`. No file in those directories is
   edited. Metrics: `evaluate.stats` (AN = 2190 four-hour periods/year, simple
   annualization in %, Sharpe = mean/std*sqrt(AN), drawdown = max(cum peak - cum)/100),
   cost 6.5 bps per unit of position change plus funding (`pnl_series`), 5-minute
   execution delay (`offset=1`), causal percentile window 1080 decisions with
   min_obs=180, 12-rule position (`entries 0.8..0.95 x exits 0.4..0.6`), position sizing
   `min(1, 0.2/av)` with `av = pl.vol_scale` (rolling 720 h std of hourly log returns
   * sqrt(8760)). Signal for targets (8,24,72) = mean of `N(ridge_h)` and
   `N(mean of 5 GBM seeds)` for each h (6 series), `N(x)=x/rolling(1440,min_periods=168).std()`
   (`pl.signal_v3`). For 1-seed runs `gbm0` replaces the 5-seed mean.
2. Stagnation (task: "computed on daily net results"; reproduces the quoted 564 days):
   `mgmt_core.stagnation_days(x, t_dec)` — daily net result = sum of per-decision net
   PnL (bps) over the UTC date of the decision timestamp; cumulative daily sum; peak =
   running maximum including 0 before day 1; a day is under water when
   `cum < peak - 1e-9`; stagnation = longest run of consecutive UTC days under water.
3. Trades and profit factor: `mgmt_core.trade_records` / `trade_stats` on the evaluated
   position (episode = maximal run of equal sign with zero its own sign; per-trade net
   PnL = sum over the episode of `(m*R - m*fu)/100` minus
   `6.5*(|p_first| + sum|diff(p)| + |p_last|)/100`; win iff pnl > 0; PF = sum wins /
   -sum losses, None if no losses). Reported for the nine candidates and v1 on all
   windows.
4. Models: ridge `alpha=5000` on `np.nan_to_num(float32 matrix)`, LightGBM
   `stress.train.FROZEN_GBM`, 5 seeds `random_state=1..5`, `n_jobs=4`, one fit at a
   time, process priority BELOW_NORMAL set and verified; no BLAS env override (frozen
   parity, as V7 noted). Training rows: frozen ok mask (finite target, series grid index
   > 2200, `ret168` finite), odd rows (`index % 2 == 0`), purge, and month start.

## 2. Windows, schedules and reproduction

5. Grids: perpetual `t[i] = 2020-01-01 01:00 UTC + i h`, n = 61056
   (`hourly.npz`/`pred_v3.parquet` index, last row 2026-12-19 00:00); spot
   `t[i] = 2017-08-17 01:00 UTC + i h`, n = 20808 (`unseen/v9/hourly_spot.npz`).
   Decisions are the frozen 4 h grid `t[idx].hour % 4 == 0`.
6. Window A = 2021-2023, walk-forward, no DOM: decisions `t in [2021-01-01, 2024-01-01)`
   (6570 decisions); features `Bp` (101 columns = 88 flow + 13 P) from
   `stress.features.build_features(z, dom_hourly.parquet, W=1440)`; monthly past-only
   retraining months `2021-01-01..2023-12-01` (MS), purge 73 h, targets 8/24/72.
   Base A = `improve/v7/pred_A_base.parquet` (prefix `base`, 5 seeds); reproduction
   expected annual 22.7237%, Sharpe 1.5158 (tolerance 0.01 absolute). Candidate family
   columns are built on the perpetual series and appended to `Bp`; every candidate on A
   is retrained with this same A schedule and 5 seeds.
7. Window S = 2018-02..2019-12 spot, trained once on 2020-2023 as in V9: decisions
   `t in [2018-02-01, 2019-12-29)` (4176 decisions); the 88 frozen flow features
   (`unseen_core.build_flow_features`) on each series' own inputs; model trained once on
   the perpetual rows 2020-01..2023-12 (frozen mask, odd perp rows,
   `t <= 2024-01-01 00:00 - purge`) and applied unchanged to the spot hourly feature
   matrix; spot supplies all prediction-scaling/percentile history from 2017-08-17.
   Base S = `unseen/v9/pred/pred_back_base.parquet` (prefix `back_base`, 5 seeds);
   reproduction expected annual 20.68, Sharpe 1.265, drawdown 11.32 (tolerance 0.01).
   Candidate family columns are built on the spot series from spot inputs only and
   appended to the 88 flow columns on both perp (training) and spot (exam).
8. Window B (Step 2, one use) = decisions `t in [2024-01-01, 2026-12-15)` (6474
   decisions); features `base_dom` = `Bp` (101) + `Dm` (31, `build_features`) = 132;
   schedule months `2023-07-01..2026-12-01` (MS), purge 73 h, 5 seeds. Frozen v1 =
   `pl.signal_v3(pred_v3, 'base_dom')`; reproduction expected annual 19.3206, Sharpe
   1.3163, drawdown 26.2906, longest stagnation 564 days (tolerance 0.01 on the three
   continuous metrics; stagnation must equal 564). Candidate on B = `base_dom` + family
   columns (for G: `base_dom` with 5 targets), retrained with the B schedule and 5
   seeds; v1 is pred_v3 on identical decisions.
9. One retrained month equal to pred_v3: `base_dom` features, month start 2024-01-01,
   purge 73 h, ridge + 5 GBM seeds, compared on `t in (2024-01-01, 2024-02-01]` to all
   18 `pred_v3` `base_dom|h|ridge|gbm0..4` columns; max abs diff must be `<= 1e-9`
   (reported exactly). Any reproduction failure stops the run before Step 1.

## 3. "Known at the hour close", standardization, distances

10. Row `i` closes at `t[i]` and covers the hour `[t[i]-1h, t[i])`; day of row `i` is
    `(t[i]-1h).date()`. A feature at row i uses only inputs with timestamp `<= t[i]`:
    hourly rows `<= i` (including `pc[i]`, `hi[i]`, `lo[i]`, `T[i]`), footprint minutes
    of hour i, daily bars/levels of completed days only, weekly levels of completed
    weeks only. No forward fill anywhere in the new features.
11. `d = 30-day hourly volatility times sqrt(24)`: `vol_i = std of hourly log returns
    over the trailing 720 hours with min_periods=600` (the frozen `vol` of
    `stress.features`), `d = vol_i * sqrt(24)`. Missing if non-finite or `<= 0`.
12. Default standardization Z = `improve_core.zscore`: trailing 1440 h (60 days),
    min_periods=1000, skip-NaN rolling mean/std, `(x-mean)/std` clipped ±4, std 0 or
    missing → NaN (no clip/fill before Z). Applied to every new column **unless** the
    protocol states a distance (divided by d, clipped ±8) or bounded (not
    standardized). Raw rolling windows require the full window
    (`rolling(w, min_periods=w)`), so a missing hour propagates as missing.

## 4. The nine families (literal reading; column counts in parentheses)

13. **A SLOW ANCHORS (6)** — hourly footprint volume `hv[i]=sum(buy+sell)` and
    price-volume `hpv[i]=sum((bucket+5)*(buy+sell))`; an hour with no footprint rows has
    `hv=hpv=NaN`. For `w in {168, 720, 2160}` hours (7/30/90 days):
    `vwap_w = rolling_sum(hpv,w)/rolling_sum(hv,w)` (full window, total > 0 else NaN).
    Columns `A_dist_{7,30,90} = clip((pc - vwap_w)/d, -8, 8)` and
    `A_chg24_{7,30,90} = clip((vwap_w - vwap_w.shift(24))/d, -8, 8)`. Both are treated
    as distances (divided by d, clipped ±8), not Z-standardized.
14. **B OLD LEVELS (6)** —
    (a) previous calendar month's VAL, VAH, VPOC: monthly profile = sum of hourly bucket
    buy+sell over all days of the calendar month before the row's calendar month
    (months `M0-1`); `unseen_core.value_area` on the $10 buckets (same frozen algorithm
    as data.py); NaN if that month has no footprint. Available for every hour of month
    M0 (known only after M0-1 ended). Columns
    `B_mVAL = clip((VAL - pc)/d, -8, 8)`, `B_mVAH`, `B_mVPOC` (distances).
    (b) naked daily VPOCs, last 90 days: daily VPOC of day D' = `lev[day_idx(D'), 2]`
    (frozen bucket midpoint). Candidate days are the 90 completed days `D-90..D-1` of
    the row's day D (day D' ended at D'+1 00:00). A level is removed at the first touch:
    naked at hour i iff no hour j with `day(j) >= D'+1` and `j <= i` has
    `lo[j] <= level <= hi[j]` (touch inclusive, current hour included, using data up to
    hour i close; the touching hour already shows it removed).
    `B_near_above = clip((min level > pc - pc)/d, -8, 8)` and
    `B_near_below = clip((pc - max level < pc)/d, -8, 8)` (distances; missing if none).
    `B_count5d = Z( #{naked with 0 < level-pc <= 5d} - #{naked with 0 < pc-level <= 5d} )`
    (the spec does not mark this count as bounded or a distance, so default Z ±4).
15. **C FALSE BREAKS (6)** — previous day's high/low = max `hi` / min `lo` of the
    previous calendar day; previous week's high/low = max `hi` / min `lo` of the previous
    completed calendar week (Mon-Sun, week before the row's week). Both are known only
    after the day/week ends. Per hour j: break-high flag = `(hi[j] > level_high) and
    (pc[j] < level_high)`; break-low flag = `(lo[j] < level_low) and (pc[j] < level_low
    is false, i.e. pc[j] > level_low)`. Missing level → flag 0. For
    `w in {24, 72, 168}` hours ending at i:
    `C_day_w = sum_w break_high_day - sum_w break_low_day`, `C_week_w` likewise. Six
    columns `C_day_{24,72,168}`, `C_week_{24,72,168}`; the spec does not mark them
    bounded or distances, so all six receive default Z ±4.
16. **D PRICE VERSUS CUMULATIVE DELTA (3)** — bounded, not standardized. Cumulative
    delta `cd[i] = cumsum(tb - ts)` from the first row of the series (`tb=sum T[:,:4]`,
    `ts=sum T[:,4:]`). For `w in {7, 14, 30}` days (w*24 hours):
    `pos_price = (pc - min_w(pc))/(max_w(pc)-min_w(pc))` and the same for `cd` over the
    same w-day window; column = `pos_price - pos_cd`, NaN if insufficient window or
    range <= 0. No Z, no extra clip (naturally in [-1, 1]).
17. **E FOOTPRINT STRUCTURE (7)** — hourly stats from the hour's footprint ($10
    buckets), NaN when the hour has no footprint rows:
    (a) buy imbalance at bucket b iff `buy[b] > 0 and buy[b] >= 3*sell[b-10]` (missing
    bucket = 0); sell imbalance at b iff `sell[b] > 0 and sell[b] >= 3*buy[b+10]`; a
    buy/sell stack = a maximal run of >= 3 consecutive $10 buckets with that imbalance;
    hour value = #buy stack runs - #sell stack runs. Rolling sums over 4, 24, 72 hours
    (full window) → `E_stacks_{4,24,72}` each Z ±4.
    (b) POC bucket = lowest bucket with maximal total volume in the hour; POC price =
    bucket+5; `pos = (poc - lo[i])/(hi[i]-lo[i])` with frozen hourly hi/lo (NaN if
    hi<=lo); average over trailing 24 and 72 hours (full window) → `E_pocpos_{24,72}`
    each Z ±4.
    (c) unfinished high = the highest bucket with total volume > 0 has buy > sell;
    unfinished low = the lowest bucket with total volume > 0 has sell > buy; per-hour
    value = +1 if unfinished high only, -1 if unfinished low only, 0 otherwise; rolling
    sum over 24 and 72 hours → `E_unf_{24,72}` each Z ±4.
18. **F MARKET REGIME (6)** — daily bars from the series' own hourly rows (completed
    days only): high = max hi, low = min lo, close = pc of the last row of the day (row
    closing at next-day 00:00). Daily indicators are computed on the daily series up to
    day d and mapped to rows of day D as the value of the last completed day D-1
    (constant within the day). All six columns receive default Z ±4 (the spec marks them
    neither bounded nor distances — a literal reading; ADX/RSI/efficiency/share are not
    exempted):
    (a) `F_adx14`: ADX(14) Wilder on daily bars: `TR=max(h-l,|h-prev_c|,|l-prev_c|)`,
    `+DM=max(h-prev_h,0)` if `> max(prev_l-l,0)` else 0, `-DM` analog; first Wilder sums
    over 14 days starting day 15, then `sm = prev - prev/14 + cur`; `DI±=100*sm(DM±)/sm(TR)`;
    `DX=100*|DI+-DI-|/(DI++DI-)`; first ADX = mean of the first 14 DX values, then
    `ADX = (prev*13 + DX)/14`.
    (b) `F_eff10`, `F_eff30`: `|c_d - c_{d-w}| / sum_{k=d-w+1..d}|c_k - c_{k-1}|` on daily
    closes, w=10 and 30 days (NaN if denom <= 0).
    (c) `F_vol5_30`: std (ddof=1) of daily log returns over last 5 days / same over last
    30 days (NaN if denom <= 0 or window incomplete).
    (d) `F_rsi14`: Wilder RSI(14) on daily closes; if avg_loss==0 → 100 when avg_gain>0,
    50 when both 0.
    (e) `F_va_inside30`: for each completed day d, `inside=1` iff that day's close is
    inside the previous day's value area `lev[d-1,0:2]` ([VAL, VAH] inclusive, NaN if
    prior VA missing); share = mean over the last 30 completed days (full window).
19. **G LONGER VIEW** — no new inputs. Targets 8, 24, 72, 168 and 336 h from
    `unseen_core.build_targets` (forward open-to-open, volatility-scaled, clip ±5; NaN
    when `idx+1+h` is outside the series, never wraps or crosses the end). Purge: 73 h
    for 8/24/72, **337 h for 168 and 336** (training rows `t <= m - 73h` or
    `t <= m - 337h` per target). Signal = mean of the 10 `N()`-standardized series
    `N(ridge_h)` and `N(mean of 5 gbm_h)` for all five h (1-seed: `N(ridge_h)` and
    `N(gbm0_h)`). Everything else unchanged.
20. **H EVERYTHING** — A to F together = 34 columns (6+6+6+3+7+6) appended to the
    window base.
21. **I TREND PARTNER** — candidate **position** = `0.5 * v1_position + 0.5 *
    trend_position` on the same decisions, evaluated with the same `R`, `fu` and cost
    6.5 bps per unit of change of the combined position (`ev.pnl_series`). The plain
    trend position is the 336 h return `pc[i]/pc[i-336] - 1` (series' own pc, NaN before
    336 h) on the 4 h decision grid through the frozen causal percentile (1080,
    min_obs 180) and the 12 rules with the same volatility sizing `av` of that series.
    The "v1" half is the window base position (pred_A_base on A, pred_back_base on S,
    pred_v3 base_dom on B).

## 5. Step 1 (choose) and Step 2 (gates)

22. Eligibility (Step 1), unrounded floats:
    `Sharpe_A >= baseA_Sharpe + 0.05` AND `Sharpe_S >= baseS_Sharpe` (gain >= 0) AND
    `combined_stagnation(candidate) <= combined_stagnation(base)`.
    Combined stagnation ("longest stagnation (days) not longer on the sum of the two
    windows"): per-window daily net series (sum of per-decision net bps by UTC date);
    concatenate the window S daily series then the window A daily series in
    chronological order (no gap days inserted, cumulative PnL not reset between the
    two) and apply the stagnation definition of item 2 to that concatenated sequence.
    Same for base and candidate. This combined-series reading is chosen (stricter than
    summing the two windows' stagnation days, which is reported only descriptively).
    Choose the single eligible candidate with highest mean Sharpe gain
    `(gain_A + gain_S)/2`; ties within 1e-12 broken by fixed order A..I. If none:
    `chosen = None`, verdict NO IMPROVEMENT, Step 2 is not run except the descriptive
    2024-2026 table (all nine candidates on the B schedule + v1, no gates, no fakes, no
    p-value).
23. Step 2 gates (only with a chosen candidate; window B, 5 seeds unless stated):
    - G1: `cand_Sharpe >= v1_Sharpe + 0.10` AND `cand_annual >= v1_annual`.
    - G2: `cand_drawdown <= v1_drawdown`.
    - G3: `cand_stagnation <= 0.90 * v1_stagnation` (at least 10% shorter).
    - G4: 100 circular shifts `k` days, `k` uniform integer in `[30, 2544-30]` (2544 =
      61056/24 days on the full perp hourly axis), with replacement, RNG
      `np.random.default_rng(20261225)` -> `integers(30, 2515, size=100)`; one GBM tree
      seed (seed 1) for real and fakes, ridge unchanged. Feature candidates (A..F, H):
      all added columns rolled together by `24*k` rows on the full 61,056-row hourly
      axis (`np.roll`, NaNs roll), retrained with the B schedule and 1 tree seed, Sharpe
      on B decisions. G: 1-seed G model on B (5 targets); fake rolls the four long-target
      prediction columns (ridge/gbm0 of 168 and 336) by `24*k` rows on the full axis and
      recomputes the same 5-target average signal and its B-decision Sharpe. I: fake
      rolls the full decision-grid (2544*6 = 15,264 decisions) trend position by `6*k`
      decisions; candidate position on B decisions = `0.5*v1_position + 0.5*rolled_trend`;
      Sharpe on B decisions. Real = unshifted. One-sided
      `p = (1 + #{fake Sharpe >= real Sharpe})/101`; pass `p <= 0.05`. No p-value is
      computed or logged before all 100 fake result files exist and validate.
    - G5: annual return after zeroing the 5 best episodes of **each** position
      (`ev.remove_episodes(x, position, n_best=5, n_worst=0)`, episode = maximal run of
      equal `np.sign(position)`): `cand_after5_annual > v1_after5_annual`. "Better" is
      read as annual return, as in V7 C5 / V8 R3.
    - G6: each half `t in [2024-01-01, 2025-07-01)` and `[2025-07-01, 2026-12-15)`:
      conservative reading of "better than v1 in each half" = candidate Sharpe strictly
      greater AND candidate annual not lower than v1 in each half.
    - Verdict: `IMPROVES` = G1..G6 all pass; `PROMISING` = G1, G3 and G4 pass;
      otherwise `NOT CONFIRMED`; `NO IMPROVEMENT` when no candidate was chosen.

## 6. Proofs, order, outputs

24. Causality proof on **both** series for **every** family (A, B, C, D, E, F and H):
    all raw inputs after a date (hourly arrays pc/hi/lo/T/ext/lev/wk/o5 and the hourly
    footprint bucket rows) are replaced by garbage; every family feature before the
    cutoff must be bit-identical (NaN pattern equal, max abs diff 0.0). Efficient code
    is checked against independent brute-force implementations on random hours/days on
    both series (A vwap window, B monthly profile + naked lifetime scan, C break counts,
    D range positions, E stacks/POC/unfinished from the raw `.fp.parquet` of that hour,
    F daily bars and daily indicators). Spot outages (missing minutes and maximal
    intervals > 1 h) are reported as data facts; missing footprint hours stay missing
    (NaN, propagate through full-window rolling), never synthesized.
25. Order enforced in code: protocol hash + byte-identical copy check -> BELOW_NORMAL
    priority verified -> DECISIONS.md copied to the output -> data load + footprint
    hourly bucket cache -> causality proof (all families, both series) + brute-force
    random-hour checks -> reproduction (A base, S base, v1 2024-26, retrained month;
    stop on failure) -> Step 1 (A and S models for the nine candidates, eligibility) ->
    atomic timestamped `selection.json` -> Step 2 (only after a valid selection file;
    if chosen None: descriptive 2024-2026 table only, no fakes, no p-value) ->
    results/tables -> final `DONE`/`FAILED` log line.
26. Outputs in `D:/RTB-Flow/results/multi_signal/final/v13` (new directory); code in
    `scripts/research/btc_multi_signal/final/`. Every write is atomic (temp file in the
    same directory then replace). Resumable: cached prediction parquet reused only when
    readable, full length, expected columns and index; cached fake JSON only when
    `complete is true`, index matches, all fields present and finite. One fit at a time,
    LightGBM `n_jobs=4`, BELOW_NORMAL verified, under 6 GB RAM, no tool cache or scratch
    inside the worktree. Long job run under a restart supervisor copy of `watch_v8.py`
    in the output directory launched with PowerShell `Invoke-CimMethod Win32_Process
    Create`. Every shell command uses a timeout and `</dev/null`.
27. If a bug is found after seeing a result, only the bug is fixed, it is declared here
    with date and reason, and both the buggy and fixed numbers are reported. No feature,
    window, gate, hyperparameter, shift or rule is tuned after seeing results.
    v1 stays frozen; a pass needs independent verification and the owner's approval.

## Correction after a bug found once Step 1 was seen (2026-12-26T03:40Z)

Bug found after the first Step 1/selection and part of the 2024-2026 descriptive
table had been computed. Only the bug is fixed; no feature name, column count,
window, schedule, gate, threshold, shift or rule is changed.

What was wrong: item 11 wrote `d = vol_i * sqrt(24)` with `vol_i` the dimensionless
std of hourly **log returns** (frozen `vol`), and items 13/14/18 then divided
**price** differences (level minus price, USD) by that dimensionless `d`. This is a
unit error: daily volatility in price units must share the price unit. Consequences
observed in the buggy run: every "distance" feature (A distances and 24 h changes,
B monthly and nearest-level distances) was `price_diff / 0.0266` = hundreds of
daily-vol units and therefore saturated at the +/-8 clip (pure sign, value +/-8);
the B count window `5 * d` was 0.133 USD, so the raw count was 0 in all 61,032
finite rows and `B_count5d = Z(raw)` was NaN in all 61,056 rows (the B family
effectively lost its 6th column and H lost that column too). No other family uses
`d`: C, D, E, F, G and I are unaffected; base reproduction is unaffected.

Fix (only the divisor's unit): `d = price * vol * sqrt(24)` with `price = pc[i]`
(the current hour close, known at the hour close) and `vol` the same frozen
trailing 720 h (min_periods 600) std of hourly log returns. This is the same scale
as the frozen reference features `sc = exp(lp) * vol * 24 ** 0.5` in
`stress/features.py` (relative volatility converted at the current price), so
`(level - price) / d` is a distance in current daily-volatility units. The
regression test `test_daily_volatility_and_range_vol_hand` was updated to the
corrected scale for the same reason. The buggy artifacts are kept under
`D:/RTB-Flow/results/multi_signal/final/v13/buggy_dimensionless_d/`
(step1.json, selection.json timestamp 2026-12-26T02:09:33Z, run.log, pred/).

Both numbers (buggy dimensionless d, then fixed price-unit d):
- Buggy Step 1 (all ineligible, chosen None): A: A annual 22.7323 / Sharpe 1.4493 /
  dd 21.7544 / stag 210, S 5.5505 / 0.3788 / 14.7605 / 309, comb 309; B: A 23.6481 /
  1.6312 / 15.5296 / 346, S 16.1224 / 0.8705 / 18.8377 / 287, comb 346; H: A
  20.4227 / 1.3346 / 20.8241 / 199, S 1.2479 / 0.0814 / 20.3024 / 293, comb 293.
  Unaffected candidates equal to fixed run (C 25.0321/1.6600, D 21.6633/1.4752,
  E 24.5923/1.6607, F 23.9722/1.5793, G 22.5425/1.4651, I 15.1123/1.3125 on A; see
  buggy_dimensionless_d/step1.json for full rows).
- Buggy 2024-2026 descriptive rows computed before the stop (5 seeds, B schedule):
  A 18.5427 / 1.2600 / dd 21.0379 / stag 506; B 17.7898 / 1.2176 / 17.9865 / 548;
  C 19.7427 / 1.3134 / 26.1139 / 498; D 20.9246 / 1.4279 / 25.4298 / 554;
  E 18.1075 / 1.2258 / 29.4410 / 559; F 19.4570 / 1.2850 / 21.9644 / 454;
  G 21.2209 / 1.4258 / 26.0542 / 556 (v1 frozen 19.3206 / 1.3163 / 26.2906 / 564).
  The buggy run was stopped while B_H was training, so its H and I rows were not
  computed; they are reported only from the fixed run (I is unaffected).
- The fixed run recomputes data proofs (causality + brute force), features A/B/H,
  Step 1 (all nine candidates), the selection file with a new timestamp, and the
  whole 2024-2026 descriptive table; unaffected cached predictions (C, D, E, F, G)
  are reused because their feature inputs are bit-identical (only d changed).

## Operational note (2026-12-26T05:00Z, no model or result change)

During the fixed run `stress.train.fit_ridge` (sklearn Ridge default cholesky ->
OpenBLAS `safe_sparse_dot`) intermittently livelocked inside the runner for the
`B_H` fit only (reproduced 4400s in the first buggy run, again after the fix, and
in a fresh direct attempt; faulthandler stack: sklearn `_solve_cholesky` ->
`safe_sparse_dot`). Isolated runs of the same frozen `fit_ridge` on the same
`61056x166` float32 matrix, same labels, same 42-month schedule and default BLAS
threads returned in ~1s; the hang is a process-wide threading race, not data.
Workaround, without changing any model, hyperparameter, data or number:
- the missing cached `pred_B_H.parquet` was produced by calling the frozen
  `stress.train.fit_ridge` (alpha 5000, purge 73 h, B months) with the exact
  `B_H` matrix/labels in a separate child process (`ridge_retry_train.py`, ridge
  output `r8/r24/r72` from the frozen function), and the frozen
  `stress.train.fit_gbm` (5 seeds, n_jobs=4, purge 73 h) in the main process;
  the runner then loaded it through the normal cache validation. All other
  candidates trained normally. No number differs from what the runner produces
  when the BLAS call does not livelock (same frozen functions and arguments).
- B_H fixed 2024-2026 descriptive row: 16.0781% / 1.0966 / 15.7021% / 447 days.
- Stage logs and the corrected selection file (timestamp 2026-12-26T03:46:02Z)
  are in the output directory; the 15 s-stall-aware watch copy lives at
  `watch_v13.py` (not needed once the study reached DONE).
