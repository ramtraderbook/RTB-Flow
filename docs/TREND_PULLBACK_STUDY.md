# BTC Trend Pullback Study — 1h trend / 15m pullback / 5m trigger

Standalone, read-only research diagnostic evaluating nested trend-pullback
layers on BTCUSDT with fixed next-open forward holds across preregistered
UTC windows. It is additive and isolated: it never feeds the Signal Engine or
bots, does not access the Cribado cache or its hashed surface, and is not
strategy approval, certification, or promotion evidence. Historical windows
below were used with other rules and are not untouched future evidence.

## Frozen rules (no tuning, no fitting)

- **Bars and aggregation.** UTC-aligned 5m, 15m and 1h bars are aggregated
  from exact 1m klines through the read-only `CompressionMarketSource`
  adapter. A TF bar requires every contained 1m slot present and valid; any
  missing/incomplete minute makes that TF bar incomplete and resets that TF's
  history (EMA/ATR/box/trigger history as applicable). Contiguous bars across
  UTC midnight are not a gap; missing bars are never fabricated.
- **1h trend at the 5m trigger close T.** Uses only 1h bars completed at or
  before T (a 1h bar closing exactly at T is usable; one closing after T is
  not). EMA20 is seeded with the simple mean (SMA) of the first **20**
  contiguous completed 1h closes after a reset; subsequent EMA20 values use
  `ema = (2/21) * close + (19/21) * ema`, alpha `2/(20+1)`. The current EMA20
  and its value **4 completed 1h bars earlier** both require history: 24
  contiguous completed 1h bars after reset are needed. Trend is `UP` if
  `last_close > EMA20` AND `EMA20 > EMA20_4_bars_earlier`; `DOWN` is the exact
  mirror (`last_close < EMA20` AND `EMA20 < EMA20_4_bars_earlier`); otherwise
  none. Each window reads one immediately preceding UTC day as warmup only
  (not reported, no outcomes); a missing/incomplete warmup bar resets history
  and the window starts cold. No later bar ever affects an earlier T.
- **15m pullback at T.** Uses only 15m bars completed at or before T (a 15m
  bar closing exactly at T is usable). ATR14(15m) is the simple trailing mean
  of the true ranges of the 14 completed 15m bars available at T (latest
  completed included): the first true range after a reset/gap is `high - low`;
  later true ranges are `max(high-low, |high-prev_close|, |low-prev_close|)`.
  ATR14 must be finite and `> 0`. Let bars be the last 8 contiguous completed
  15m bars in chronological order. For `UP`: peak = latest bar attaining the
  max high of those 8 bars; range = `max_high - min(low from the peak bar
  through the latest bar inclusive)`; pullback is active if
  `range >= 1.0 * ATR14` AND the last completed 15m close `> last 1h EMA20`.
  For `DOWN`: trough = latest bar attaining the min low of those 8 bars;
  range = `max(high from the trough bar through the latest bar inclusive) -
  min_low`; pullback is active if `range >= 1.0 * ATR14` AND the last
  completed 15m close `< last 1h EMA20`. Ties use the latest occurrence;
  the peak/trough bar's own low/high is included. Both the 8-bar history and
  ATR14 must be available.
- **5m trigger.** A completed 5m bar whose close is **strictly above** the max
  high of the previous 3 contiguous completed 5m bars is `LONG`; whose close
  is **strictly below** their min low is `SHORT`. Equality does not trigger.
  Incomplete 5m bars reset the trigger history. A LONG trigger is an A
  candidate only with trend `UP`; SHORT only with trend `DOWN`. At each 5m
  boundary T the engine first feeds any 15m and 1h bars closing exactly at T,
  then evaluates the 5m bar closing at T, so completing bars are usable and
  future bars are never visible.
- **Common cohort and layers.** One greedy admission per `(side, fixed
  horizon)` runs over A candidates (trend + 5m trigger) in chronological
  order: the next admitted entry must be at or after the previous admitted
  entry plus H; otherwise it is counted in `common_overlap_rejected`. `A` is
  that common admitted cohort. `B` = admitted A events with pullback active.
  `C` = admitted B events with aligned signed taker imbalance
  `side * (2*taker_buy_volume - volume)/volume >= 0.20` on the trigger's 5m
  bar. Subsets are strict subsets of the same admitted A events and never
  re-admit. Observational contrasts on the same cohort: `A_not_B` (A without
  pullback active), `B_flow_reject` (B with known rejected flow) and
  `B_flow_unknown` (B with unknown flow). Flow boundary logic reuses the
  compression study's exact boundary: a fast float path decides away from the
  inclusive boundary; near it an exact `Decimal` comparison of market decimal
  values decides `>= Decimal('0.20')`. Just-outside values reject; missing,
  invalid, partial or zero-volume aggressor data is `unknown`, tracked
  separately and never treated as pass, reject or zero.
- **Outcome timing.** Entry is the exact **open of the next 1m bar after the
  trigger close** (T); never the trigger close. Exit is the exact **open of
  the 1m bar at entry + H** for fixed `H = 15, 30, 60, 120` minutes. Every 1m
  bar from entry through exit inclusive must be present and valid (contiguous
  eligible path); missing next open is `entry_unavailable`, any gap in the
  exact path is `path_unavailable`, and crossing the window end fails closed
  as `split_censored`. There is no forward search and no exit optimization.
  Gross return is `side * (exit_open / entry_open - 1) * 10000` bps. Entry
  and exit may cross UTC midnight when the path is contiguous and inside the
  same window. All compared groups share the same admitted events/outcomes.
- **Diagnostic cost.** `13` bps round trip is reported separately as
  `diagnostic_cost_bps`; `margin_after_cost_bps = gross_mean_bps - 13` is a
  continuous diagnostic margin, not executed PnL or fills.

## Windows, floors and statistics

Preregistered in one run (labelled, ordered, non-overlapping inclusive UTC):

- `design`: `2020-01-02`..`2022-12-31`
- `eval`: `2023-01-01`..`2025-10-31`
- `later`: `2026-01-01`..`2026-12-12`

The CLI accepts N labelled windows (`--window LABEL:FROM:TO`) in ordered
non-overlapping order with unique labels. Each window is evaluated
independently with fresh trend/pullback/trigger state, its own common
admission and its own coverage; later-window data cannot change design/eval
rows. Floors are label-based reporting diagnostics, not gates: `design`
requires scored trades `>= 60` and active UTC days `>= 120`; `eval` and every
other label require `>= 30` trades and `>= 90` active UTC days. Active UTC
days count distinct UTC days of the exact 1m entry. Descriptive confidence
intervals reuse the shared active-UTC-day block bootstrap
`backend_nautilus.analysis.edge_scan.stats.block_bootstrap_mean_ci`
(`bootstrap_resamples` default 1000, `seed` default 12345); no p-value or
certification is claimed.

## Data and safety

- Uses read-only `CompressionMarketSource` from
  `backend_nautilus/analysis/compression_study/source.py` (no edits to that
  prior package): `--data-dir` points to a root containing
  `btcusdt/klines_1m/`; optional `--extra-klines-dir` points directly to older
  daily 1m Parquet files and only fills missing primary slots. Both input
  paths must be existing directories; an existing file or a nonexistent path
  fails closed with exit 2, empty stdout and no output directory (messages:
  `trend_pullback_study: error: --data-dir must be an existing directory: <path>`
  and the analogous `--extra-klines-dir` message). Inputs are never modified.
- Coverage per window reports total/with-data/missing/complete/partial UTC
  days, expected/observed/missing minutes, extra-directory filled minutes,
  known/unknown `taker_buy_volume` minute counts and missing dates. Gaps are
  reported, never fabricated. Required schema violations fail with CLI exit 2.
- Bounded streaming: one preceding UTC warmup day plus one 1m day buffer,
  one-day pending events (max hold 120 minutes) and compact per-group
  aggregates/day vectors; design windows need no threshold fit. No worktree
  scratch files are written.
- Memory safety reuses edge-scan `MemoryGuard` (`--min-free-ram-gb` default
  15, `--max-rss-gb` default 5) and `--low-priority` lowers CPU priority where
  supported. Exit codes: `0` reports written, `2` invalid inputs/IO error, `3`
  memory abort. Failures write only stderr with empty stdout and publish no
  output directory; reports are staged in a system temp directory and
  atomically renamed after a final memory check.

## T2 command (frozen three-window run)

Executable parent-owned T2 command (explicit read-only data roots, new output
directory; results are gitignored):

```bash
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B scripts/research/trend_pullback_study.py \
  --data-dir D:/RTB-Flow/data \
  --extra-klines-dir D:/RTB-Flow/results/research_data/btcusdt/klines_1m \
  --window design:2020-01-02:2022-12-31 \
  --window eval:2023-01-01:2025-10-31 \
  --window later:2026-01-01:2026-12-12 \
  --out D:/RTB-Flow/results/trend_pullback/btc_trend_pullback_2020_2026 \
  --low-priority
```

## CLI and artifacts

`--help` lists all switches. `--out` must be a new directory (default
`results/trend_pullback/<UTC timestamp>/`) and cannot be inside a data input
or the Cribado cache. Optional `--bootstrap-resamples` (2–4000, default 1000),
`--seed` (default 12345), `--low-priority`, `--min-free-ram-gb` (default 15),
`--max-rss-gb` (default 5). Reports are deterministic (no timestamp inside
file content; stable row ordering window -> side -> horizon -> group), staged
and published atomically:

- `results.csv`: one row per `window × side × horizon × group`
  (6 groups: `A`, `B`, `C`, `A_not_B`, `B_flow_reject`, `B_flow_unknown`).
  Columns: `raw_a_events` and `common_overlap_rejected` (inclusive common
  totals copied to every row of that window/side/horizon), `admitted`,
  `scored`, `entry_unavailable`, `path_unavailable`, `split_censored`,
  `active_days`, `flow_pass`/`flow_reject`/`flow_unknown`,
  `gross_mean_bps`, `gross_day_ci_low_bps`/`gross_day_ci_high_bps`,
  `a_gross_mean_bps`, `delta_vs_a_bps`, `a_admitted`/`b_admitted`/`c_admitted`,
  `b_retention_of_a`/`c_retention_of_b`, `diagnostic_cost_bps`,
  `margin_after_cost_bps`, floors (`count_floor`, `days_floor`,
  `count_floor_met`, `days_floor_met`, `floors_met`).
- `SUMMARY.md`: frozen rules, preregistered protocol windows, configured run
  windows, coverage/split/resource section and full group table.

Focused tests:
`backend_nautilus/tests/analysis/test_trend_pullback_study.py` (synthetic 1m
fixtures; no historical outcomes).
