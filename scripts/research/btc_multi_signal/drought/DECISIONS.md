# V6 drought overlays — interpretation choices

Written 2026-12-24T23:37Z after the protocol hash check and the byte-identical copy,
BEFORE computing any base reproduction or any overlay/gate/descriptive number.
Ambiguous points are resolved below. Where a stricter reading exists it is chosen and
called out; otherwise the reading is simply the literal one.

## Data, timing and evaluation primitives

1. Grid and timing. Decisions are the frozen 4 h grid (`t[idx].hour % 4 == 0`), window
   A decisions `t in [2021-01-01, 2024-01-01)`, window B `t in [2024-01-01, 2026-12-15)`.
   Returns and funding use the frozen `evaluate.period_returns_funding` (`o5[idx+1]`,
   `o5[nx+1]`, `cf[nx+2]-cf[idx+2]`, offset=1), and PnL/cost uses
   `evaluate.pnl_series` at 6.5 bps per unit of position change plus funding. Annual
   return, Sharpe and max drawdown use `evaluate.stats`; turnover is
   `sum(abs(diff(position, prepend=0))) / len * 2190` (units per year). All clean code is
   imported from `scripts/research/btc_multi_signal/stress/` (`evaluate`, `pipeline`,
   `gates`), which is not modified.
2. Bases. A = `pipeline.signal_real(pred_real, 'all')` on the A window. B =
   `pipeline.signal_v3(pred_v3, 'base_dom')` on the B window. Both use the frozen
   percentile/12-rule/sizing pipeline. Reproduction requires each of annual, Sharpe and
   drawdown to be within 0.01 absolute of the protocol values before any overlay is
   computed; otherwise the program stops.
3. "Known at the decision". A decision timestamp `t[i]` is the close of the hour ending
   at `t[i]`; its execution price is `o5[i+1]` (5 minutes after `t[i]`). Data at hour-row
   indices `<= i` is known at a decision at `t[i]`; `pc[i]` (hour close) is included.
   Anything whose completion time is after `t[i]` is not known. A forward return over
   `h` hours starting at a decision is measured on the execution prices
   `o5[i+1] -> o5[i+1+h]` and is therefore completed and known at
   `t[i] + h hours + 5 minutes` (the protocol's 24 h + 5 minutes for 24 h). The
   decision's own period PnL is `o5[i+1] -> o5[i+5]` (next 4 h decision) and is not known
   until the next decision time + 5 minutes. Thus at a decision it is NOT known.
4. Overlay PnL always charges the overlay's own extra turnover: it is recomputed with
   `evaluate.pnl_series(overlay_position, R, fu, cost_bps=6.5)` on the same `R`, `fu`.

## The six overlays

5. O1 (quiet-market half size). ER at a daily 00:00 UTC update is computed from hourly
   closes `pc` known at that midnight row `d`:
   `ER = |log(pc[d]/pc[d-240])| / sum_{k=1..240} |log(pc[d-240+k]/pc[d-240+k-1])|`
   (10 days = 240 hours). If the denominator is zero or either endpoint is non-finite,
   ER is undefined and treated as not quiet. The daily update is a multiplier in
   {1, 0.5} computed at 00:00 UTC and applied to all decisions whose UTC date is that
   day (including the 00:00 decision).
   "Bottom third of its own previous 180 days": for the current midnight take the ER
   values at the 180 previous calendar-day midnights (strictly before today); every one
   of those 180 must be finite, otherwise the warm-up rule applies (no action,
   multiplier 1). Rank fraction is `count(previous ER < today's ER) / 180` (strict `<`;
   ties are not counted as quiet, the stricter choice for acting). Quiet when that
   fraction is `< 1/3` (strict; exactly 1/3 is not quiet). Previous-day ER values are
   taken from data before the window start when available (hourly data starts
   2020-01-01, so both A and B have enough history at their starts).
6. O2 (no new entries in quiet market). The same daily quiet flag as O1 (updated 00:00
   UTC) is tested per each of the 12 fixed rules. Each rule keeps its frozen state `c`.
   At a decision with finite percentile, the frozen rule logic is applied, but if the
   rule's first branch would open a new position (`u >= entry` while `c <= 0`, or
   `u <= 1-entry` while `c >= 0`) and the day is quiet, the position is left unchanged:
   a flat rule stays flat (0), and an existing opposite open position is not touched
   (it is neither reversed nor closed). Normal exit branches still apply. This means
   an open position is never forcibly closed or changed merely because the day is
   quiet, and a blocked rule remains flat until a non-quiet decision where entry is
   allowed. The overlay position is the mean of the 12 resulting rule positions.
7. O3 (less trading). Starting traded position q = 0. At each decision with frozen
   average target p: q is set to p iff `p == 0` exactly, OR `q != 0 and p*q < 0`
   (strict opposite sign), OR `abs(p - q) > 0.10` (strictly more than 0.10). Otherwise q
   is unchanged. In particular a small nonzero p with q = 0 does not enter until it
   exceeds 0.10. No look-ahead: uses only p at that decision.
8. O4 (skill brake). Daily update at 00:00 UTC. Score is the frozen signal value at
   each 4 h decision (window's frozen signal; pre-window values used when they exist).
   Next-24 h return is the execution-aligned return `o5[i+1+24]/o5[i+1] - 1` with
   completion `t[i] + 24 h + 5 min` (section 3; log/simple does not change Spearman
   ranks). At update time U = day 00:00 UTC, include completed pairs with decision
   timestamp `>= U - 90 days` and completion time `<= U`, both score and return finite.
   Spearman is the Pearson correlation of average-tie ranks (implemented without
   scipy). Require at least 270 finite pairs (`3 * lookback_days`, half of the six
   decisions per day over 90 days) and non-zero rank variance; otherwise warm-up, no
   action (multiplier 1). If the correlation is `<= 0` (including exactly 0) the daily
   multiplier is 0.5, else 1.0; applied to all decisions that UTC day (including
   the 00:00 decision). Using completed returns with the +5 min rule means the last
   ~28 h of decisions are excluded at a midnight update; this is intentionally
   causal and stricter than close-to-close availability.
9. O5 (loss brake). Net result is the frozen, un-braked strategy's own cumulative net
   result in percentage points (`cumsum(x_base) / 100`, where x_base is the frozen
   base PnL in bps, 6.5 bps plus funding). Peak starts at 0 at the window start. At
   decision j only completed periods are used: period i runs from decision i to
   decision i+1 and is completed at `t[i+1] + 5 min`, so at decision `t[j]` completed
   periods are `i <= j - 2` (for j = 0, 1 none). Cumulate those, running peak =
   `max(0, max over completed cumulative path)`, drawdown in points =
   `(peak - current cumulative)`. If drawdown `> 10.0` (strictly more than 10 points)
   multiplier is 0.5, else 1.0. Applied at each decision, before that decision's
   period. No pre-window results are used because the peak starts at the window start.
10. O6 = O1 then O3. First the daily O1 multiplier is applied to the frozen average
    position (target `m_day * p_base`), then O3's `0.10` band rule (section 7) is
    applied to that O1-adjusted target to obtain the traded position.

## Selection on A, order enforcement and gates

11. Step order is enforced by the program: (a) compute and check both bases, stop on
    reproduction failure; (b) compute the six overlays on A only and atomically write
    the selection file with a UTC timestamp; (c) the B stage refuses to compute any B
    overlay unless a valid selection file with timestamp exists, and only then computes
    B. No B overlay number is computed before the selection file is written.
12. Eligibility on A, using unrounded floats: Sharpe `>=` A base Sharpe, max drawdown
    `<= 0.85 *` A base drawdown ("at least 15% smaller"), annual return `>=
    0.8 *` A base annual ("at least 80% of base"). Among eligible choose the highest
    Sharpe. Ties (Sharpe difference `<= 1e-12`) are broken by smaller max drawdown,
    then lower turnover, then fixed order O1 < O2 < O3 < O4 < O5 < O6. If none is
    eligible, selection is `null`, verdict is NO IMPROVEMENT, and B is computed and
    reported descriptive only (no D gates).
13. D1: annualized net of chosen overlay on B decisions with timestamps in
    `[2025-04-01, 2026-08-01)` (i.e. through 2026-07-31) is `>= -4.4` %/yr
    (inclusive; no worse than -4.4).
14. D2: chosen overlay whole-B Sharpe strictly `>` B base Sharpe AND annual `>= 0.85 *`
    B base annual.
15. D3: chosen overlay whole-B max drawdown `<= 0.85 *` B base drawdown.
16. D4: 2,000 circular shifts, seed 20261224, shift in whole UTC days uniformly drawn
    (with replacement) from integer days {30, ..., n_days - 30} (minimum circular
    distance 30 days; n_days = 1095 for A, 1079 for B). One-sided p =
    `(1 + count(placebo Sharpe >= observed Sharpe)) / (2000 + 1)`; pass `p <= 0.10`.
    Placebo constructions (all on the same B base, same R/fu/cost):
    - O1, O4 and O5: circularly shift the per-decision multiplier/brake block mask by
      `6 * k` decisions (decisions are 6 per complete UTC day), apply to the same
      frozen base position, recompute PnL.
    - O2: circularly shift the daily quiet-day block mask by `k` days and re-run the
      O2 rule simulation on the same base rules.
    - O6: circularly shift the O1 daily multiplier by `k` days, then re-run the fixed
      O3 band on the shifted target.
    - O3: take O3's binary "skipped base change" mask over decisions, circularly shift
      it by `6 * k` decisions, rebuild a placebo position from the frozen base by
      skipping/keeping the base changes according to that shifted mask, and rescale
      that position by one constant so its gross turnover equals O3's turnover exactly
      (a constant scaling multiplies returns, funding and cost alike, so Sharpe is
      unchanged; it only enforces matched turnover). This tests the random phase of
      skipped changes at matched turnover.
17. D5 neighbours of the chosen overlay, four one-change variants:
    - O1/O2: ER window 7 days, 14 days; cut bottom 25% (0.25), bottom 40% (0.40),
      with previous 180 days, daily update and all other rules unchanged.
    - O6: the same four O1 neighbours with O3 fixed at 0.10.
    - O3: band thresholds 0.05, 0.075, 0.15, 0.20.
    - O4: correlation lookback 60 days, 120 days (24 h return); return horizon 12 h,
      72 h (90-day lookback), same completion `t + h + 5 min` and same minimum-pairs
      warm-up (`3 * lookback_days`), all else unchanged.
    - O5: brake thresholds 7, 8, 12, 15 percentage points.
    "Improve both Sharpe and drawdown on B" means strictly higher Sharpe than B base
    AND strictly smaller max drawdown than B base. Pass: at least 3 of 4 neighbours do
    both (inclusive count >= 3).
18. Verdict: with a chosen overlay, IMPROVES iff D1, D2, D3, D4, D5 all pass;
    otherwise NOT CONFIRMED. Frozen model stays as is. With no eligible overlay,
    NO IMPROVEMENT.
19. Descriptives (never used to choose): all six overlays on both windows; matched
    volatility = scale each overlay's per-decision net PnL series by the constant
    `std(base net pnl)/std(overlay net pnl)` over that window (in-sample) and report
    annual/Sharpe/DD; frozen base (both windows) at costs 2, 3.25 and 4.5 bps per unit
    (plus funding), with no claim about fills.

## Honesty note

No overlay, gate, frozen model, parameter or protocol is changed after seeing any
result. This file is written before any base or overlay computation. Where a choice
above is not literally forced by the protocol it is stated explicitly; the strict
reads (ties not counted as quiet, completed-return lag at +5 min, no action during
warm-up) were chosen before seeing numbers.
