# V5 stress test — interpretation choices

Written 2026-12-24T21:39Z, after the protocol hash check and after reproducing only the
already-published frozen headline (19.3%/yr, Sharpe 1.32, DD 26.3%, years 28/1/29),
and BEFORE computing any stress gate, variant or descriptive number.

Ambiguities were resolved with the most conservative reading available before seeing the
affected number. No gate, frozen model or variant is changed after seeing any result.

0. Reproduction check (clarified 2026-12-24T21:45Z, still before any stress gate/variant/
descriptive number). The protocol's years "28/1/29" are the reference's integer-rounded
printout (`evalu.py` prints year returns with `:.0f`); the reference's actual values are
28.408, 1.191 and 28.778, so even the reference itself differs from 28.0/1.0/29.0 by more
than the 0.1 tolerance. Chosen reading: require the clean code's full-precision headline to
match the reference code's full-precision headline (observed: bit-identical floats, max
difference 0) and the published rounded figures to match at their printed precision
(19.3, 1.32, 26.3, 28/1/29), with annual/Sharpe/DD also within 0.1 of the published
decimals (observed diffs 0.0206, 0.0037, 0.0094).

1. Grid and timing. Decisions are the frozen 4 h grid (hour close `t[idx]`, hour % 4 == 0),
   execution frozen at `o5[idx+1]` (minute 5 of the next hour). Reference window:
   decisions with `t` in [2024-01-01, 2026-12-15). Returns use `o5[next_idx+1]/o5[idx+1]`
   like `evalu.py`; funding is `cf[nx+2]-cf[idx+2]` (cumulative hourly `F`) like `evalu.py`.
   Annualization: simple `mean*2190/100` (% per year), Sharpe `mean/std*sqrt(2190)`,
   drawdown of the cumulative sum in %. Reproduction tolerance 0.1 on each headline.

2. G1 late entry. Shift BOTH entry and exit by +1 h / +4 h: entry `o5[idx+k]`, exit
   `o5[nx+k]` with k=2 / k=5 (frozen k=1). Funding uses the same shifted hour range
   `cf[nx+k+1]-cf[idx+k+1]`. Position series and costs are unchanged. Pass: 1 h late
   annual >= 0.70 x the reproduced base_dom annual (unrounded), 4 h late annual > 0.

3. G2 cost. 13 bps on every unit change of position (`abs(diff(p, prepend=0))`), frozen
   funding. Pass: annual >= 8.0 and Sharpe >= 0.5.

4. G3 concentration. Episode = maximal run of consecutive decisions with the same
   `np.sign(p)` (zero, if any, is its own sign). "Setting to zero the net result" = set the
   per-decision pnl of every decision in the selected episode(s) to 0. Best episodes ranked
   by sum of pnl over the episode. Best calendar quarter = quarter of the decision
   timestamp `t[idx]` (year*4+quarter as in `evalu.py`) with largest sum of pnl; set all
   its decisions to 0. Pass: annual > 0 after the 5 best episodes AND annual > 0 after the
   best quarter.

5. G4 nearby settings. All retrained variants use the frozen training schedule
   `ms = 2023-07-01..2026-12-01`, odd hour rows only, LightGBM `random_state` 1..5,
   `n_jobs=4`, otherwise frozen. Each variant changes exactly one thing:
   - feature standardization window 45 d = 1080 h and 90 d = 2160 h: applied wherever the
     feature code uses `W` (rolling Z mean/std and the `absorb` rolling cov/var in
     model.py, and DOM `Zd` in v3.py), `min_periods=1000` kept; the prediction scaling
     `N()` stays 1440 h (it is not a feature). Both ridge and trees retrained.
   - ridge alpha 2000 and 12500: only ridge refitted; frozen GBM predictions reused
     (features and trees unchanged).
   - trees depth 3 (7 leaves) and depth 5 (20 leaves): only the 5-seed GBM refitted;
     frozen ridge predictions reused (features and ridge unchanged).
   - train on last 24 months only: training rows also limited to
     `t >= m - DateOffset(months=24)` (plus frozen `t <= m-73h`); both retrained.
   - decision percentile window 120 d (720 decisions) and 240 d (1440 decisions), no
     retraining: percentile over previous 720/1440 decisions instead of 1080, minimum
     180 observations kept; frozen predictions and signal reused.
   - targets 12/36/96 h (purge 97 h): targets recomputed for 12/36/96 with the frozen
     volatility scaling and clip(-5,5); training purge `t <= m-97h`; both retrained;
     signal still the mean of the 6 standardized predictions.
   Pass: at least 8 of 10 variants with Sharpe >= 0.5 and median of the 10 Sharpe >= 0.8.

6. G5 market state. Past-60-day return known at decision time:
   `pc[idx]/pc[idx-1440] - 1` (hourly close prices). up if > +0.15, down if < -0.15,
   sideways otherwise. State annualized = mean(pnl[state decisions])*2190/100.
   Pass: at least 2 of the 3 states have annual > 0 (a state with no decisions does not
   count as positive), and every state with at least one decision has annual >= -10.

7. G6 versus holding BTC. Long 1x BTC on the same decision grid: per-period net
   `R - fu` (funding paid), one 6.5 bps entry cost charged once on the first decision, no
   final exit cost (the strategy's cost formula has no final exit either). Sharpe with the
   same `st()`. Daily net returns = sum of the 4 h net pnl grouped by the UTC date of the
   decision timestamp `t[idx]`. Alpha = OLS intercept of strategy daily net return (bps)
   on BTC daily net return (bps); Newey-West Bartlett kernel with 10 lags and small-sample
   factor T/(T-k), k=2; one-sided t = alpha/se(alpha). Pass: strategy Sharpe > BTC Sharpe
   AND alpha t >= 1.65.

8. Descriptives (never used to choose):
   - remove best 10 episodes / remove best and worst 5 episodes: zero the per-decision
     pnl of those episodes; report annual.
   - long side alone = `max(p,0)`, short side alone = `min(p,0)`, each with cost on its
     own `abs(diff(series, prepend=0))`; report annual/Sharpe/DD.
   - volatility-matched BTC: constant exposure k = std(strategy 4 h pnl)/std(BTC 4 h net
     return) over the full window (in-sample), returns `k*(R-fu)` minus one 6.5 bps*k
     entry cost at the start; report k and annual/Sharpe/DD.
   - stationary block bootstrap (Politis-Romano): 4 h strategy pnl, geometric block
     lengths with mean 120 decisions (20 days x 6), p=1/120, 10,000 draws of length 2190
     (one year), seed 20261224; report p5/p50/p95 of one-year annual return and max
     drawdown, P(annual <= 0), P(drawdown >= 26.3%).
   - no-DOM version through G1-G3: frozen pred_v3 `base` signal with the same 12-rule rule
     and definitions of G1 (late), G2 (13 bps) and G3 (concentration).
   - no-DOM model on 2021-2023: `pred_real.parquet` `all` columns (model.py, no DOM),
     signal = mean of the 6 N()-standardized predictions `all_{8,24,72}_{ridge,gbm}`,
     frozen percentile/12-rule/sizing, decisions `t` in [2021-01-01, 2024-01-01), 6.5 bps
     and funding; report annual/Sharpe/DD and per-year results.

9. Verdict. HOLDS = 6/6 gates, MIXED = 5/6, FAILS <= 4/6. No change to the frozen model.

## Corrections after verification (2026-12-24T22:36Z)

Appended after independent verification; the choices and timestamps above are left as
originally written and not rewritten.

- The phrase "the most conservative reading available" at the top is not true for G3.
  Merging episodes across zero is stricter: it leaves +1.27%/yr after removing the best
  five, versus +3.38%/yr with sign runs as originally implemented. Both pass the G3 gate.
- The 21:45Z time cited on line 10 for the reproduction clarification is wrong. The file
  was last saved at 21:42Z, and the stress run began at 21:44Z.
- `run_stress.py` was saved about 20 s after the run started (the priority fix); this did
  not change any gate or variant logic used by the running job.
- The independent reproduction is exact.
