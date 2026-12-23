# BTC Combo Study (C1–C4)

Research-only BTCUSDT combination study for the owner request (L1/L2 in
[`odd/tasks/btc-combo.md`](../odd/tasks/btc-combo.md)). It combines four
previously defined weak signals into one fixed rule, tests it on the same
historical window, and records the result. **NOTHING here is out of sample:
every component was examined before on this window, and all four components were kept
because they looked positive on this window: C1 was picked from 162 rule rows, and
C2, C3 and C4 each failed their own confirmation. The bootstrap and
timing-null p-values do not account for selection. This study can only discard
the combination, never confirm it.** It never feeds the Signal Engine or bots,
never touches the Cribado cache or its hashed surface, and is not paper/real
evidence.

## Frozen preregistration

The authoritative preregistration is copied verbatim under `## Specs` in
[`odd/tasks/btc-combo.md`](../odd/tasks/btc-combo.md): S1 components/admission,
S2 sum/4 exposure and netting, S3 costs/funding/sensitivity, S4 window and
non-out-of-sample disclosure, S5 statistics/null/beta, S6 discard gates,
S7 live-candidate meaning, S8 fixed live evidence rule. Pre-coding ambiguous
choices are recorded as L3 in that file.

## Result

- **NOT DISCARDED.**
- Blind recomputation agreed (1,631 trades, six gates).
- Sharpe by period: 1.53 (2021-23), 0.83 (2024 on), 0.30 (2025-26).
- Planning Sharpe 0.3-0.5 with zero plausible (verifier's judgement, not a
  measurement).
- S8 power of about 16% at Sharpe 0.4 versus 10% false-pass.

## Components (exact reuse, no retuning)

| Id | Name | Source rule | Decision slots UTC | Hold | Sides / entry |
|---|---|---|---|---:|---|
| C1 | `donchian_long` | swing_horizon `donchian_1d_lb20` | 00:00 daily | 12h | LONG only; T+5min |
| C2 | `funding_neg_long` | positioning P1 | 00/08/16 | 24h | LONG only; T+5min |
| C3 | `smart_vs_crowd` | positioning P4 | 00/04/08/12/16/20 | 24h | both; T+5min |
| C4 | `coinbase_premium` | external Q1 | 00/04/08/12/16/20 | 24h | both; T+5min |

- C1 uses contiguous complete UTC 1D bars built from the read-only 1m adapter
  (`_iter_tf_bars`), resetting on incomplete/gap days; strict
  `close > max(high of previous 20 completed bars)`, LONG only. Exit is
  `entry + 720min` (the only change versus swing_horizon is entry at T+5min).
- C2/C3/C4 reuse positioning_study/external_study feature functions, causal
  thresholds (trailing 180 days excluding current, 80% sample floor, expected
  540/1080/1080), signal functions, admission and loaders, including the
  truncated-spot-hour rule (`close_time == open_time + 1h - 1ms`). Missing
  feature/threshold -> side 0.
- Admission is greedy non-overlapping per component with both sides together;
  split-censored/entry/path-unavailable admitted trades consume admission.

## Exposure, costs, funding, daily marking

- Exposure is `(C1+C2+C3+C4)/4`, always divided by 4 (missing component = 0).
  Only component trades with outcome status `scored` and completely known
  funding contribute exposure; other admitted/skipped trades contribute 0.
- Exposure changes only at component entry/exit timestamps; simultaneous
  changes are netted before charging cost. Primary cost is 6.5 bps per unit
  of |net change in exposure| (13 bps full round trip); sensitivity uses 5.5,
  10 and 2 bps per unit (2 labelled "maker, optimistic: assumes every order
  fills").
- Cost savings are reported separately: **netting saving between components**
  = sum of standalone portfolio costs - combination cost (the identity used),
  and **rollover saving** = cost not paid because a component rolls into its
  own next same-side trade, i.e. 13 bps x active component trades / 4 minus
  the standalone costs. A clearly labelled sensitivity charges **13 bps on
  every component trade (no free rollover)** (i.e. nominal full round-trip
  cost per component trade, no netting at all) and reports annualized net,
  Sharpe and per-year net; it is not used by any gate.
- Funding applies to exposure held at 00/08/16 UTC settlements with
  `entry < ts <= exit`; long pays positive rates. Daily `funding_bps` follows
  the repository trade sign convention (positive = paid) and daily
  `net_bps = gross_bps - cost_bps - funding_bps`.
- Daily return date D is the piecewise simple return from 00:00 UTC D to
  00:00 UTC D+1 on exact 1m opens, split at entry/exit timestamps; daily
  returns are summed without compounding. Window is 2021-03-01..2026-12-20
  inclusive (2,121 daily rows). Zero-exposure intervals require no price.

## CLI and exact parent run command

Required input flags match `scripts/research/external_study.py` (plus
`--output`): `--data-dir --extra-klines-dir --metrics-file --funding-file
--premium-file --spot-1h-file --spot-prehistory-dir --external-dir`.
Optional: `--low-priority --bootstrap-draws` (10000), `--timing-null-draws`
(10000), `--seed` (12345), `--min-free-ram-gb` (0.5), `--max-rss-gb` (2.5),
`--reconcile-positioning-dirs DISCOVERY_DIR CONFIRMATION_DIR`,
`--reconcile-external-dirs DISCOVERY_DIR CONFIRMATION_DIR`.

Exact full-window command for the parent (T1 did **not** run this on real
inputs and computed no real combined outcome):

```bash
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B \
  scripts/research/combo_study.py \
  --data-dir D:/RTB-Flow/data \
  --extra-klines-dir D:/RTB-Flow/results/research_data/btcusdt/klines_1m \
  --metrics-file D:/RTB-Flow/results/research_data/btcusdt/futures_metrics_5m.parquet \
  --funding-file D:/RTB-Flow/results/research_data/btcusdt/funding_rates_2020_2026.json \
  --premium-file D:/RTB-Flow/results/research_data/btcusdt/premium_index_1h.parquet \
  --spot-1h-file D:/RTB-Flow/results/research_data/btcusdt/spot_klines_1h.parquet \
  --spot-prehistory-dir D:/RTB-Flow/results/research_data/btcusdt/spot_klines_1m_grid \
  --external-dir D:/RTB-Flow/results/research_data/btcusdt/external \
  --output D:/RTB-Flow/results/combo_study/btc_combo_full_v1 \
  --reconcile-positioning-dirs \
    D:/RTB-Flow/results/positioning_study/btc_positioning_discovery_v1 \
    D:/RTB-Flow/results/positioning_study/btc_positioning_confirmation_v1 \
  --reconcile-external-dirs \
    D:/RTB-Flow/results/external_study/btc_external_discovery_v1 \
    D:/RTB-Flow/results/external_study/btc_external_confirmation_v1 \
  --low-priority
```

Exit codes: `0` artifacts written and `label` printed; `2` invalid input,
IO/refusal or reconciliation mismatch with empty stdout and no output
directory; `3` memory abort.

## Artifacts (deterministic, atomically published)

- `SUMMARY.md`: S4 non-out-of-sample disclosure first (including the
  selection disclosure), then the 4-column S6 gate table, statistics, cost
  sensitivity (2 bps maker-optimistic label and the 13 bps no-free-rollover
  sensitivity not used by gates), per year, per-component standalone/LOO
  decomposition, correlation matrix, beta/alpha, S8 live rule + power,
  determinism, and reconciliation boundary-linked differences. P-values below
  1/draws print as `< 1/draws`, never 0, and both selection-unadjusted
  p-values say they do not account for selection.
- `gates.json`: label/gates a–f, config, stats, subperiod, quarter removal,
  bootstrap, timing null, disclosure and selection disclosure, component
  standalone/LOO, correlation, netting and rollover savings, decomposition
  identity diff, beta/alpha, cost sensitivity including the
  `no_free_rollover` sensitivity (`used_by_gates: false`), power estimate,
  live evidence rule, reconciliation.
- `daily.csv`: date, gross/funding/cost/net bps, turnover, time-weighted
  exposure, abs exposure, minutes exposed, netting/rollover savings,
  standalone/raw/no-netting cost and net columns, sensitivity net columns
  (`net_5_5bps`, `net_10bps`, `net_2bps`).
- `exposure_changes.csv`: each netted timestamp change with before/after
  exposure, net delta, raw abs delta, cost, standalone cost, raw cost, netting
  saved, rollover saved and component deltas.
- `components.csv`: all admitted component trades with decision/entry/exit
  times, side, status, prices, gross/funding bps and standalone quarter-weight
  trade net.
- `per_year.csv`: yearly totals, annualized, volatility, Sharpe, drawdown,
  turnover, exposure time, netting/rollover savings, no-net sensitivity totals
  and sensitivity totals.
- `null.csv`: month-block bootstrap and joint timing-null rows (observed,
  CI, p-value, bootstrap `draw_mean`/`draw_sd`, timing-null
  `null_mean`/`null_sd`, draws/seed); the bootstrap mean is not labelled
  `null_mean`.

## Statistics, gates, null, reconciliation

- Years = days/365; annualized return bps = sum daily net bps / years;
  volatility = daily sample std (ddof=1) (annualized x sqrt365); Sharpe =
  mean/std x sqrt365 (None if <2 days or std<=0); max drawdown on cumulative
  summed bps; time with exposure = fraction of window minutes with |exposure|>0;
  average |exposure| = time-weighted mean |exposure|; turnover per year =
  total sum |delta exposure| / years.
- S6 gates: (a) full annualized >0; (b) 2024-01-01..2026-12-20 annualized >0;
  (c) minimum remaining annualized over removing each calendar quarter >0;
  (d) month-block bootstrap p<=0.05; (e) all four leave-one-out annualized >0
  (denominator stays 4); (f) portfolio Sharpe strictly greater than best finite
  single-component Sharpe. All pass = `NOT DISCARDED`, else `DISCARDED`.
- Joint timing null shifts all four signal day-series together by one whole-day
  circular offset with min(k, n-k)>=10 days, rebuilding admission/costs/funding
  on target-day outcomes; one-sided
  `p=(1+#{null mean >= observed mean})/(valid draws +1)`, 10000 draws fixed
  seed; unique offsets evaluated once.
- Decomposition: standalone components use 1/4 weight with their own cost
  (including free same-side rollover within a component). Netting saving
  between components = sum of standalone costs - combination cost; the
  identity `sum standalone net + netting saving = portfolio net` holds and is
  asserted. Rollover saving (13 bps x active component trades / 4 - sum
  standalone costs) is reported separately and is not added again in that
  identity. LOO removes a component but keeps the /4 denominator.
- Beta/alpha regress combo daily net bps on BTC 00:00-to-00:00 open returns
  (sample covariance/variance ddof=1); alpha daily bps and annualized
  (x365); paired days reported.
- S8 power estimate uses the study's annualized Sharpe with a normal
  approximation over 180 days: power = Phi(SR*sqrt(180/365) - z_0.90),
  documented as ignoring the 120-trade floor and block dependence.
- Reconciliation maps C2->P1, C3->P4 (positioning dirs) and C4->Q1 (external
  dirs). Old `trades.csv` rows must match rebuilt stage-separated trades on
  entry time, side, status, gross and funding (with old 2024-01-01T00:00Z
  split-cancellation and fresh confirmation admission); mismatch exits 2.
  Continuous-window vs stage-separated differences are tolerated and listed
  in `gates.json` and `SUMMARY.md` only when causally linked to that old
  boundary: the split-censored crossing trade and the admission restart chain
  that follows until both sequences coincide again. Anything else is refused
  with exit 2.
- p-value printing: a p below its resolution (e.g. 0 bootstrap exceedances)
  is printed as `< 1/draws`, never as 0. The bootstrap and timing-null
  p-values are explicitly labelled as not accounting for selection.

## Shared pure signal function for T2 (live logger)

Module: `backend_nautilus/analysis/combo_study/signals.py`. The historical
engine and T2 must call exactly this code:

```python
evaluate_component_signal(
    component: str,              # 'C1' | 'C2' | 'C3' | 'C4'
    T_abs: int,                  # absolute UTC minute (day.toordinal()*1440 + minute)
    inputs: SignalInputs | None = None,
) -> ComponentDecision
```

`SignalInputs(history=(), prior_daily_bars=(), decision_daily_bar=None,
funding_rates=None, metrics=None, coinbase=None, spot=None)` carries only
inputs up to T. `ComponentDecision(component, decision_abs, feature,
thresholds, side, valid, reason)` returns the feature, thresholds (p10/p90 or
high_20/low_20), side in {-1,0,1}, validity and explicit reason
(`signal_long`/`signal_short`/`no_signal`/`feature_missing`/
`threshold_unavailable`/`state_not_ready`/`invalid_bar`/`not_decision_slot`).
Missing data is always side 0 and never raises. T2 maintains causal histories
and calls this function at the component's scheduled decision slots; it does
not reimplement feature/threshold logic.

## Implementation and safety

Package `backend_nautilus/analysis/combo_study/` (`models.py`, `signals.py`,
`portfolio.py`, `stats.py`, `reconcile.py`, `engine.py`, `report.py`,
`cli.py`), script `scripts/research/combo_study.py`, synthetic tests
`backend_nautilus/tests/analysis/test_combo_study.py`. Reuses swing_horizon
(_iter_tf_bars/1D rule semantics), positioning_study (features, thresholds,
outcomes, funding, admission, bootstrap, sample_null_offsets) and
external_study (Q1 feature/signal/loaders) unchanged; no Cribado hashed
surface edits. Bounded one-day streaming; target RSS <2.5 GB / low priority
optional. T1 computes no real historical outcomes.
