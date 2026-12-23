# BTC Donchian Robustness Study (daily lb20 LONG, 720m hold)

Research-only robustness diagnostic for the already-selected daily Donchian
LONG rule `donchian_1d_lb20` with a 720-minute hold. It measures concentration,
net-of-cost/funding, stop variants, a circular-shift timing null and an unseen
spot proxy. It never feeds the Signal Engine or bots, never touches the Cribado
cache or its hashed surface, and is not strategy approval, certification or
promotion evidence. `PASS` only means it is worth writing a tradable YAML with
a stop and validating it with a fresh Replay Nautilus (S11).

## Frozen specs

- **Candidate (S1).** LONG daily Donchian from the read-only
  `backend_nautilus/analysis/swing_horizon` package, rule
  `donchian_1d_lb20`, hold `720` minutes: completed 1D UTC close strictly
  above the max high of the previous 20 completed 1D bars; entry next 1m open;
  exit open at entry+hold; same greedy non-overlap admission and
  path-completeness rules. Primary cell `N=20/H=720`; the 25-cell grid
  `N={10,15,20,30,55}` x `H={240,480,720,960,1440}` is context. All cells are
  LONG-only.
- **Windows (S2).** Seven yearly windows `y2020..y2026` exactly as in the
  plateau study (`y2020` 2020-01-02..2020-12-31, ..., `y2026`
  2026-01-01..2026-12-12), pooled = `seen` by trade-count-weighted aggregation
  of yearly trades (no pooled re-run, no year-boundary admission change).
  **These data were already used to pick the rule: nothing on `seen` is
  out-of-sample.** Reuses plateau semantics read-only: 55 UTC-day warmup
  capped at 2020-01-01, all cells gated until 55 prior completed 1D bars,
  fresh state/admission per yearly window.
- **Costs (S3).** 13 bps round-trip taker primary; 11 and 20 bps reported.
- **Funding (S4/S5).** Read-only JSON of `[timestamp_ms, rate]` rows (object
  with `rows` or top-level list). Timestamps are normalized to the nearest
  00/08/16 UTC 8h grid within +/-60,000 ms; duplicates after normalization,
  non-finite/boolean/out-of-tolerance rows or `|rate| > 0.0075` fail closed.
  `funding_bps` is the signed cost `side * sum(rate * 10000)` over settlements
  with `entry < ts <= exit` (long pays positive rates). Per trade,
  `net = gross - cost - funding_bps`. Any settlement in the hold interval
  missing from the table makes the trade `funding unknown`: excluded from
  net-of-funding statistics and counted. A trade crossing no settlement is
  funding-known with zero funding.
- **Concentration (S6).** Primary cell net-of-funding (known subset): mean,
  median, win rate (strict `> 0`), profit factor (sum positive / abs sum
  negative; undefined if no losses or no wins), worst trade, max drawdown of
  the cumulative net curve ordered by entry (largest peak-to-trough drop from
  peak 0, positive magnitude), net share of top 1/2/5/10% of trades
  (`ceil(pct*N)`), net mean after removing top 5% (`ceil`), same after
  removing top and bottom 5%, leave-one-year-out net means over the seven seen
  years, per-year table. Bootstrap 95% CI resamples active UTC calendar
  months as blocks (trade-count weighted mean), 10,000 draws, fixed seed
  12345, percentile CI.
- **Timing null (S7).** Circularly shift daily breakout signals over eligible
  decision-day slots within each yearly window; one uniform offset per year,
  shared by all 25 cells in one draw; original signal at slot `j` moves to
  `(j + s) mod L`. Rebuild per cell/year greedy admission (non-scored outcomes
  still consume admission) and outcomes. 10,000 draws, fixed seed 12346.
  Statistic is net-of-cost before funding (`gross - 13`) pooled by trade
  count. (a) primary cell mean; (b) max over the 25 cells with >=1 scored
  trade. One-sided `p = (1 + #{null >= observed}) / (draws + 1)`; observed is
  the identity-shift value.
- **Stops (S8).** Long only, exact 1m path from entry through `exit_minute-1`
  (entry bar included; normal exit open is not a stop-scan bar). Distance
  `k * ATR14` with ATR14 over the 14 completed 1D bars up to and including the
  decision day; `k in {1.0,1.5,2.0,3.0}`, primary `k=2.0`. Trigger on first
  bar with `low <= stop_price`; base fill `min(stop_price, bar_open)` minus
  5 bps multiplicative extra slippage (`base * (1 - 5/10000)`); stop exit
  timestamp is the trigger bar start for funding (`entry < ts <= trigger`).
  Entry bar can trigger. Non-triggered variants equal no-stop. Evaluated on
  no-stop scored trades. Report S6 headline stats per k, stop-hit rate, worst,
  drawdown vs no stop, and no-stop MAE distribution `p50/p90/p95/max` where
  `MAE = max(0, (entry - min(low entry..exit-1)) / entry * 10000)`.
- **Unseen spot (S9, amended by Log L3).** BTCUSDT SPOT 1m klines
  2017-08-17..2019-12-31, window `spot_2017_2019`, same rule, cost 13 bps,
  no funding. **Spot is a proxy for the perpetual; it is not the perpetual.**
  PRIMARY rule (used by G6, monthly CI, per-year, stops and grid): a 1D bar is
  valid when at least 800 of its 1440 1m slots exist and its last 1m slot
  (23:59) exists; OHLC come from available valid minutes; an invalid or
  missing day resets daily history (Donchian and ATR). Trades still require
  every 1m bar from entry through exit inclusive; missing path bar =
  `path_unavailable` (no trade), including for stop variants. SECONDARY
  (reported only, never used by the verdict): strict rule requiring all 1440
  slots. Futures `seen` windows keep the strict rule unchanged. Spot per-year
  rows group by entry UTC year (`y2017`,`y2018`,`y2019`).
- **Verdict (S10, computed by code).**
  - G1 seen: primary net-of-funding mean > 0 and monthly-block CI low > 0.
  - G2 seen: net mean after removing top 5% of trades > 0.
  - G3 seen: every leave-one-year-out net mean > 0.
  - G4 seen: timing null (b) p <= 0.05.
  - G5 seen: primary stop k=2.0 net mean > 0 and >= 70% of no-stop net mean,
    and at least 3 of the 4 k values keep net mean > 0.
  - G6 unseen: spot primary net mean > 0 with >= 30 scored trades (fewer than
    30 = gate `INCONCLUSIVE`).
  - PASS = all gates PASS. FAIL = G6 FAIL, or G1 point estimate <= 0, or two
    or more gates FAIL. Otherwise INCONCLUSIVE. No parameter is changed after
    seeing results.

## CLI and artifacts

```bash
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B \
  scripts/research/swing_robustness_study.py \
  --data-dir D:/RTB-Flow/data \
  --extra-klines-dir D:/RTB-Flow/results/research_data/btcusdt/klines_1m \
  --funding-file D:/RTB-Flow/results/research_data/btcusdt/funding_rates_2020_2026.json \
  --spot-klines-dir D:/RTB-Flow/results/research_data/btcusdt/spot_klines_1m_grid \
  --output D:/RTB-Flow/results/swing_robustness/btc_donchian_robustness_v1 \
  --reconcile-dir D:/RTB-Flow/results/swing_horizon/btc_swing_plateau_by_year_v2/report \
  --low-priority
```

`--reconcile-dir` is optional; when supplied it reads `pooled.csv` and/or
`results.csv` (at least one required) and requires our seen primary no-stop
pooled and yearly scored counts (exact) and gross means (within `1e-6`
absolute/relative for CSV rounding) to match the plateau report, else exits 2.

Flags: required `--data-dir`, `--extra-klines-dir`, `--funding-file`,
`--spot-klines-dir`, `--output`; optional `--reconcile-dir`, `--low-priority`,
`--min-free-ram-gb` (default 0.5), `--max-rss-gb` (default 2.5),
`--bootstrap-draws` (10000), `--timing-null-draws` (10000), `--seed` (12345).
Exit codes: `0` artifacts written, `2` invalid input/IO/reconciliation error
with empty stdout and no output directory, `3` memory abort. Reports are
deterministic (no timestamps/paths inside) and staged then atomically renamed.

Artifacts:

- `SUMMARY.md`: gates table FIRST (plain wording), verdict, seen not
  out-of-sample note, spot proxy note, primary 800/last-slot rule and strict
  secondary note, headline numbers, cost sensitivity, concentration, stops,
  timing null, per-year table, grid, reconciliation/determinism.
- `gates.json`: gates G1..G6 with status/requirement/observed, verdict, seen
  and spot summary stats, timing null details, reconciliation status, config.
- `trades.csv`: primary-cell `seen` and `spot` trades for `stop_k=0` (no stop)
  and the four stop k values, with entry/exit times and prices, stop info,
  ATR14, MAE, gross, funding, net, net before funding, net@11/13/20.
- `per_year.csv`: seen yearly `y2020..y2026` + pooled `seen`; spot primary
  yearly `y2017..y2019` + pooled `spot_2017_2019`; secondary strict rows;
  scored/funding counts, gross/net means, median, win rate, monthly-block CI,
  net@11/20.
- `grid.csv`: all 25 `(N,H)` cells for seen, spot primary and spot secondary
  strict; trades, gross mean, net before funding, funding counts/mean, net
  means at 11/13/20 bps.
- `stops.csv`: no-stop + four k variants per dataset with S6 headline
  statistics, stop-hit rate, worst, drawdown, trimmed means, CI, MAE
  p50/p90/p95/max.
- `null.csv`: statistics `a_primary` and `b_max_25` with observed, null mean,
  p95/max, exceedances, draws, seed, one-sided p-value.

## Development and safety

- Implementation lives in `backend_nautilus/analysis/swing_robustness/`
  (`engine.py`, `report.py`, `cli.py`) and
  `scripts/research/swing_robustness_study.py`; docs here; task log at
  `odd/tasks/donchian-robustness.md`. Reuses `swing_horizon`,
  `compression_study`, `setup_lab` and `edge_scan` read-only; no edits to
  reused packages or Cribado hashed/cache surfaces.
- Bounded streaming: one UTC 1m day buffer at a time; compact per-cell trade
  records (1m paths for primary sold into stop/MAE stats immediately, never
  retained across days); null outcomes precomputed per day/hold; target
  process memory < 2 GB.
- Tests are synthetic-only in
  `backend_nautilus/tests/analysis/test_swing_robustness.py` (no real
  historical outcome was computed or inspected during implementation), with
  preserved suites `test_swing_horizon_study.py` and
  `test_swing_horizon_plateau.py` unchanged and green.
