# V10 maker execution study — interpretation choices

Written 2026-12-25T11:42Z, after the protocol sha256 check
(`b7f02f96692fe2117ec1cbf137188b81867ee01f5a65dec1c34e0ac1e46a21d7`, matching
`PROTOCOL_V10_MAKER.sha256`), after the byte-identical copy to
`scripts/research/btc_multi_signal/reference/PROTOCOL_V10_MAKER.md`, after
read-only data inspection (minute coverage and minute-5 open equality only), and
BEFORE computing any base reproduction or any policy/fill/saving/gate/descriptive
number. Ambiguous points are resolved below with the reading less favourable to
maker orders wherever a choice exists. Nothing below is changed after seeing any
result.

## 1. Data, windows, reproduction

1. Bases and windows are the frozen ones: A = `pred_real.parquet` columns
   `all_{8,24,72}_{ridge,gbm}` through `stress.pipeline.signal_real(..., 'all')`,
   decisions `t in [2021-01-01, 2024-01-01)`; B = `pred_v3.parquet` `base_dom`
   columns through `stress.pipeline.signal_v3(..., 'base_dom')`, decisions
   `t in [2024-01-01, 2026-12-15)`. Position, percentile, sizing, returns, funding,
   cost and stats are imported unmodified from
   `scripts/research/btc_multi_signal/stress/{evaluate,pipeline}.py`, and the
   order-selection helper from `drought/drought_core.py` where applicable. No file
   in `stress/` or `drought/` is modified.
2. Reproduction tolerance is 0.01 absolute on annual return (%), Sharpe and max
   drawdown (%) for each of A (expected 21.837, 1.469, 15.276) and B (expected
   19.321, 1.3163, 26.291), using unrounded floats. Reproduction stops the run on
   any mismatch. Minute-5 kline opens must equal `hourly.npz['o5']` (the reference
   minute-5 open) for every hourly row used; the check stops on mismatch.
3. Data loading follows `data.py`: for each UTC date use
   `D:/RTB-Flow/results/research_data/btcusdt/klines_1m/YYYY-MM-DD.parquet` if it
   exists, else `D:/RTB-Flow/data/btcusdt/klines_1m/YYYY-MM-DD.parquet`, read-only.
   The research Python is `D:/RTB-Flow/results/multi_signal/venv/Scripts/python.exe
   -X utf8 -B`, below-normal priority, under 4 GB RAM. Outputs are written only
   under `D:/RTB-Flow/results/multi_signal/maker/v10/`.

## 2. Minute indexing and the fill rule

4. Decision timestamp `t[idx]` is an hour close. Its execution/posting minute is
   minute 5 after the decision, timestamp `t[idx] + 5 min`, whose open is
   `hourly.npz['o5'][idx + 1]`. In minute-array coordinates (minute 0 =
   2020-01-01 00:00 UTC), decision `t[idx]` is minute `60 + 60*idx`, posting is
   minute `60*(idx+1) + 5`. The posting minute's own kline is allowed for fills:
   the order is posted at that minute's open, so all trades of that minute occur
   after posting and none before its open. A kline's low/high is the minute's
   traded range.
5. A limit order at limit `P` for a change `delta` has side `+1` (buy) if
   `delta > 0`, `-1` (sell) if `delta < 0`. With required penetration `p` bps
   (`0.5` base, `2.0` stress): a buy fills in a minute iff
   `(P - low) / P * 1e4 >= p`; a sell fills in a minute iff
   `(high - P) / P * 1e4 >= p`. A touch (0 bps through) is not a fill. The exact
   boundary (`.5` or `2.0` bps) fills, reading "by at least" inclusively. The
   fill price is the limit `P`.
6. Fill-rule minutes are minute timestamps in `[posting, deadline)` (posting
   included, deadline minute excluded), limiting to minutes strictly before the
   next decision's posting minute when required:
   - P1: deadline = posting + 15 min (`t_decision + 20 min`); 15 fill minutes.
   - P2: deadline = posting + 60 min (`t_decision + 65 min`); 60 fill minutes.
   - P3: deadline = posting + 240 min = minute 5 of the next decision
     (`t_decision + 245 min`); 240 fill minutes. At that deadline an unfilled
     order does not take; it merges into the next decision (section 3).
   - P4: four 15-minute windows: post at posting time, cancel/re-post at
     posting+15, +30, +45 at that minute's open; each window's limit is the
     open of its first minute; minutes of each window `[start, start+15)` use
     that window's limit. The deadline is posting+60 min (`t_decision + 65
     min`); if the fourth window is unfilled, deadline taker at the open of
     the deadline minute with 6.5 bps.
   "All minutes of the fill rule strictly inside [5, deadline)" is read as
   posting minute 5 <= minute offset < deadline offset; the deadline minute is
   the taker/re-post time and is not a fill minute of the expiring order.
7. Fees and costs: maker fill charge is fee 2.0 bps and no slippage; deadline
   taker charge is 6.5 bps total (5.0 fee + 1.5 slippage), matching the frozen
   reference cost. Reference execution is taker at the minute-5 open with 6.5
   bps per unit. The frozen reference return/cost is reproduced exactly by the
   same profit engine with policy `TAKER` (every change taken at the minute-5
   open with 6.5 bps).
8. Missing minutes: data inspection found no missing minute in
   2021-01-01..2026-12-15, and every minute-5 open matched `o5`. Conservatively,
   if a fill-interval minute is missing it is skipped (no fill evidence); if a
   deadline minute's open is missing, the first available open at or after the
   deadline and before the next decision posting (or window end) is used with
   taker cost; if none exists the reference minute-5 open is used with taker
   cost (saving 0). A missing re-post minute in P4 keeps the previous limit
   only for that minute? No: the re-post is cancelled; the next available
   re-post open starts the next window, and a missing window start is skipped
   without carrying the old limit. (None of these fallbacks is triggered by the
   observed data; they are declared only to make the engine total.)

## 3. P3 carry-over, window end, and profit engine

9. State is the actually held position `h` (starts 0 at window start). At each
   decision with frozen target `p_j`, the order change is `delta = p_j - h`
   (if zero, no order/cost; `h` remains `p_j`). For P1/P2/P4 an unfilled order
   is taken at its deadline, so `h` becomes `p_j` within the period. For P3, if
   the order is unfilled at its deadline (next decision's minute 5), it is not
   taken and `h` stays the old position; the unfilled change is not an order,
   is not charged, and is never counted in saving. At the next decision the new
   target is `p_{j+1}`, the new change is `p_{j+1} - h` (the old held position),
   and its reference minute-5 open is the next decision's open; the abandoned
   target `p_j` is never executed separately. This merges without charging or
   counting twice, and the old position earns price and funding during the
   unfilled interval.
10. At the last decision of each window there is no next decision to merge into.
    For P3 an order still unfilled at its deadline (the window's end minute-5
    open) is conservatively taken there with 6.5 bps (so it can never earn a
    maker saving by being dropped at the window boundary). For P1/P2/P4 the
    deadline is inside the final period and the normal deadline taker applies.
11. Profit is computed from actual fills and times for every policy. Decision
    period `j` spans `tau_j = t[idx_j] + 5 min` to `tau_{j+1} = t[idx_{j+1}] +
    5 min` (last period ends at `t[i1] + 5 min`, same as the frozen `nx`
    boundary). Within a period there is at most one fill/taker event (no partial
    fills). With `R_j = o5[idx_j+1]` and `R_next = o5[next_row+1]`:
    - no event (delta 0 or P3 carry): price PnL `h * (R_next/R_j - 1) * 1e4`;
    - event at fill minute with price `P_fill` and new held `h_new`: price PnL
      `h * (P_fill/R_j - 1) * 1e4 + h_new * (R_next/P_fill - 1) * 1e4`;
    - explicit trade cost `maker_fee * |delta|` for a maker fill (`maker_fee=2`
      base, `0` in the fee-0 descriptive) or `6.5 * |delta|` for a deadline
      taker / reference taker;
    - funding: hourly `F` events (row `i` timestamp = 2020-01-01 00:00 + `i`
      hours) in the period are charged `-position * F` (positive `F` is paid by
      longs, matching frozen `-p*fu`). A fill at minute `m` takes effect at that
      minute timestamp; events with timestamp >= `m` use the new position and
      events with timestamp < `m` use the old position. The frozen reference
      convention is thereby reproduced (fill at `tau_j` leaves all period
      events after it on the new position).
    Per-decision net result is `price_pnl - funding_charge - trade_cost`.
    Annual return, Sharpe and max drawdown use unmodified `evaluate.stats`.
12. Proof requirement: with policy `TAKER` (taker at minute-5 open, 6.5 bps)
    the per-decision PnL series must equal the frozen `evaluate.pnl_series`
    series exactly (max absolute difference <= 1e-9 in bps; reported), and the
    resulting stats must reproduce the frozen bases.

## 4. Saving, selection and gates

13. For each actual order with `delta != 0`, side `s = sign(delta)`, weight
    `w = |delta|`, fill price `P_fill` and reference minute-5 open `R`:
    `net_cost_bps = fee_bps + slip_bps + s * ((P_fill/R - 1) * 1e4)`, where
    `(fee, slip) = (2.0, 0.0)` for a maker fill and `(5.0, 1.5)` (sum 6.5) for
    a taker; `saving = 6.5 - net_cost_bps`. For a taker at reference `R` this
    gives `saving = 0`; a better buy price (`P_fill < R`) or better sell price
    (`P_fill > R`) gives positive saving. Weighted saving is
    `sum(w * saving) / sum(w)` over actual orders (P3 carried/merged away
    changes are not orders). Orders are grouped by the timestamp of the
    decision that posted them.
14. Step 1 selection on A uses unrounded floats: eligible iff weighted saving
    `> 0` (strict), strategy annual return `>=` frozen A annual, and Sharpe
    `>=` frozen A Sharpe ("not below" inclusive). Choose the eligible policy
    with the highest weighted saving; exact ties (difference `<= 1e-12`) broken
    by fixed order P1 < P2 < P3 < P4. If none is eligible, chosen is `null`,
    verdict is `NO IMPROVEMENT`, and B is descriptive only (no E gates).
15. Step 2 gates on B, once, for the selected policy only:
    - E1: weighted saving `>= 1.0` bps per unit (inclusive).
    - E2: month-block bootstrap. Blocks are the calendar months present in B
      by decision timestamp (2024-01 through 2026-12, including the partial
      final month). Each of 10,000 draws samples the same number of months
      with replacement from those blocks, seed 20261225, and computes the
      weighted saving of all orders in the drawn months; one-sided
      `p = (1 + count(draw weighted saving <= 0)) / (10000 + 1)` (zero counts
      against the policy). Pass iff `p <= 0.05`.
    - E3: strategy annual return `>` frozen B annual and Sharpe `>` frozen B
      Sharpe (strict "above"), and max drawdown `<=` frozen B drawdown + 1.0
      percentage point (inclusive "not more than 1 point larger").
    - E4: weighted saving computed separately on orders whose decision
      timestamp is in 2024, 2025 and 2026 is `> 0` in each year (strict).
    - E5: re-simulate the selected policy on B with required penetration 2.0
      bps (all else unchanged, including fees/deadlines/carry); weighted saving
      `> 0` (strict).
    Verdict: `IMPROVES` iff E1..E5 all pass; else `PROMISING` iff E1, E3 and
    E5 pass; else `NOT CONFIRMED`. No chosen policy gives `NO IMPROVEMENT`.
16. Order is enforced in the program: hash check and DECISIONS copy; load data;
    reproduce A and B bases and minute-5 opens (stop on failure); prove the
    `TAKER` profit engine on A and B; compute the four policies on A only, write
    an atomic timestamped UTC `selection.json` with the A results and selection;
    only then load/verify that selection file and compute all B policies, E
    gates, stress and descriptives. The B stage refuses to run without a valid
    timestamped selection file.

## 5. Descriptives (never used to choose)

17. Reported on both windows for all four policies: weighted saving (bps per
    unit), fill rate = maker-filled orders / nonzero orders by count (also
    weight-weighted fill rate by `sum(w)` reported), annual return, Sharpe, max
    drawdown. `TAKER` is reported for proof as well.
18. Filled vs unfilled (adverse selection / runaway): actual orders split into
    maker-filled orders and unfilled orders that were taken at a deadline (or
    forced at window end for P3); report count, weight, weighted saving for
    each group. P3 carried/merged-away changes are counted separately as
    carry events (count and weight) and are not placed in filled/unfilled or
    charged/saving-counted, avoiding double counting.
19. By size of change: fixed weight buckets `(0, 0.10]`, `(0.10, 0.25]`,
    `(0.25, 0.50]`, `(0.50, 1.00]` (change magnitude beyond 1 clipped in the
    last bucket for reporting), weighted saving, fill rate, count, weight.
20. Entries vs exits: entry/adding = `h == 0` or `h * delta > 0` (increases
    absolute exposure in the same direction); exit/reducing = `h != 0` and
    `h * delta < 0` (reduces or closes exposure; a sign reversal is classified
    exit by this rule, and its count is also reported). Weighted saving,
    fill rate, count, weight for each.
21. Maker fee 0 and 2: re-simulate each policy/window with maker fee 2.0 (base)
    and 0.0; report weighted saving (and the strategy metrics for both) so the
    fee contribution is visible.
22. Honesty/invariants: no policy, gate, selection rule or frozen model is
    changed after seeing results; the signal is unchanged; klines cannot show
    queue position, so an `IMPROVES` result only means worth measuring live.

## Corrections after verification (2026-12-25)

The exclusion of carried changes adopted in point 18 (P3 carried/merged-away
changes are not orders and are not charged or saving-counted) was favourable to
maker orders, contrary to the rule stated at the top of this file that ambiguous
points are resolved with the reading less favourable to maker orders wherever a
choice exists. For P3 it makes the sealed saving 4.5 bps by construction and makes
E1, E2, E4 and E5 unable to fail. The honest saving includes those carries; see
the corrected RESULT.md. The sealed protocol and the pre-result choices above are
unchanged.
