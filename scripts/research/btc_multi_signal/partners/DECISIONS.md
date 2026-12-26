# V14 partner strategies — interpretation choices

Written 2026-12-26 (UTC), after the protocol sha256 check
(`20a25a3760f2b95fe181200bf54a35c02e399578d8a9e1747120845fe602dc23`, matching the second line of
`D:/RTB-Flow/results/multi_signal/PROTOCOL_V14_PARTNERS.sha256`, first line
`2026-12-26T10:44:36Z`), after the byte-identical copy to
`scripts/research/btc_multi_signal/reference/PROTOCOL_V14_PARTNERS.md`, and **before computing
any return number of this V14 study**. Ambiguous points are resolved below; where two readings
exist the one that does not favour the partners is chosen and called out. Nothing below is changed
after seeing any V14 result.

## 0. Paper read for P1 (source of the published rules)

The paper was read directly from the PDF at
`https://concretumgroup.com/wp-content/uploads/2026/02/Catching-Crypto-Trends.pdf` (HTTP 200,
1,248,061 bytes; no dedicated web tool exists in this harness, so the PDF was fetched over HTTP
and its text extracted with the local `pdftotext`; page numbers below are the paper's **printed**
page numbers, PDF page = printed page + 1). Reference: Zarattini, Pagani, Barbon (2025), "Catching
Crypto Trends: A Tactical Approach for Bitcoin and Altcoins", SSRN 5209907. Key quoted rules:

- **Long-only (p. 3):** "Throughout the analysis, we restrict attention to a long-only
  implementation of the trend-following model."
- **Lookbacks (p. 10):** "we evaluate strategy performance across a range of look-back periods:
  specifically, 5, 10, 20, 30, 60, 90, 150, 250, and 360 days."
- **Entry / trailing exit (pp. 7–8):** DonchianUpper_t^n = max{Close_t, ..., Close_{t-n+1}},
  DonchianLower_t^n = min{Close_t, ..., Close_{t-n+1}}, DonchianMid_t^n = 0.5*(Upper+Lower).
  "as soon as the closing price hits the upper boundary of the Donchian Channel, a new long
  position is established. Each position is then maintained until the first closure below a
  trailing stop which is updated daily according to the following formula
  `TrailingStop_{t+1}^n = max{TrailingStop_t^n, DonchianMid_t^n}` … we never allow the trailing
  stop to be updated downward." Footnote 3 (p. 8): "For newly opened positions, the initial
  trailing stop is set equal to the midpoint of the Donchian Channel at the time of entry."
  Binary signal (p. 10): `1 if Close_t = DonchianUp_t^(n); 0 if Close_t <= TrailingStop_t;
  Pos_{t-1}^n otherwise`.
- **Sizing (pp. 8–10):** paper `w_t = 25% / sigma_t` with `sigma_t` "the 90-day annualized
  volatility of the returns of the underlying asset computed on day t", and "we do not allow the
  allocation to exceed 200%"; ensemble weight `w_t^n = min(0.25, 200%/sigma_t) * Pos_t^n`,
  `w_t^Combo = (1/N) * sum_i w_t^{n_i}` over the nine lookbacks, return
  `ret_t^Combo = w_{t-1}^Combo * ret_t^asset` (p. 10). **Protocol-mandated deviations**: the
  protocol replaces this sizing with `size min(1, 20%/30-day volatility)` and costs with 6.5 bps
  per unit of trade change plus funding; those protocol numbers govern.
- **Rebalancing threshold (pp. 14–15):** "the portfolio is only re-balanced if the difference
  between the current and target allocation exceeds 20%"; "The threshold mechanism is applied
  only to the second case (i.e. volatility-induced rebalancing) while any signal-based
  adjustments, such as a fresh breakout or trailing stop event, result in an immediate position
  update regardless of the threshold." Paper results are "net of a transaction cost of 10 basis
  points" and the 20% threshold (p. 15).

P1 deviations and exact readings (fixed before results):
1. Nine lookbacks exactly {5,10,20,30,60,90,150,250,360}, equal-weight average of the nine binary
   long signals, long only, daily bars of `pc` (UTC daily close = last hourly `pc` of the day).
   Decision at the daily close (midnight row `t.hour == 0`, `pc` at that row) fills at the
   minute-5 open of the next hour (`o5[idx+1]`), consistent with the frozen execution rule; the
   return of the held weight is the next day's `period_returns_funding` (o5 fill to next midnight
   o5 fill) net of `funding` and 6.5 bps per unit of weight change.
2. Entry on `Close_t >= DonchianUp_t^n` (the printed `=` is the same condition because
   DonchianUp includes Close_t); exit on `Close_t <= TrailingStop_t`; entry takes precedence;
   trailing stop starts at `DonchianMid_t` on the entry day, then updates as
   `max(stop_t, Mid_t)` only while long; flat days have no stop and a new entry resets the stop to
   the entry-day midpoint (footnote 3).
3. Sizing: `sigma_t` = sample std (ddof=1) of the last 30 daily log returns up to and including
   day t, annualised by `sqrt(365)`; target 20%, cap 100%:
   `raw_weight_t = (fraction of the nine lookbacks long) * min(1, 0.20 / sigma_t)`.
4. Rebalance threshold 20%: because the paper does not say whether the 20% is absolute or
   relative, I apply it **relative to the current weight**:
   `abs(target - current) > 0.20 * current` (strict `>`). This is the more conservative reading
   (an absolute 20-percentage-point band would rebalance less and cost less, favouring P1).
   The threshold applies only when the nine-lookback signal state (the vector of nine 0/1
   positions) is unchanged from the previous day; any change in that state (breakout or trailing
   stop in any lookback) rebalances immediately to the target, as published.
5. Warm-up: P1 is flat until all nine lookbacks and the 30-day volatility have full history (no
   partial averages of fewer lookbacks). On the 2018-2019 spot series this delays the first
   possible position to about 2018-08-11/12; on the perpetual series 2020-01-01 onward all
   lookbacks exist at 2021-01-01.
6. P1 standalone metrics use the daily decision grid with annualisation 365 periods/year
   (`annual = mean(x)*365/100`, `Sharpe = mean/std*sqrt(365)`, population std as in frozen
   `evaluate.stats`), costs 6.5 bps per unit change (prepend 0 at window start), funding included
   on perpetual periods (F=0 on spot), drawdown from the daily cumulative net PnL, stagnation in
   days from daily sums. Trades/WR/PF use the frozen episode convention (`mgmt_core.trade_records`
   / `trade_stats`) on the daily grid.

## 1. General data, windows, reproduction, grids

7. Read-only inputs: `D:/RTB-Flow/results/multi_signal/{hourly.npz,dom_hourly.parquet,
   pred_real.parquet,pred_v3.parquet}`, `unseen/v9/hourly_spot.npz` and
   `unseen/v9/pred/pred_back_base.parquet`, `improve/v7`, `final/v13`; and
   `D:/RTB-Flow/results/research_data/btcusdt/{funding_rates_2020_2026.json,
   spot_klines_1h.parquet}`. No input file is edited. Code reuse by import, unmodified:
   `stress/{evaluate,pipeline,features,train}.py`, `improve/improve_core.py`,
   `unseen/unseen_core.py`, `final/final_core.py` (which imports `management/mgmt_core.py` and
   `drought/drought_core.py`) and `response` (for `watch` pattern only). No file in those
   directories is edited. The new pure module is `partners/partners_core.py`; the runner is
   `partners/run_v14.py`.
8. Windows and bases (reproduction target in brackets, tolerance 0.02 on annual, Sharpe,
   drawdown; stagnation exact 564 for v1; trade counts 171/192/221 checked and reported):
   - 2021-2023: `pred_real.parquet`, `pipeline.signal_real(Q,'all')`, `hourly.npz`, 4 h
     decisions `t.hour % 4 == 0`, `t in [2021-01-01, 2024-01-01)` (21.837%, Sharpe 1.469;
     published exact from V12 21.837/1.4692/15.276, 171 trades).
   - 2018-2019: `unseen/v9/hourly_spot.npz`, `pred/pred_back_base.parquet`,
     `pipeline.signal_v3(Q,'back_base')`, `t in [2018-02-01, 2019-12-29)` (20.68%, 1.265;
     exact from V12 20.683/1.2651/11.323, 192 trades). Stop 2019-12-29 exclusive is the canonical
     V9 exam window (includes decisions on 2019-12-28); this is required by the declared values.
   - 2024-2026: `pred_v3.parquet`, `pipeline.signal_v3(Q,'base_dom')`, `hourly.npz`,
     `t in [2024-01-01, 2026-12-15)` (19.3206%, Sharpe 1.3163, drawdown 26.2906%, stagnation 564
     days, 221 trades).
   - Retrained month: rebuild `base_dom` for 2024-01 with `stress.train.fit_ridge/fit_gbm`
     (alpha 5000, 5 seeds, purge 73 h, odd rows, `ok_mask_for`) and require max abs difference on
     all 18 `base_dom|h|ridge` / `base_dom|h|gbm0..4` columns vs `pred_v3` <= 1e-9.
   - Any mismatch stops the program before Step 1 (reproduction first).
9. Grids. Frozen 4 h grid: hourly rows with `t.hour % 4 == 0`, decision at hour close fills at
   `o5[idx+1]` (minute-5 open). Hourly grid for P2/P3/P4/P5: every hourly row `t in window`,
   decision at hour close fills at `o5[idx+1]`, period to the next hourly fill; returns/funding
   via `evaluate.period_returns_funding(z['o5'], z['F'], idx, nx, offset=1)` with
   `nx = [idx[1:], i1]`. Every hourly partner uses the same frozen helper (cost via
   `evaluate.pnl_series(p, R, fu, cost_bps=6.5)`), so funding and cost conventions are frozen.
   Hourly standalone annualisation: `AN=8760` (365*24); drawdown from cumulative hourly bps,
   stagnation from UTC daily sums of hourly net PnL (`mgmt_core.stagnation_days`). P1 daily grid
   uses `AN=365`.
10. Daily results (for correlation, scaling, stagnation): sum net PnL (bps) by UTC calendar date
    of the decision timestamp `t_dec` (same as frozen `metrics.py` daily resampling). v1 daily
    result on 2021-2023 is the daily sum of its frozen 4 h net PnL; on 2018-19 of its frozen V9
    backcast 4 h net PnL; on 2024-2026 of frozen v1 4 h net PnL. Partner daily result is the daily
    sum of its native net PnL. Correlation is Pearson on the common UTC dates of the period
    (population/standard Pearson `numpy.corrcoef`); fewer than 2 dates or zero variance gives NaN
    (fails eligibility). "net return >= 0 on 2018-2019" is read as annualised net return >= 0
    (identical sign to total net PnL, same statement).
11. Trades / WR / PF: maximal runs of consecutive native decisions with the same non-zero sign of
    the partner position (`mgmt_core.trade_episodes`, sign of `round(p,10)`; zero is its own sign
    and splits runs). Episode PnL and PF use the frozen `mgmt_core.trade_records` /
    `trade_stats` convention on the native R/fu/position (entry + internal changes + exit cost
    charged inside each episode, 6.5 bps per unit); trades = number of episodes; WR = share with
    PnL > 0; PF = sum wins / |sum losses| (n/a if no losing episode). P6 is always on: one episode
    from start to end (trades = 1; PF n/a because there is no losing trade in a single episode);
    P6's net PnL is its 40% carry net of its declared round-trip cost.

## 2. P2 — FAST MODEL

12. Inputs: 101 columns (`Bp` = 88 flow + 13 positioning/funding from
    `stress.features.build_features`, no DOM) on 2021-2023; 132 columns (`Bp` + 31 `Dm` DOM) on
    2024-2026. For the 2018-2019 spot exam ("trained once on 2020-2023 as in V9"), both training
    on perpetual 2020-2023 and application to spot use the 88 flow columns `A` (spot has no
    funding/OI data and V9's backcast base also used `A`); this is a declared reading of
    "v1's own inputs" for that exam. Spot features use only spot inputs via
    `unseen_core.build_flow_features`; column set/order asserted equal to `A`.
13. Same learners and seeds as frozen v1: Ridge `alpha=5000` on `np.nan_to_num(float32 matrix)`;
    LightGBM `stress.train.FROZEN_GBM` with `random_state=1..5` (5 seeds), `n_jobs=4`, one fit at
    a time; predictions per horizon are `ridge_h` and `gbm0..4_h`.
14. Targets 1, 2 and 4 hours: `ent = o5.shift(-1)`,
    `Y_h = clip(log(ent.shift(-h)/ent)/(vol*sqrt(h)), -5, 5)` with
    `vol = log(pc).diff().rolling(720,min_periods=600).std()` on the same series (this makes the
    target start at the minute-5 fill of the decision hour and end h hours later). Purge 5 h.
15. Training: monthly walk-forward (`month_starts` = 2021-01-01..2023-12-01 for the 2021-2023
    exam; 2024-01-01..2026-12-01 for the 2024-2026 exam), training rows `ok` = finite target &
    grid index > 2200 & `ret168` finite (`stress.features.ok_mask_for`), odd rows
    (`np.arange(n) % 2 == 0`), and `t <= m - purge`; test rows `m < t <= m + MonthBegin`; months
    with fewer than 1000 training rows skipped (frozen `train.py`). No weeks before the exam
    start are used to warm up: predictions of that exam begin in its first month, so the N-scaling
    and percentile naturally warm up inside the window (declared; this avoids giving P2 extra
    pre-window history).
16. Signal: mean over horizons of `N(ridge_h)` and `N(mean_seeds(gbm_h))`, where
    `N(x) = x / x.rolling(1440, min_periods=168).std()` on the series' own hourly prediction
    series (NaN propagates and is ignored by the percentile as in frozen `causal_percentile`).
17. Decisions every hour. Causal percentile `evaluate.causal_percentile(signal, window=4320,
    min_obs=180)` computed on the full hourly score series of that exam (180 days = 4320 hourly
    scores, strict `<`; minimum observations 180 as frozen), reindexed onto the window's hourly
    decisions. Position sizing `a_i = min(1, 0.2/av_i)` where `av_i` is the frozen hourly
    `pipeline.vol_scale(z) = rolling_std_720(hourly log returns)*sqrt(8760)` at the decision hour.
    The same 12 fixed rules: entries 0.80/0.85/0.90/0.95 x exits 0.40/0.50/0.60, each rule state
    updated as frozen `evaluate.rule_position` on the hourly percentile.
18. Forced exit: applied **per rule**. For rule r, a "new entry signal" at hour i is the entry
    side condition `u >= E` when the rule is or tries to be long, or `u <= 1-E` when short
    (tracked as the last hour any such entry-side threshold event happened on that side). If the
    rule is long and `i - last_long_signal >= 24`, or short and `i - last_short_signal >= 24`,
    the rule's position is forced to 0 at decision i (this includes hours where the new signal
    happened 24 h earlier). At the entry hour itself the signal fires, so the timer starts there.
    Re-entry is possible at the next hour a rule entry condition fires. The P2 position is the
    mean of the 12 rule positions. (This is the literal "after 24 hours without a new entry
    signal"; it is stricter for the partner than counting only state transitions.)
19. Execution/cost/funding: hourly decisions at hour close fill at `o5[i+1]`; R/fu from the
    frozen hourly `period_returns_funding` (offset 1); cost 6.5 bps per unit of position change
    each hour (including the 12-rule mean changes). Standalone annualisation 8760.
20. 2018-2019 backcast: train once on perpetual 2020-2023 (`t <= 2024-01-01 00:00 - 5 h`, ok
    mask with `ret168` finite from `A`, index > 2200, odd rows, using the 88 flow columns `A` as
    declared in item 12); apply the fitted models to the full spot 88-column matrix; N-scaling, percentile
    and `av` are computed from the spot series' own hourly scores/prices; evaluation window
    `[2018-02-01, 2019-12-29)` on the spot hourly grid with `F=0` (no funding).

## 3. P3 — REVERSAL

21. 4-hour return at hour close i: `r4_i = pc[i]/pc[i-4] - 1` (simple return, full series own
    `pc`). Sigma_i = `pandas` trailing 720-hour sample std (ddof=1) of `r4` up to and including
    hour i (30 days of hourly samples); trigger if `abs(r4_i) > 2*sigma_i` (strict "exceeds").
22. On a trigger, take the opposite side: short (-1) if `r4_i > 0`, long (+1) if `r4_i < 0`,
    full size ±1, held for exactly 4 hourly periods (decisions i, i+1, i+2, i+3; entry fill
    `o5[i+1]`, flat from decision i+4), checked hourly, one position at a time (triggers while a
    position is active are ignored; mutations allowed at the next decision after it expires).
    Warm-up: no trigger until 4 prior hours and 720 finite sigma samples exist. Costs 6.5 bps per
    unit change (entry and exit), funding included, annualisation 8760. Applied directly on the
    2018-2019 spot series (shorting assumed possible, no funding, as in V9's stated limitation).

## 4. P4 — NIGHT WINDOW

23. Long 1 from 21:00 to 23:00 UTC every day: decision rows with `t.hour in {21, 22}` are long
    (+1), all other hours flat (decisions at hour close, so the long runs from the 21:05 UTC fill
    to the 23:05 UTC fill = two hourly return periods), checked hourly, on each series' own data.
    Costs 6.5 bps on the entry and exit change per day, funding included on perpetual periods,
    annualisation 8760. Applied directly to 2018-2019 spot as well.

## 5. P5 — SIDEWAYS SPECIALIST

24. Same hourly machinery as P2 (items 16–19): same learners/seeds (Ridge alpha 5000, 5 GBM
    seeds), N-scaling 1440/168, causal percentile window 4320 hourly scores with min_obs 180,
    the same 12 rules, same per-rule forced exit after 24 h without a new entry-side signal,
    position = mean of 12 rules, hourly fills, 6.5 bps per unit change, funding, annualisation
    8760. Inputs: 101 columns on 2021-2023, 132 on 2024-2026, 88 flow on the 2018-2019 backcast
    (item 12). Target: 8 hours (`Y_8` as in item 14). Purge: 9 h = target horizon + 1, the causal
    analogue of P2's declared 5 h for 4 h targets (the protocol fixes 5 h only for P2; 9 h is the
    smallest purge that keeps an 8 h label before month start).
25. Sideways flag (hourly, on the series' own `pc`): 10-day trend efficiency
    `ER_i = |log(pc[i]/pc[i-240])| / sum_{j=i-239..i} |log(pc[j]/pc[j-1])|` (NaN if insufficient
    history, non-finite/non-positive prices or zero denominator; matches `drought_core.er_at`);
    flag at hour i is true iff current ER is in the **bottom third** of its previous 180 days =
    the previous 4320 hourly ER values, all 4320 required finite, and
    `(#previous < current)/4320 < 1/3` (strict, as `drought_core.is_bottom_fraction`). Warm-up
    upward of 190 days before the first possible flag.
26. Training rows for P5 are additionally restricted to flagged hours (`ok & flag`), monthly
    walk-forward with the same months and odd rows as P2, test rows as P2 (the model predicts
    every hour). In evaluation P5 may trade only in flagged hours: at non-flagged decisions the
    12 rule states are forced to 0 and final position is 0 (no entry and no hold outside flagged
    hours); rules run only in flagged hours. The percentile itself is computed on all hourly
    scores of the series (same percentile as P2), not only flagged hours. 2018-2019 backcast:
    trained once on perpetual 2020-2023 flagged hours (`t <= 2024-01-01 - 9 h`), applied to all
    spot hourly features, and allowed to trade only at spot flagged hours.

## 6. P6 — FUNDING CARRY

27. Long spot and short perpetual in equal size, always on, 40% of capital. Both legs are valued
    at the **same timestamps**: spot 1 h close aligned to the hourly decision timestamps `t`
    (`improve_core.align_klines_to_decision`; spot close of the hour ending at `t[i]`) and
    perpetual `pc` at the same `t[i]`. Data fact: `spot_klines_1h.parquet` has 31 missing hourly
    klines in 2020-2023 (17 in 2020, 13 in 2021, 1 on 2023-03-24; none in 2022 and none in
    2024-2026); missing hours are forward-filled with the last known spot close (past-only, no
    future price used) before computing P6 returns. Hourly per-unit-size return:
    `unit_i = (R_spot_i - R_perp_i)*1e4 + fu_i`, with
    `R_spot = spot[i+1]/spot[i]-1`, `R_perp = perp[i+1]/perp[i]-1` (close-to-close over the same
    hour for both legs) and `fu_i` the frozen hourly funding of `period_returns_funding` (in bps;
    funding sign: positive funding is paid by longs to shorts, so the short perpetual leg
    receives `+size*fu`, matching frozen `-p*fu` with `p=-size`). P6 net at size s=0.40:
    `x_i = 0.40 * unit_i`, minus `15 bps * s` at entry (first decision) and `15 bps * s` at exit
    (last decision), i.e. 0.30% of size round trip for both legs spread entry/exit (declared
    reading of "0.30% of size for the round trip of both legs": size = each leg's notional =
    40% of capital, total 12 bps of capital per round trip, 6 bps at each end).
28. P6 exists only where perpetual and funding data exist (2021-2026); 2018-2019 has no perp /
    funding data, so P6 is n/a there. Standalone annualisation 8760; metrics on the hourly net
    series; trades=1, PF n/a (item 11). Eligibility (protocol P6 clause): net positive in each
    calendar year 2021, 2022, 2023 (`annual_return_year > 0` strict, at its fixed 40% size, net
    of costs). The general directional eligibility criteria are not applied to P6 because the
    protocol gives it its own rule and it has no 2018-2019 data; correlation with v1 is reported
    descriptively only.

## 7. Step 1 eligibility and selection

29. Each directional partner P1–P5 alone: on 2021-2023 and on 2018-2019 (each on its own native
    grid, its own series; P2/P5 backcast as declared). Eligible iff all three hold, unrounded:
    (a) net Sharpe on 2021-2023 `>= 0.5`; (b) net annual return on 2018-2019 `>= 0`; (c) daily
    Pearson correlation with v1's daily result on 2021-2023 `<= 0.3`. NaN fails. Boundaries are
    inclusive as written. P6 eligibility: net positive every year 2021-2023.
30. Selection payload (written atomically with UTC timestamp via
    `improve_core.write_selection` before any Step 2 number; `chosen` = sorted list of eligible
    partners, or null): `{eligible: {P1..P6 booleans}, directional: [...], p6: bool,
    chosen: [...]|null, timestamp:...}`. Step 2 is invoked only via
    `improve_core.run_after_selection(selection_path, ...)`, which checks the timestamped file.
31. If no partner is eligible → verdict **NO PARTNER FOUND**, and the rest (all 2024-2026 tables,
    pairs, descriptives) is descriptive only; no gates are evaluated. If at least one eligible,
    Step 2 runs once on 2024-01-01..2026-12-15.

## 8. Portfolio rule (Step 2, fixed before results)

32. Composition: v1 at full size (frozen 4 h position `q_v1` on 2024-01-01..2026-12-15, frozen
    R4/fu4 and 6.5 bps costs, reproducing 19.3206/1.3163/26.2906/564) **plus every eligible
    directional partner**, each scaled; P6 added on top only if eligible. Ineligible partners are
    never included.
33. Time alignment: everything is simulated on the Step 2 hourly grid (`H_idx`, 1079 UTC days ×
    24 = 25896 hourly rows; `4 h` blocks aligned to `t.hour%4==0`, `V_idx` 6474 rows). v1's
    position is constant within each 4 h block (`u_v1[4b..4b+3] = q_v1[b]`). Each partner's
    native hourly position is placed on the same hourly rows; P1's daily weight decided at the
    midnight close row is held constant over the 24 hourly rows of that date (the midnight
    decision's fill is the 00:05 open). The portfolio's 4 h net PnL series is
    `X_port[b] = x_v1_frozen_4h[b] + sum_{h in block b} (sum_p partner_net_p[h] + P6_net[h])`;
    v1's own contribution stays exactly the frozen 4 h `pnl_series` so the v1-alone baseline is
    exactly the published v1 metrics. Metrics on `X_port` use `AN=2190`, `evaluate.stats` and
    `mgmt_core.stagnation_days` at the 4 h decision timestamps `t[V_idx]`.
34. Scale factors: for each eligible directional partner, daily net PnL series over the Step 2
    window (its standalone daily result, 1079 days, aligned by date) and v1's daily net PnL
    series over the same dates. At each UTC day d, using **strictly prior** completed days
    d-90..d-1 only (past data only): `sigma_v1 = std(ddof=1)`, `sigma_p = std(ddof=1)`; scale
    `s_p(d) = clip(0.5 * sigma_v1 / sigma_p, 0, 2)` if at least 90 finite prior days and both
    sigmas finite and > 0; otherwise 0. The first 90 days of Step 2 therefore have scale 0 (no
    cross-window history is imported; declared as the self-contained, causal reading). The scale
    is constant over the 24 hours of day d. `v_p[h] = s_p(day(h)) * u_p[h]` (pre-cap scaled
    partner exposure).
35. 100% net exposure cap: at each hour, `net_raw[h] = u_v1[h] + sum_p v_p[h]`. If
    `abs(net_raw[h]) > 1` strictly, all partner exposures are reduced by the same factor
    `lambda_h` in [0,1] so that `u_v1 + lambda * sum_p v_p = sign(net_raw) * 1.0`, v1 left
    untouched; otherwise `lambda_h = 1`. Final post-cap partner exposure `f_p[h] = lambda_h *
    v_p[h]`. (`|u_v1| <= 1` so lambda is always in [0,1].) The cap applies to the signed net
    exposure, as the protocol says; costs are **not** netted across partners (item 36).
36. Costs per partner before netting: each partner pays 6.5 bps per unit of change of its own
    final post-cap exposure `f_p` at every hour, including changes caused by its own signal, by
    the daily scale factor or by the cap: `cost_p[h] = 6.5 * |f_p[h] - f_p[h-1]|` with
    `f_p[-1] = 0` (entry cost at the window start included; this is the less favourable reading
    — offsetting partner trades are charged separately, never netted). Partner hourly net PnL:
    `partner_net_p[h] = f_p[h]*(R_h[h] - fu_h[h]) - cost_p[h]` where `R_h/fu_h` are the frozen
    hourly `period_returns_funding` on `H_idx` (offset 1).
37. P6 in the portfolio (only if eligible): at each hour, perpetual positions are margined at
    100% of notional (no leverage is specified by the protocol; fully collateralised is the
    strictest reading). Gross directional perpetual exposure
    `D[h] = |u_v1[h]| + sum_p |f_p[h]|`. P6 size `s6[h]` (spot notional = short perp notional =
    fraction of capital) is the largest value in [0, 0.40] satisfying spot value `s6` plus margin
    `D[h] + s6` fitting in capital with a 20% buffer, i.e. `2*s6 + D[h] <= 0.80`:
    `s6[h] = clip((0.80 - D[h])/2, 0, 0.40)`. With no directional positions this gives exactly
    0.40 and total 0.80, matching the standalone 40%. P6 hourly contribution
    `P6_net[h] = s6[h] * unit_h[h]` (cents: bps of capital) minus its round-trip cost, charged
    as `15 bps * s6[first]` at the first hour and `15 bps * s6[last]` at the last hour (same
    0.30% of size round trip convention as item 27; margin-driven size changes are not charged
    as extra round trips, declared). P6 is added on top and is not part of the 100% net cap.
    If P6 is the only eligible partner there are no directional partners: `D[h] = |u_v1[h]|`,
    same formula.
38. Double cost (G7): rebuild the portfolio with partner trading costs doubled (13 bps per unit
    change of each partner's final exposure and P6 round-trip cost 30 bps of size per side =
    0.60% of size round trip); v1's own 6.5 bps costs are unchanged; positions, scale, cap and
    margin are unchanged.

## 9. Step 2 gates, verdict boundaries

39. All gates use unrounded values, inclusive unless written strict; v1 baseline = frozen 4 h
    v1 on the same window (reproduced: annual 19.3206%, Sharpe 1.3163, DD 26.2906%, stagnation
    564 days, 221 trades).
    - **G1** annual return not lower: `annual_port >= annual_v1`.
    - **G2** Sharpe at least 0.15 higher: `sharpe_port >= sharpe_v1 + 0.15`.
    - **G3** longest stagnation at least 25% shorter:
      `stag_port <= 0.75 * stag_v1` (inclusive; stag in whole days).
    - **G4** maximum drawdown not larger: `dd_port <= dd_v1`.
    - **G5** not luck. With at least one eligible directional partner: 2,000 **joint** circular
      shifts of the directional partners' positions by at least 30 days. Fixed seed 20261225 and
      draws fixed before any fit in `plan.json`: `k_j ~ Uniform{30, ..., n_days-30}` integer
      days (n_days = 1079 UTC days in Step 2; inclusive) drawn with replacement in one
      `np.random.default_rng(20261225).integers(30, n_days-30+1, size=2000)` call. For draw j all
      eligible directional partners' pre-cap scaled hourly exposures `v_p` are circularly rolled
      together by `24*k_j` hourly rows within the 25896-row window; v1 and P6 unit returns are
      not rolled; the cap, margin/P6 size, per-partner costs and 4 h aggregation are recomputed
      exactly as item 32–37 on the rolled exposures; the statistic is the resulting 4 h portfolio
      Sharpe. Each fake result is written atomically to `fakes/fake_NNN.json` (complete flag,
      timestamp, k, sharpe) and reused on resume only if complete and finite; p-value is computed
      only when exactly 2,000 valid fakes exist, using `unseen_core.p_value_complete(obs,
      fake_sharpes, 2000)`: `p = (1 + #{fake_sharpe >= observed})/(2000+1)`, pass `p <= 0.05`.
      No p-value key is logged before all 2,000 complete (`unseen_core.assert_no_early_p_value`).
      If P6 is the only eligible partner: G5 is instead P6's standalone net annual return
      > 0 (strict) in each calendar year 2024, 2025 and 2026 (at its 40% size, net of declared
      costs).
    - **G6** better Sharpe than v1 in each half: halves by decision timestamps
      H1 = `[2024-01-01, 2025-07-01)`, H2 = `[2025-07-01, 2026-12-15)`; require
      `sharpe_port(H1) > sharpe_v1(H1)` AND `sharpe_port(H2) > sharpe_v1(H2)` (strict both).
    - **G7** with double cost on partner trades the Sharpe is still above v1's: using the item 38
      rebuild, `sharpe_port_doublecost > sharpe_v1` (strict).
40. Verdict: if no partner eligible → **NO PARTNER FOUND** (no gates). Otherwise:
    **IMPROVES** iff G1..G7 all pass; **PROMISING** iff G2, G3 and G5 all pass (regardless of
    the others); otherwise **NOT CONFIRMED**. A pass is only a candidate needing independent
    verification and new data; v1 stays frozen and is not modified.

## 10. Descriptive analyses and proofs (never used to choose or gate)

41. Step 1 table: every partner alone on each period where data exist (2018-2019, 2021-2023,
    2024-2026): annual return, Sharpe, max drawdown, longest stagnation (days), trades, profit
    factor, correlation with v1's daily result on the same window, eligible or not (and which
    condition fails). For P6 on 2018-2019: n/a (no perp/funding data). P6 correlation reported
    descriptively.
42. Every partner and every pair on all periods: pair = equal-weight 50/50 blend of the two
    partners' **daily net PnL series** on the common window dates, `0.5*x_a + 0.5*x_b` (each at
    its standalone size, costs already inside each series, no cross-netting); metrics on the daily
    blend with `AN=365` and stagnation days on the blend's daily series; P6 pairs use P6's 40%
    standalone net daily series; pairs involving P6 on 2018-2019 are n/a. Never used to choose.
43. Average time under water: for a daily net PnL series, define an underwater day as one whose
    cumulative sum is strictly below the running peak (the stagnation definition); spell =
    maximal run of consecutive underwater UTC days; report the mean spell length in days across
    all spells in the window (including a terminal open spell) and also the fraction of days
    under water. Computed for each partner, v1 and the portfolio on each period.
44. Portfolio stagnation at the volatility of v1: take the portfolio's daily net PnL series on
    the period and multiply it by `std(v1_daily)/std(portfolio_daily)` (ddof=1, full period, a
    positive constant) so its daily volatility matches v1's; report its stagnation days (a
    positive rescaling leaves the below-peak day runs unchanged; the check is reported to
    demonstrate that) and the volatility-matched annual return. Never used to choose.
45. Causality (before Step 1, for every partner; program stops if any fails): garbage-future
    test on real data. On the perpetual series, perturb all raw hourly inputs strictly after a
    cutoff (e.g. 2025-06-01 for 2024-2026 and 2022-07-01 for 2021-2023: multiply `pc`,`o5` by
    fixed factors, alter `hi`,`lo`,`T`,`ext`,`lev`,`wk`,`F`,`M`; on the spot series perturb after
    2019-03-01): rebuild features/targets; require every feature/target row strictly before the
    cutoff to be identical (NaN pattern and max abs diff 0.0); for P2/P5 additionally verify the
    monthly training mask of any month whose test rows are before the cutoff only uses timestamps
    <= m - purge (unchanged inputs → identical deterministic fit; a small single-month ridge/
    GBM refit check confirms identical predictions before the cutoff); then verify for every
    partner P1–P6 that positions/weights and net PnL of periods fully before the cutoff are
    bit-identical when future data are garbage. P4 depends only on time and is checked
    unchanged. Synthetic unit tests in `backend_nautilus/tests/analysis/
    test_multi_signal_partners.py` cover the same causality properties for each primitive.
    For P2/P5 on the 2018-2019 spot exam the backcast training deliberately uses 2020-2023
    perpetual data (V9 design, declared in item 20/26); the spot garbage-future test perturbs
    spot data after the 2018-2019 cutoff only and verifies spot features/scores/positions/PnL
    before it are unchanged.
46. Order enforced in code: hash/copy check + priority verified + DECISIONS + plan saved BEFORE
    first fit → reproduction (base windows + one retrained month) → features and causality proofs
    → Step 1 (all partners, all in-sample periods, eligibility) → atomic timestamped
    `selection.json` via `improve_core.write_selection` → Step 2 only via
    `improve_core.run_after_selection` (portfolio, G1–G7, G5 fakes, p only after 2000) →
    descriptives → results. Any reproduction/causality failure stops. Outputs under
    `D:/RTB-Flow/results/multi_signal/partners/v14/`: JSON/markdown, `pred/` caches, `fakes/`,
    `run.log`, `watch*.log`, copies of DECISIONS/RESULT; all writes atomic (temp in same dir then
    replace). Cached predictions reused only when length, columns and config meta match.
47. Operations: research venv `D:/RTB-Flow/results/multi_signal/venv/Scripts/python.exe -X utf8
    -B`; below-normal priority set and verified (logged 0x4000); LightGBM `n_jobs=4`, one fit at
    a time, under 6 GB RAM; Ridge fits run in a child process with a timeout and retry (OpenBLAS
    livelock workaround; the identical frozen `stress.train.fit_ridge` is called), GBM fits with
    the frozen `fit_gbm`; detached restart supervisor `partners/watch_v14.py` with stall timeout
    launched with PowerShell `Invoke-CimMethod Win32_Process Create`. No commit, build, install,
    `.env`, Cribado-hashed file, other worktree or running process touched.

## Honesty note

No rule, threshold, feature, target, cost, window, cap, gate, seed, shift or verdict is changed
after seeing any V14 result. Any later bug found is fixed alone, declared here with date/reason
and both the buggy and fixed numbers. 2024-2026 has been seen many times and P6/P1 are not blind
ideas (protocol's known-before note); a pass only yields a candidate needing independent
verification and new data; nothing is adopted automatically.


## Corrections before any result (2026-12-26, pre-result harness prep)

- Priority verification harness fix: the first launcher attempt logged below-normal priority as
  unverified because the ctypes calls used default 32-bit handle types (`SetPriorityClass`
  failed, class 0x0). The runner was fixed to declare `HANDLE`/`DWORD` argtypes so the existing
  BELOW_NORMAL setting and its verification work; no study rule, window, gate, feature or
  prediction was involved and no return number had been computed (the run stopped at the data
  load assert on missing spot hours before reproduction).
- Spot 1 h outages: the 31 missing spot 1 h klines noted in item 27 are forward-filled (last
  known close, past-only). None occur in 2024-2026 (the Step 2 window); in 2021 there are 13
  missing hours (P6 2021-2023 evaluation). No rule, window or gate changed.


## Correction after a harness bug (2026-12-26T11:26Z)

After reproduction, causality, Step 1, the timestamped selection and Step 2 had completed and
been saved (`step1.json`, `selection.json`, `step2.json`), the run stopped in the descriptive
stage with `KeyError('step1')`: the runner never stored the Step 1 result dict in memory (and the
Step 1 cache branch returned early before rebuilding the in-memory partner daily series needed by
descriptives). Only that harness wiring was fixed: `MEM["step1"]` is assigned and Step 1 is
always recomputed from the cached predictions (no fit re-run needed); the same cached-resume
wiring also required calling `build_or_load_features()` after the cached reproduction stage
before Step 1/causality (it had been invoked only inside the non-cached reproduction retrain).
No rule, feature, model,
target, cost, window, cap, gate, seed, shift or selection logic changed. The pre-fix outputs are
kept in `D:/RTB-Flow/results/multi_signal/partners/v14/pre_fix_descriptive_bug/`; the Step 1 and
Step 2 numbers there and in the completed rerun are identical (deterministic caches; e.g. verdict
NOT CONFIRMED, selection P6 only, portfolio 2024-26 annual 21.1252% / Sharpe 1.4396, P6 G5 years
4.7415 / 2.0656 / 1.2732). A previous pre-result fix (Python `np.load` handles in the ridge
worker closed before temp cleanup) happened before any partner return number.
