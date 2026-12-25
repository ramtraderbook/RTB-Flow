# V8 flow-response post-hoc test — interpretation choices

Written 2026-12-25T03:14Z, after the protocol sha256 check
(`0a3d273bda55c65b8fec475dd01bf547026cf27f5a417fefa031e6be26646398`, matching
`PROTOCOL_V8_RESPONSE.sha256` in `D:/RTB-Flow/results/multi_signal`, first line
timestamp `2026-12-25T03:08:40Z`) and the byte-identical copy to
`scripts/research/btc_multi_signal/reference/PROTOCOL_V8_RESPONSE.md`, after read-only
inspection of the V5/V6/V7 modules and the V7 saved outputs, and BEFORE any V8 number
was computed, any feature was evaluated against returns, or any V8 model was trained.
Ambiguous points are resolved below; where a stricter or more conservative literal
reading exists it is chosen and stated. Nothing here changes after results.

## 1. Frozen inheritance

1. Data, grid, timing, decisions, returns, funding, costs, position rule, metrics and
   episode definition are imported unmodified from
   `scripts/research/btc_multi_signal/{improve,stress,drought}`:
   `improve/improve_core.py`, `improve/run_v7.py`, `stress/{features,train,pipeline,
   evaluate,gates}.py`, `drought/drought_core.py`. Hourly grid is `t[i] = 2020-01-01
   01:00 UTC + i hours` (`n = 61056`, last row `2026-12-19 00:00`), decisions are the
   4 h grid (`hour % 4 == 0`), window A is `t in [2021-01-01, 2024-01-01)`, window B is
   `t in [2024-01-01, 2026-12-15)`, costs 6.5 bps per unit position change plus funding,
   `AN = 2190`, `evaluate.stats` simple annualization. The frozen 12-rule signal
   pipeline (`pipeline.evaluate_signal`) and `evaluate.remove_episodes` (maximal runs of
   equal `np.sign(position)`) are unchanged.
2. Models are the frozen V7 family: ridge alpha 5000 plus LightGBM `FROZEN_GBM`
   (mean of 5 seeds `random_state=1..5`), purge 73 h, odd-hour training rows,
   `ok_mask_for`, monthly retraining, targets 8/24/72 h. Features are float32 as in
   the saved V7 feature parquet. LightGBM `n_jobs=4`, one fit at a time, process
   priority BELOW_NORMAL set and verified in-process. No BLAS thread override (V7
   fixed the frozen prediction parity with the venv default).
3. "F2 exactly as in V7", bases A and B exactly as in V7. The real 5-seed F2 model is
   the saved V7 `pred_A_F2.parquet` / `pred_B_F2.parquet` (verified by reproduction;
   no retraining needed for the 5-seed object). Base A is `pred_A_base.parquet` prefix
   `base`; base B is `pred_v3.parquet` prefix `base_dom`. The saved V7
   `features.parquet` supplies the frozen 101 `Bp`, 31 `Dm` and 12 `F2` columns.

## 2. Reproduction (before any V8 variant, shift or gate)

4. Evaluate the four saved-prediction references on their V7 windows:
   A base Sharpe `1.515775`, A F2 `1.5665`, B base `1.316346`, B F2 `1.7114`.
   Quoted values are rounded, so each must match within `1e-3` absolute (exact saved
   values and diffs are recorded); any mismatch stops with `FAILED`.
5. Retrain one month of B F2 (`2024-01`) with the frozen B F2 feature matrix
   (`Bp + Dm + F2` from the V7 feature parquet, float32), the frozen schedule
   (`month_starts = [2024-01-01]`), ridge alpha 5000 and 5 GBM seeds. Compare against
   the corresponding `B_F2|h|ridge` and `B_F2|h|gbm{s}` columns of
   `pred_B_F2.parquet` on `t in (2024-01-01, 2024-02-01]`; maximum absolute difference
   must be `<= 1e-9` and finite, else stop with `FAILED`.

## 3. F2 variants (R2) and fixed other windows

6. Every variant starts from the frozen V7 F2 feature frame (12 columns, float32).
   Only the block named by the variant is recomputed from the same raw inputs
   (`z["pc"]`, `z["T"]`, and the frozen base columns); all other columns stay exactly
   the frozen V7 F2 values. The 8 variants (each trained with 5 seeds on A and B):
   - `agree_window_15d`: AGREE trailing correlation window `360 h` (15 d), replacing
     `720 h`; AGREE horizon stays 24 h; slope windows stay 168/720 h.
   - `agree_window_60d`: AGREE window `1440 h` (60 d); rest fixed.
   - `agree_horizon_12h`: AGREE delta window and following return horizon both `12 h`
     (`delta_h = rat(tb, ts, 12)`, `y = pc[j+12]/pc[j] - 1`, pairs aligned by completion
     `c = j + 12`); trailing correlation window stays 720 h; slopes fixed.
   - `agree_horizon_48h`: same with horizon `48 h`; rest fixed.
   - `slope_windows_72_336`: slope windows `(72, 336)` replacing `(168, 720)`;
     AGREE columns fixed; slope products use the first variant window (72 h), matching
     the V7 convention `F2_slope{first_w}_x_*`.
   - `slope_windows_336_1440`: slope windows `(336, 1440)`; products use 336 h.
   - `agree_only`: only the frozen `F2_agree` plus its 6 frozen products (7 columns).
   - `slopes_only`: only the frozen `F2_slope168`, `F2_slope720` plus the 3 frozen
     slope-168 products (5 columns).
   AGREE alignment is always by completion, so at row `i` only pairs with completion
   `<= t[i]` enter; no missing-value filling (NaN propagates, Z uses the frozen
   skip-NaN trailing 1440 h with `min_periods=1000`).
7. For each variant on each window: `gain_A = variant_A_Sharpe - base_A_Sharpe`,
   `gain_B = variant_B_Sharpe - base_B_Sharpe` against the frozen 5-seed bases.
   "Positive mean Sharpe gain" is `(gain_A + gain_B) / 2 > 0` strictly.
   "Lose less than base in 2025-04..2026-07" is the B subwindow
   `t in [2025-04-01, 2026-08-01)` annual return (evaluated with the frozen pipeline)
   strictly greater than the frozen base B subwindow annual return. R2 passes iff at
   least 6 of the 8 variants satisfy the positive-mean-gain test AND at least 6 of the
   8 satisfy the lose-less test.

## 4. R1 luck (100 paired circular shifts)

8. Circular shift: on the full hourly axis (`n = 61056`, `n_days = 2544`), shift `k`
   days means `np.roll(column, 24*k)` applied to all 12 F2 columns together; the wrap
   is the full axis (start and end of the 61,056-row series), NaN rows roll with the
   columns. The same shifted F2 frame is used for the A and B models of that shift
   (same `k` on both windows). Legal shifts `k >= 30` and `k <= n_days - 30`
   (`[30, 2514]`). One hundred shifts are drawn uniformly with replacement with
   `np.random.default_rng(20261225).integers(30, 2515, size=100)` and saved in
   `plan.json` before the first fit (including the reproduction-month fit); on resume
   the saved list is reused, never redrawn.
9. "One tree seed for real and fakes": LightGBM `random_state=1` (single seed), ridge
   unchanged. The real one-seed F2 model uses the frozen unshifted F2 columns; each
   fake uses its shifted F2 columns. Both A and B schedules are trained for real and
   each fake. "Base" for the gain is the frozen 5-seed base (A saved base, B frozen
   `pred_v3` `base_dom`), exactly as quoted in the protocol. Statistic for a model is
   `mean(gain_A, gain_B)` where `gain_X = Sharpe_X_one_seed - Sharpe_X_base_5seed`.
   One-sided p-value with +1 correction:
   `p = (1 + #{fake_stat >= real_stat}) / (100 + 1)`. All 100 fake statistics must be
   finite; any non-finite fails closed. Gate R1 passes iff `p <= 0.033`.
10. No interim p-value is printed or logged before all 100 shift result files exist and
    validate. Per-shift log lines contain only the shift index/days, the A/B one-seed
    metrics, the gains and elapsed time. The p-value is computed only after the tracker
    has all 100 completed results, and an early p-value attempt raises.

## 5. R3, R4, R5

11. R3 "not one trade": on A and on B separately, take the frozen 5-seed F2 per-decision
    pnl/position and the frozen base pnl/position, zero each series' own 5 best
    episodes (`evaluate.remove_episodes(x, position, n_best=5, n_worst=0)`), recompute
    annual return with `evaluate.stats`. R3 passes iff the candidate residual annual
    return is strictly above the base residual annual return on A AND on B.
12. R4 stale input: delay all 12 frozen F2 columns forward without wrap:
    `delayed[i] = original[i - h]` (`DataFrame.shift(h)`), first `h` rows NaN, for
    `h = 1` and `h = 24`; 5 seeds on A and B. `mean Sharpe gain` is the mean over A and
    B of the 5-seed Sharpe gain over the frozen base. Gate R4 passes iff the 1 h delay
    mean Sharpe gain is strictly positive. The 24 h delay is descriptive only.
13. R5 smaller falls: maximum drawdown (`evaluate.stats` drawdown) of the 5-seed F2
    candidate is strictly below the base maximum drawdown on A and on B.
    "At equal volatility too": annualized volatility is `std(per-decision pnl) *
    sqrt(AN)` with `std` ddof=0 as in `evaluate.stats`; scale each pnl series linearly
    to the base's volatility (candidate drawdown scaled by `vol_base / vol_candidate`,
    base unchanged) and require the scaled candidate drawdown to be strictly below the
    base drawdown on A and on B. Equivalently `dd_cand / std_cand < dd_base /
    std_base`. A non-positive/non-finite volatility fails closed.

## 6. Verdict, gates and descriptives

14. Gates are `R1..R5` booleans evaluated with unrounded floats. Verdict:
    all five pass -> `V2 CANDIDATE`; else R1 passes and at least two of R2..R5 pass ->
    `WEAK`; otherwise `LUCK CANNOT BE EXCLUDED`. (All-five is checked first.)
15. Descriptive (never used to choose, never a gate): p-value of R1 on A alone and B
    alone using the same 100 fakes and >= formula; one-sided drawdown-improvement p on
    A and B, `p_dd = (1 + #{fake_dd <= real_dd}) / 101` (lower drawdown is better);
    double cost `13.0 bps` (2 x 6.5) re-evaluated with the same frozen signal/position
    pipeline on A and B; group contributions per period exactly in the V7 `attr.py`
    style (`r7.attr_group_contributions`, ridge 72 h only, monthly 2021-01..2026-12,
    periods 21-23 / 24-01..25-03 / SEQUIA 25-04..26-08 / 26-08..12) for base_dom and
    for base_dom+F2 with `F2_*` as its own group `F2 flujo`; per-decision profit
    correlation with v1 (frozen base B pnl) Pearson and Spearman on B (and on A
    reported too); year table of annual returns for base and F2 on A years 2021-2023
    and B years 2024-2026.

## 7. Runner, resume and outputs

16. Output directory `D:/RTB-Flow/results/multi_signal/response/v8`:
    `DECISIONS.md`, `plan.json`, `reproduction.json`, `pred/pred_<run>.parquet`,
    `shifts/shift_<NNN>.json`, `run.log`, `results.json`. Every write is atomic
    (temp file in the same directory then replace). A prediction parquet is reused on
    resume only if readable, full length and containing all expected columns; a shift
    result JSON is accepted only if valid JSON, `complete is true` and all required
    fields are present, otherwise it is ignored and recomputed. Leftover `.tmp*` files
    are ignored. Shift predictions and results are per shift (one result file each).
17. Order: reproduction (including its one-month fit) -> real R1 one-seed model ->
    shift 0 -> variant 0 -> shifts 1..99 -> variants 1..7 -> R4 delays -> gates,
    verdict, descriptives and `results.json`. This puts one completed shift and one
    completed variant early for launch verification without changing any statistic.
    One line is logged per completed run with elapsed seconds. The final log line
    starts with `DONE` on success or `FAILED` on any failure.

## Honesty note

No feature, gate, hyperparameter, selection rule, window or protocol is changed after
seeing any V8 result. This file was written before any V8 evaluation, feature outcome
or model fit. F2 remains post-hoc on years already seen; even a full pass makes it a
candidate, never a proven improvement.
