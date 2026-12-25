# V11 DOM dynamics — interpretation choices

Written 2026-12-25T15:04Z, after the protocol sha256 check
(`82af5e9cb05409629a199f8a4cdfc43e3a1a28a60d751c7c24ae13600dc8fe85`, matching
`D:/RTB-Flow/results/multi_signal/PROTOCOL_V11_DOM_DYNAMICS.sha256`, first line
timestamp `2026-12-25T14:57:38Z`) and the byte-identical copy to
`scripts/research/btc_multi_signal/reference/PROTOCOL_V11_DOM_DYNAMICS.md`, after
read-only inspection of the frozen modules, `hourly.npz`, `dom_hourly.parquet`,
`pred_v3.parquet`, and one sample of the Binance bookDepth and footprint files, and
BEFORE any return number, feature-return evaluation, model fit or gate was computed.
Ambiguous points are resolved below; where a stricter or more conservative literal
reading exists it is chosen and stated. Nothing here changes after results.

## 1. Frozen inheritance, grid and windows

1. Data, decisions, returns, funding, costs, position rule, metrics and episode
   definitions are imported unmodified from
   `scripts/research/btc_multi_signal/{stress,improve,response}`:
   `stress/{features,train,pipeline,evaluate,gates}.py`, `improve/improve_core.py`,
   `response/response_core.py`. No file in those directories is edited. Hourly rows
   are `t[i] = 2020-01-01 01:00 UTC + i hours` (`n = 61056`, last row
   `2026-12-19 00:00`, the close of the hour starting `2026-12-18 23:00`). Decisions
   are the frozen 4 h grid (`t[idx].hour % 4 == 0`), executed 5 minutes after the
   decision (`o5[idx+1]`), cost 6.5 bps per unit of position change plus funding,
   `AN = 2190`, `evaluate.stats` simple annualization.
2. Models are the frozen family: Ridge `alpha=5000` on `np.nan_to_num` of the float32
   matrix and LightGBM `stress.train.FROZEN_GBM` (mean of 5 seeds `random_state=1..5`
   for 5-seed results; `random_state=1` only for the G3 real/fake one-seed models),
   targets 8/24/72 h, purge 73 h, odd-hour training rows, `ok_mask_for`, monthly
   past-only retraining. **Machine constraint of this task: LightGBM `n_jobs=3`, one
   fit at a time, process priority BELOW_NORMAL set and verified.** No BLAS override.
   The 132 v1 inputs are `Bp` (101) + `Dm` (31) from `stress.features.build_features`
   on `hourly.npz` and `dom_hourly.parquet`.
3. Windows: full reproduction `[2024-01-01, 2026-12-15)`; IN SAMPLE
   `[2024-01-01, 2025-07-01)` (includes through 2025-06-30 20:00 UTC decision);
   OUT OF SAMPLE `[2025-07-01, 2026-12-15)` (starts 2025-07-01 00:00 UTC), both using
   `pipeline.decision_indices` (upper bound exclusive). The two windows partition the
   v1 examination window exactly. Monthly prediction schedule for the 5-seed candidate
   models (C1/C2) is the frozen `train.MONTH_STARTS` `2023-07-01..2026-12-01` (42
   months), needed for the pre-window signal warm-up of both windows. For OOS-only
   runs (G3 real/fakes and G5 delayed, only evaluated on `[2025-07-01,2026-12-15)`),
   the monthly fit loop starts at `2024-12-01` instead of `2023-07-01` (25 months):
   because every monthly fit is independent and past-only and the frozen causal
   percentile (180-day/1080-decision look-back) and `N` (60-day/1440-hour) at the
   first OOS decision only need predictions from 2024-12 onward, this produces the
   same OOS predictions/positions as fitting all 42 months while saving unused fits.
   No evaluated month's fit changes.

## 2. Binance bookDepth acquisition and hourly proof

4. Download `https://data.binance.vision/data/futures/um/daily/bookDepth/BTCUSDT/
   BTCUSDT-bookDepth-YYYY-MM-DD.zip` for every day 2023-01-01..2026-12-18. Each zip is
   fetched in memory (never written to disk), its SHA-256 is verified against the
   published `.zip.CHECKSUM` first token before parsing, and the parsed day is written
   atomically as `D:/RTB-Flow/results/research_data/btcusdt/bookdepth_30s/YYYY-MM-DD.parquet`
   with columns `ts` (int64 epoch milliseconds) and `b5,b4,b3,b2,b1,a1,a2,a3,a4,a5`
   (float64; pivot of `percentage` values `-5..-1` and `1..5` of `depth` with last
   value per timestamp, exactly the pivot of `results/multi_signal/dom.py`; no bad-row
   filter at storage time, so the full dom.py reconstruction can be applied later).
   At most 4 download workers at a time (concurrent futures), resumable (existing
   readable daily parquet skipped), no zip retained.
5. Proof: on random days (fixed seed recorded in the proof JSON, at least 8 days
   spanning 2023..2026 including a day in 2025-04-16..05-19) rebuild the hourly mean
   and snapshot count from the new daily parquets with the exact `dom.py` rules
   (concatenate, sort, drop duplicate timestamps keeping first, drop rows with any
   depth `<=0` or NaN, rename columns, `h = (ts - 1577836800000)//3600000`, mean and
   count) and compare `b1..b5,a1..a5,n` against `dom_hourly.parquet` with maximum
   absolute difference and exact count equality. Also report a full-range rebuild
   comparison. Any mismatch stops before features or returns.

## 3. Five-minute flow bins, attacks, snapshots and stale book

6. Footprint files used are `footprint_1m/YYYY-MM-DD.sz.parquet`, read for every day
   2023-01-01..2026-12-18. `net` of a minute is the sum over the four size tiers of
   `q_buy_tj - q_sell_tj` (base BTC units). Five-minute bins are aligned to UTC clock
   boundaries (`[bin_start, bin_start+5m)` with `bin_start = 2020-01-01 00:00 UTC +
   b*5m`); the bin `net` is the sum of its 5 minutes, and a bin with missing minutes
   is missing (not filled). No footprint data before 2023-01-01 is used.
7. A bin is an attack if `|net|` is **strictly** above the 75th percentile of the
   immediately previous 288 five-minute bins (previous 24 h, current bin excluded;
   linear-interpolation percentile as `numpy.percentile`/pandas default, requiring all
   288 previous bins finite, otherwise not an attack). Attack on asks iff `net > 0`,
   on bids iff `net < 0`. The first 24 h (2023-01-01) therefore has no attacks.
8. Snapshots: raw bookDepth snapshots are sorted by stamped timestamp and duplicate
   timestamps keep the first. A snapshot is valid for a side only if that side's 1%
   depth (`b1` or `a1`) is finite and `> 0`; rows with invalid used depths stay
   missing. **Stale book**: for each side independently, walk snapshots forward; if the
   side's depth has remained equal to the same value continuously from a run's first
   snapshot and the current snapshot timestamp minus that run's first timestamp is
   `>= 10 minutes` (600,000 ms), the side's depth at this and all later snapshots of
   that equal run is stale and counts as missing (stale values are removed before
   measures; the frozen 2025-04-16..05-19 book is therefore missing after its first
   10 minutes of unchanged values). A snapshot's imbalance is usable only if both
   `b1` and `a1` are valid and non-stale for that snapshot. A snapshot stamped at
   exactly a bin/hour end is NOT used for that bin/hour: only timestamps
   `[bin_start, bin_end)` / `[hour_start, hour_end)` are used, matching the task's
   "snapshots stamped before the bin end only".
9. Per-bin depth: for each 5-minute bin, `depth(side)` is the last raw snapshot
   stamped inside `[bin_start, bin_end)`; if that last snapshot's side is stale or
   invalid, the bin depth is missing (no fallback to an earlier snapshot). HOLD/PULL/
   RECOVER/FLICKER below use these non-stale per-bin/per-snapshot values.
10. Per-bin measures on attacked sides:
    - `HOLD_t(side) = log(d_t / d_{t-1})` (change from previous bin's last snapshot to
      the attack bin's last snapshot).
    - `PULL_t(side) = log(d_{t-1} / d_{t-3})` (over the 10 minutes before the attack
      bin starts, i.e. from the end of bin `t-3` to the end of bin `t-1`).
    - `RECOVER_t(side) = log(d_{t+6} / d_t)` (from the attack bin's end at `t` to
      bin `t+6`'s end, exactly 30 minutes later). Its value is only available at
      `bin_end(t) + 30 min = end of bin t+6`; at an hourly close it enters the mean
      only after that time (implemented as: for the current hour, only bins `0..5`
      of that hour are recover-available; all bins of earlier hours in the window
      are available).
    Missing depth at any required endpoint makes that attack-bin measure missing.
11. `FLICKER` (no attack required, per side): within a bin, take consecutive snapshots
    (valid non-stale for that side) whose timestamp difference is exactly 30,000 ms;
    the per-bin FLICKER is the sample standard deviation (`ddof=1`) of their log depth
    changes `log(d_k/d_{k-1})`; fewer than 2 such changes makes it missing.
12. `PERSIST` (not per side, no attack required): at each hourly close and for each
    trailing window `w in {4,24,72} h`, use all usable snapshots stamped in
    `[t[i]-w*h, t[i])`; `imb = (b1-a1)/(b1+a1)`; if snapshots exist and the mean
    `imb` is non-zero, `s = sign(mean_imb)`, `PERSIST = s * share(sign(imb) == s)`,
    else missing.

## 4. Hourly summaries and 15 columns (or 9 for C2)

13. Hourly raw series at hour close `t[i]` use the trailing window of `w in {4,24,72}`
    whole hours ending at `t[i]`, i.e. bins/hours with end `<= t[i]` (a bin ending
    exactly `t[i]` is known at the hour close). For HOLD/PULL/RECOVER: for each side,
    the mean of the finite attack-bin measure over the attack bins of that side in the
    trailing window (attacks on bids for bid value, attacks on asks for ask value; no
    attacks or no finite measure -> missing, never zero-filled); the raw column is
    `bid_mean - ask_mean` (missing if either side is missing). For FLICKER: mean over
    all finite bins in the window per side, then `bid_mean - ask_mean`. PERSIST is
    already one signed number per window (not bid-minus-ask).
14. Names (15 columns, in this fixed order):
    `DOM_HOLD_4, DOM_HOLD_24, DOM_HOLD_72, DOM_PULL_4, DOM_PULL_24, DOM_PULL_72,
    DOM_RECOVER_4, DOM_RECOVER_24, DOM_RECOVER_72, DOM_FLICKER_4, DOM_FLICKER_24,
    DOM_FLICKER_72, DOM_PERSIST_4, DOM_PERSIST_24, DOM_PERSIST_72`.
    C1 = all 15; C2 = the 9 `DOM_HOLD_*`, `DOM_PULL_*`, `DOM_RECOVER_*` columns only.
15. Every raw column is standardized by its own trailing 60 days using the frozen Z
    (`rolling(1440, min_periods=1000)` mean/std, `((x-m)/s).clip(-4,4)`, pandas
    skip-NaN, zero variance -> NaN) and saved float32 with the base features. Missing
    stays missing before and after Z. No forward fill or interpolation.
16. Causality is enforced in code and proven on real data by a garbage-future test at
    `2025-01-15 12:00 UTC` (and in synthetic tests): all snapshots/flow bins strictly
    after the cutoff are replaced by garbage, features at rows `t <= cutoff` must be
    bit-identical (NaN pattern equal, max abs diff `<= 1e-12`). The 5-minute attack
    threshold, RECOVER 30-minute availability, stale flag and hourly windows are all
    causal by construction.

## 5. Reproduction, IN SAMPLE selection and order

17. Before any candidate number: reproduce v1 with frozen `pred_v3.parquet` prefix
    `base_dom` on `[2024-01-01,2026-12-15)`: annual 19.321%, Sharpe 1.3163, drawdown
    26.291% each within 0.01 absolute; retrain `base_dom` month 2024-01 (features
    `Bp+Dm`, schedule `[2024-01-01]`, ridge + 5 GBM seeds, `n_jobs=3`) and require
    max absolute difference to the corresponding `pred_v3` columns on
    `t in (2024-01-01,2024-02-01]` `<= 1e-9`. Any failure stops.
18. IN SAMPLE: base is frozen v1 (`pred_v3` `base_dom`, 5 seeds) evaluated on
    `[2024-01-01,2025-07-01)`. Candidates C1 (132+15 features) and C2 (132+9
    features) are trained with the frozen B schedule and 5 seeds, evaluated with the
    frozen pipeline on the same IN SAMPLE decisions. Eligible iff
    `Sharpe >= v1_Sharpe + 0.05` and `annual >= v1_annual` (unrounded). If both are
    eligible choose the higher Sharpe (exact tie -> fixed order C1 then C2); if one,
    choose it; if none, chosen = null / verdict NO IMPROVEMENT and the OOS part is
    descriptive (no gates, no 100 fakes). Before any OOS gate or OOS candidate result,
    write an atomic timestamped `selection.json` with `chosen`, in-sample metrics and
    eligibility; the program refuses to run the OOS stage without a valid timestamped
    selection file (`improve_core.load_selection_checked`). Plan (`shifts` list etc.)
    is saved before the first candidate fit.
19. OUT OF SAMPLE `[2025-07-01,2026-12-15)`: evaluate v1, C1 and C2 (5 seeds) for the
    required table. Gates apply only to the chosen candidate, with unrounded values:
    - G1: `candidate_Sharpe >= v1_Sharpe + 0.10` AND
      `candidate_annual >= v1_annual`.
    - G2: `candidate_drawdown <= v1_drawdown`.
    - G3: 100 circular time shifts (`np.roll` by `24*k` rows on the full 61,056-row
      axis, all added columns of the chosen candidate rolled together, `k` drawn
      uniformly with replacement from `[30, 2544-30]` with
      `np.random.default_rng(20261225)`, saved in `plan.json` before fits). Real and
      each fake model use ONE tree seed (`random_state=1`, ridge unchanged), same
      OOS monthly schedule, evaluated on OOS decisions; one-sided p of OOS Sharpe
      `= (1 + #{fake_Sharpe >= real_one_seed_Sharpe}) / 101`, pass iff `p <= 0.05`.
      The p-value is computed/logged only after all 100 valid per-shift result files
      exist; an early p-value attempt raises. If no candidate is eligible, skip the
      100 fakes.
    - G4: on OOS, zero each series' own 5 best episodes
      (`evaluate.remove_episodes(x, position, n_best=5, n_worst=0)`, frozen episode
      definition) for candidate and v1 separately; pass iff candidate residual annual
      return is strictly greater than v1 residual annual return.
    - G5: shift all added columns of the chosen candidate forward by 1 hour without
      wrap (`DataFrame.shift(1)`, first row NaN), retrain with 5 seeds and the frozen
      schedule, evaluate on OOS; pass iff its OOS Sharpe gain over v1 is strictly
      positive (`delayed_Sharpe - v1_Sharpe > 0`); annual gain also reported.
    Verdict: `IMPROVES` iff G1..G5 all pass; `PROMISING` iff G1 and G3 and at least
    one of G2/G4/G5 pass; otherwise `NOT CONFIRMED`. With no eligible in-sample
    candidate: `NO IMPROVEMENT` (the rest descriptive).

## 6. Reported table metrics and outputs

20. Table v1/C1/C2 on each window: annual return and Sharpe and max drawdown from
    `evaluate.stats`; longest stagnation in days = maximum number of 4-hour decision
    intervals between successive new equity highs (using cumulative net pnl in bps,
    including a floating/ongoing underwater period through the last decision; an
    interval is 4h, so days = intervals/6); trades = number of maximal episodes of
    equal non-zero sign of `position`; profit factor = sum of positive per-decision
    net pnl divided by absolute sum of negative per-decision net pnl (null if no
    negative pnl).
21. Outputs in `D:/RTB-Flow/results/multi_signal/domdyn/v11`: `DECISIONS.md`,
    `plan.json`, `reproduction.json`, `data_proof.json`, `features_meta.json`,
    `pred/` per-run prediction parquets (atomic, reused only if readable/full length/
    all expected columns), `shifts/shift_NNN.json` (atomic, one per shift, reused only
    if complete/valid), `selection.json`, `results.json`, `run.log`, `RESULT.md`,
    and the `watch_v11.py` restart supervisor copy. Work script sources live in
    `scripts/research/btc_multi_signal/domdyn/`; tests in
    `backend_nautilus/tests/analysis/test_multi_signal_domdyn.py`.

## Honesty note

These 15 columns were never computed by earlier studies; both periods were seen by
earlier studies of this line and this is idea number 11 on these years. One run, no
tuning; v1 stays frozen; a pass needs independent verification.
