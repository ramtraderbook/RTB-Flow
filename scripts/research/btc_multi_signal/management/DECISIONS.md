# V12 trade-management rules — interpretation choices

Written 2026-12-25, after the protocol sha256 check
(`a9884ccfedbac302d1d25ea7eff340973a4c747cf65a3719c641383f077fb5d8`, matching the
second line of `PROTOCOL_V12_MANAGEMENT.sha256`), after the byte-identical copy to
`scripts/research/btc_multi_signal/reference/PROTOCOL_V12_MANAGEMENT.md`, and BEFORE
computing any rule result or rule metric. Ambiguous points are resolved below; where a
stricter reading exists it is chosen and called out. Nothing below is changed after seeing
any result.

## 1. Data, windows, reproduction

1. Code reuse: `scripts/research/btc_multi_signal/stress/{evaluate,pipeline}.py` and
   `scripts/research/btc_multi_signal/drought/drought_core.py` are imported unmodified.
   Positions come from the frozen pipeline (`pipeline.evaluate_signal`: causal
   percentile window 1080, 12-rule average, `ev.twelve_rule_position`, sizing
   `min(1, 0.2/av)`); period returns/funding come from
   `ev.period_returns_funding(z['o5'], z['F'], idx, nx, offset=1)`; net PnL and costs
   come from `ev.pnl_series(position, R, fu, cost_bps=6.5)`; annual return, Sharpe and
   drawdown come from `ev.stats`. The order helpers `drought_core.check_reproduction`,
   `write_selection`, `load_selection_checked`, `circular_shifts` and
   `p_value_one_sided` are used unmodified.
2. Windows and bases (decisions on the frozen 4 h grid `t.hour % 4 == 0`):
   - 2018-19 (in-sample, spot core): `unseen/v9/hourly_spot.npz` with
     `unseen/v9/pred/pred_back_base.parquet`, prefix `back_base` through
     `pipeline.signal_v3`. Window decisions `t in [2018-02-01, 2019-12-29)`, i.e. all
     UTC calendar days 2018-02-01..2019-12-28 inclusive, the canonical V9 exam window
     (`unseen/DECISIONS.md`). This is required to match the protocol's declared
     reproduction values (20.68, 1.265, 11.32, 192); the report helper `big.py` used
     the exclusive stop `2019-12-28` and therefore printed 20.71/1.27 for one more
     excluded decision day's worth of data. The protocol's own numbers are the binding
     target; no rule number was inspected before this choice. `report/metrics.py`
     reproduces 20.71 only because of the same exclusive stop. The two other windows
     use the stop dates in the protocol literally: 2021-23 decisions `t in
     [2021-01-01, 2024-01-01)` (`pred_real.parquet`, `pipeline.signal_real(..., 'all')`);
     2024-26 decisions `t in [2024-01-01, 2026-12-15)` (`pred_v3.parquet`,
     `pipeline.signal_v3(..., 'base_dom')`).
   - All three windows are evaluated on their own hourly data and each window's own
     signals/predictions; the frozen pipeline is used as in `big.py`.
3. Reproduction check first, before any rule computation: for each of the three
   windows, annual return, Sharpe and maximum drawdown must each be within 0.02
   absolute of the protocol values (2018-19: 20.68, 1.265, 11.32; 2021-23: 21.84,
   1.469, 15.28; 2024-26: 19.32, 1.316, 26.29) and the trade count must equal the
   protocol value exactly (192, 171, 221). Any mismatch stops the program before the
   in-sample rules. `drought_core.check_reproduction` is called with `tol=0.02` on the
   three metrics and the trade count is checked separately.

## 2. Trades, timing, move, d

4. A trade is a maximal run of consecutive decisions with the same sign of the frozen
   position (`sign(round(q, 10))`; equality to zero is its own sign, so zero runs are
   not trades and split same-sign runs). This is exactly the `big.py`/`metrics.py`
   episode definition. Episodes are indexed on the decision grid; period `i` runs from
   the fill 5 minutes after decision `i` to the fill 5 minutes after decision `i+1`
   (`o5[idx[i]+1] -> o5[idx[i+1]+1]`), so a decision taken at `t` uses the close at `t`
   and the position chosen at decision `i` applies from the fill at `idx[i]+1`.
5. Entry fill price of a trade is the first fill of the trade: `o5[idx[e]+1]` where
   `e` is the first decision of the episode. It is fixed for the whole trade, including
   after a size change (R3/R5). No other fill price is used as the reference.
6. `d` is fixed at the trade entry: `d = rolling_std_720(log(pc) hourly diff) *
   sqrt(24)` evaluated at hour row `idx[e]` (pandas `rolling(720).std()`, ddof=1,
   hourly closes up to and including the entry decision hour close; trailing 720 hours
   = 30 days). It is the same volatility series `big.py` prints as `vol`, divided by
   `sqrt(365)` to daily units; it is known at the entry decision because all hourly
   closes in the window are at or before `t[e]`.
7. `move` at decision `i` of a trade with side `s = ±1` is
   `move_i = s * (pc[idx[i]] / o5[idx[e]+1] - 1)`: return from the entry fill to the
   current decision close, in the trade's direction. Only closes of decisions fill the
   history. `best_i` is the running maximum of `move_j` over decision closes from the
   first decision strictly after the entry decision up to and including `i`.
8. Causality at the entry decision: at decision `e` the entry fill (`t_e + 5 min`) is
   still in the future, and the close at `t_e` precedes the fill, so no move/`best` is
   defined at `e`. Exit conditions and the `best`-based multipliers are therefore
   evaluated only at decisions `i > e` (first check 4 h after entry). At the entry
   decision the position is the frozen position at the default multiplier 1.0, except
   R5 whose declared initial state is half size. This is the causal reading (no peek at
   the 5-minute-later fill to trigger an exit or growth at entry); it was chosen before
   seeing any rule result. From the first decision after entry onward the entry fill is
   in the past and every comparison uses only decision closes up to that decision.
9. Exit decisions: an exit condition checked at decision `i` (using `pc[idx[i]]`) sets
   the managed position to 0 for period `i` (executed at `idx[i]+1`), and for all
   subsequent decisions of that frozen trade episode. The trade stays closed until the
   frozen position's sign changes or passes through zero, i.e. until the next frozen
   episode (a zero run is its own sign, and an opposite-sign run is a new episode, so
   either ends the trade). Inside the same frozen episode a closed trade never
   reopens; the frozen position's continuing variation while stopped does not reopen
   it. A new trade opens normally at the next nonzero frozen episode.
10. Cap: managed position magnitude is never above 100%:
    `|m_i| = min(1, |q_i| * multiplier_i)`; sign equals the frozen trade's side. Zero
    frozen positions always give zero managed positions. `m` is written on the same
    decision grid as `q`.

## 3. The six rules (all thresholds in units of the fixed entry `d`)

11. Rule parameters (thresholds; sizes are multipliers of the frozen size `|q_i|`):
    - R1: exit when `move_i <= -1.0 d` (inclusive).
    - R2: exit when `move_i <= -2.0 d` (inclusive).
    - R3 grow: multiplier 1.5 while `best_i >= 2.0 d` (inclusive), else 1.0.
    - R4 protect: once `best_i >= 3.0 d` (inclusive, running best), exit when the move
      has given back at least half of the running best: `move_i <= 0.5 * best_i`
      (i.e. `<= (1 - 0.5) * best_i`, inclusive; the running best keeps updating while
      the trade is open). Before the 3 d activation no exit from R4.
    - R5 prove first: multiplier 0.5 while `best_i < 1.0 d`, then 1.5 once
      `best_i >= 1.0 d` (inclusive); at the entry decision the initial half size
      applies (section 8). The switch back to 1.5 is permanent within the trade (best
      never decreases), and the cap applies.
    - R6 = R1 exit rule plus R3 grow rule together.
    Multiplier rules apply to every trade; exit rules close early as in section 9.
    For R3/R6 the multiplier at a decision uses `best_i` including the current close.
    For R5 the 0.5/1.5 sizes are fixed parameters, not scaled by neighbours.
12. Costs and extra turnover: the managed position always pays the frozen 6.5 bps per
    unit of position change on every decision where the managed position changes,
    computed with `ev.pnl_series(m, R, fu, cost_bps=6.5)` on the same `R`, `fu` as the
    frozen model. Entry changes, size changes inside a trade (R3/R5), exits to 0 and
    re-entries at new episodes are all charged automatically by that formula; no cost
    is waived. Funding is included as in the frozen model (`-m * fu`).
13. Trade-level PnL for win rate and profit factor uses the `big.py`/`metrics.py`
    convention with the managed position: for episode `[a,b)` (frozen sign episode,
    zero runs excluded), gross `g_i = (m_i * R_i - m_i * fu_i)/100` summed over the
    episode, minus `6.5*(|m_a| + sum_{i=a+1}^{b-1}|m_i - m_{i-1}| + |m_{b-1}|)/100`.
    Because episodes are maximal same-sign runs (or separated by zero runs), the sum of
    episode PnLs equals `sum(ev.pnl_series)` except for the final episode's closing cost
    (`|m_{b-1}|` at the window end), which the `big.py`/`metrics.py` convention charges
    inside the trade even though `pnl_series` has no later decision to charge it at.
    This convention is kept exactly for comparability with the reported frozen WR/PF.
    Win rate = share of episodes with PnL `> 0` (break-even is a loss);
    profit factor = sum of winning episode PnLs / absolute sum of losing episode PnLs;
    trades = number of frozen episodes (rules never skip an entry; an early exit ends a
    trade earlier, it does not create or remove a trade).
14. Metrics used throughout: annual return = `mean(x)*2190` in % with `x` in % (bps/100),
    Sharpe = `mean(x)/std(x)*sqrt(2190)` with population std exactly as `ev.stats`,
    max drawdown = `ev.stats` max peak-to-trough of the cumulative per-decision PnL in %
    (no intrabar mark-to-market, same as the frozen report). Annual/drawdown ratio =
    annual / drawdown using unrounded values. Longest stagnation in days uses exactly
    the `metrics.py` daily definition: daily sums of per-decision net PnL (`%`) over the
    window's decision timestamps resampled by UTC calendar day, cumulative sum, running
    peak starting at 0, a day is under water when its cumulative is strictly below the
    running peak minus `1e-9`; longest run of consecutive under-water days; days with
    no decisions do not exist inside these complete windows (all windows are whole-day
    grids, 6 decisions per day). Trades/WR/PF per section 13.
15. The in-sample rule table is computed for all six rules on both in-sample windows
    (2018-19 and 2021-23), with the frozen model as reference. These are the only
    numbers used for eligibility/selection.
16. Eligibility (both in-sample windows simultaneously, unrounded): rule Sharpe `>=`
    frozen Sharpe in 2018-19 AND in 2021-23, AND rule annual/drawdown strictly `>` frozen
    annual/drawdown in 2018-19 AND in 2021-23. This is the literal reading of "Sharpe not
    lower than the frozen model in each of the two, and annual return divided by max
    drawdown higher in each". Among eligible rules choose the one with the largest mean
    Sharpe gain `mean(Sharpe_2018-19 - Sharpe_frozen_2018-19, Sharpe_2021-23 -
    Sharpe_frozen_2021-23)`. Ties within 1e-12 on mean Sharpe gain are broken by
    the fixed order R1, R2, R3, R4, R5, R6. If no rule is eligible the selection is
    `null`, the verdict is NO IMPROVEMENT and everything out-of-sample is descriptive
    only (no gates).
17. Order enforced by the program: (1) reproduce all three frozen windows and stop on
    mismatch; (2) compute in-sample rules only on the two in-sample windows; (3) atomically
    write the timestamped selection file via `drought_core.write_selection`; (4) only
    after loading that file back with
    `drought_core.load_selection_checked` compute the out-of-sample stage. No
    out-of-sample rule/gate number is computed before the selection file exists.

## 4. Out-of-sample gates (2024-01-01..2026-12-15, full v1, once, chosen rule)

18. OOS table for all six rules is descriptive (reported but never used to choose or
    change the selection); gates G1-G5 are evaluated only for the chosen rule (and only
    if a rule was selected).
19. G1: rule Sharpe strictly `>` frozen Sharpe AND rule annual return `>= 0.95 *`
    frozen annual return.
20. G2: rule max drawdown at least 10% smaller: `dd_rule <= 0.90 * dd_frozen`
    (inclusive "at least").
21. G3: net result over decisions with timestamps in UTC calendar days 2025-05-02
    through 2026-11-18 inclusive, i.e. `t >= 2025-05-02 00:00` and
    `t < 2026-11-19 00:00`, is strictly greater for the rule than for the frozen
    model. "Net" is the sum of `ev.pnl_series` per-decision net PnL in bps (costs and
    funding included). This includes partial episodes at the boundaries (positions
    determine the net per decision) and is the same window for both series.
22. G4: 1,000 placebos applying the chosen rule's size multipliers shifted in time by
    at least 30 days. Construction: define the chosen rule's nonnegative size-multiplier
    sequence on the OOS decisions by `f_i = m_i / q_i` where `q_i != 0`, and `f_i = 1.0`
    where `q_i == 0` (a neutral multiplier where the frozen position is zero, so a
    shifted multiplier does nothing on a zero position). Each placebo draws a circular
    shift in whole UTC days `k` uniformly with replacement from
    `{30, ..., n_days - 30}` where `n_days = 1079` is the number of UTC calendar days
    in the OOS window (decisions are 6 per complete UTC day, 6474 total), generated
    with `drought_core.circular_shifts(1079, n_draws=1000, min_days=30,
    seed=20261225)`; it shifts `f` circularly by `6*k` decisions, builds
    `m_placebo_i = sign(q_i) * min(1.0, |q_i| * f_shifted_i)` (the same 100% exposure
    cap), and recomputes net PnL with `ev.pnl_series(m_placebo, R, fu, cost_bps=6.5)`
    (costs on all placebo turnover). Placebo Sharpe uses `ev.stats`. One-sided
    p-value `(1 + count(placebo_Sharpe >= observed_Sharpe)) / (1000 + 1)` via
    `drought_core.p_value_one_sided`; pass `p <= 0.10` (inclusive). Shifted multipliers
    can resume after a shifted zero, deliberately: the placebo tests the timing of the
    multiplier series, not the stop persistence rule.
23. G5: the chosen rule's thresholds are scaled together by each of four factors:
    0.5 (50% smaller), 0.75 (25% smaller), 1.25 (25% larger), 1.5 (50% larger). All
    numeric threshold parameters of the rule are multiplied by the factor: R1 `1.0 d`;
    R2 `2.0 d`; R3 `2.0 d`; R4 both `3.0 d` activation and the `0.5` give-back fraction;
    R5 `1.0 d` (the 0.5/1.5 size multipliers are not thresholds and stay fixed); R6
    both `-1.0 d` stop and `2.0 d` grow threshold. Everything else (entry decay, d,
    costs, cap, persistence, periods) is unchanged. "Improve both Sharpe and drawdown"
    means strictly higher Sharpe than the frozen model on 2024-01-01..2026-12-15 AND
    strictly smaller max drawdown. Pass when at least 3 of the 4 neighbours satisfy
    both conditions (inclusive count >= 3).
24. Verdict: if a rule was selected: IMPROVES iff G1, G2, G3, G4 and G5 all pass;
    PROMISING iff G1, G2 and G4 all pass (and not all five); otherwise NOT CONFIRMED.
    If no rule was selected: NO IMPROVEMENT. Frozen v1 stays unchanged in all cases.

## 5. Descriptive analyses and proofs (never used to choose or gate)

25. The ten best trades of each period: for the frozen model each period's top ten
    frozen episodes by episode PnL, identified by the opening decision timestamp, with
    their frozen PnL and their managed PnL under each of the six rules (same episode
    identity, managed position within that episode). Also report each rule's own top-10
    share of total PnL and how many of the frozen top ten remain in the rule's top ten
    (descriptive).
26. Causality proof: on the 2024-26 window with the chosen rule (and on synthetic
    paths in the tests) alter future hourly data strictly after a cutoff (multiply
    `pc`, `o5` by a fixed factor and alter `F` on rows with timestamps `>= 2025-06-01
    00:00`) and recompute the frozen signal/position and the managed position; every
    decision with `t < cutoff` must have identical managed position, and every period
    whose end fill is before the cutoff must have identical net PnL. The check fails
    the run if any past value changes. This proves no look-ahead beyond the frozen
    pipeline's own causal construction.
27. Outputs: JSON and text under `D:/RTB-Flow/results/multi_signal/management/v12/`
    (reproduction, in-sample, selection, OOS, gates, neighbours, placebos, top-tens,
    causality). The ready-to-paste summary is
    `scripts/research/btc_multi_signal/management/RESULT.md` (max 40 lines).

## Honesty note

No rule, threshold, cap, cost, window, gate, placebo seed, neighbour or verdict is
changed after seeing any result. Choices above that are not literally forced by the
protocol (entry-decision evaluation timing, R4 running-best trailing reading, inclusive
inequalities, G3 boundary days, placebo multiplier definition and seed, R4 neighbour
scaling) were fixed here before computing any rule result; where a stricter reading
exists it was preferred.
