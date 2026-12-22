# BTC Swing Horizon Study — 4h / 1D decisions, 4h–24h holds

Standalone, read-only research diagnostic evaluating frozen momentum,
Donchian and large-move families on BTCUSDT 4h and 1D decision bars with
nested decision-bar flow, a drift baseline and fixed next-open holds across
preregistered UTC windows. It is additive and isolated: it never feeds the
Signal Engine or bots, does not access the Cribado cache or its hashed
surface, and is not strategy approval, certification, or promotion evidence.
Historical windows below were used with other rules and are not untouched
future evidence.

## Frozen rules (no tuning, no fitting)

- **Decision timeframes and bars.** Decision TFs are 4h (240 minutes) and 1D
  (1440 minutes), built as UTC-aligned completed bars aggregated from exact
  1m klines through the read-only `CompressionMarketSource` adapter and the
  shared exact 1m→TF aggregation. A TF bar requires every contained 1m slot
  present and valid; an incomplete bar resets that TF's full history.
  Contiguous bars across UTC midnight are not a gap; missing bars are never
  fabricated.
- **Warmup per window.** Each window starts with fresh state and reads at most
  the preceding `31` UTC days needed for the longest lookback (30 prior 4h
  bars for 4h Donchian, 20 prior 1D bars for 1D Donchian), capped at data
  start `2020-01-01` (design-window data begins `2020-01-01`). If preceding
  data does not exist (for example at the start of the historical dataset),
  signals begin only once each TF's history is complete inside the window.
  The first eligible decision timestamp (longest-lookback history ready) is
  reported per window/TF; warmup bars are never scored and read no outcomes.
  **Warmup eligibility gate (S2):** no rule of a TF emits raw events or is
  admitted/scored before that TF's first eligible decision timestamp
  (longest-lookback history complete), and the drift baseline also starts at
  that same gate. After an incomplete/missing bar or any gap resets a TF's
  state, rule and baseline emissions are suppressed again until eligibility
  is re-established over contiguous completed bars. `first_eligible` remains
  the first eligible decision timestamp in the window.
- **F1 `tsmom`.** Mirrored LONG/SHORT by the sign of the close return; zero
  return produces no trade. At 4h the return is `close_t / close_{t-6} - 1`
  over the last 6 completed 4h bars. At 1D there are two separate rules:
  lookback 1 bar and lookback 7 bars (`close_t / close_{t-k} - 1`).
- **F2 `donchian`.** At 1D, LONG when the completed close is strictly above
  the max high of the previous `20` completed 1D bars and SHORT when strictly
  below their min low; equality does not trigger. At 4h the same rule uses
  the previous `30` completed 4h bars, mirrored.
- **F3 `large_move_cont` and `large_move_rev`.** On both 4h and 1D, a
  completed decision bar with `|close - open| >= 2.0 * ATR14` (inclusive).
  ATR14 is the simple mean of the true ranges of the `14` prior completed
  bars of that TF (first true range after a reset/gap is `high - low`, later
  ones use the prior close; must be finite and `> 0`). The decision bar's own
  true range is excluded from its ATR. `cont` takes the bar direction
  (`close > open` LONG, `close < open` SHORT); `rev` takes the opposite
  direction; both are mirrored and each is its own rule.
- **Fixed holds and outcome timing.** Fixed `H = 4h, 12h, 24h`
  (`240/720/1440` minutes). Entry is the exact **open of the next 1m bar
  after the decision close** (the decision bar's end boundary); exit is the
  exact open at entry + H. Every 1m bar from entry through exit inclusive
  must be present and valid; missing next open is `entry_unavailable`, any
  path gap is `path_unavailable`, and crossing the window end/split fails
  closed as `split_censored`. No forward search and no exit optimization.
  Gross return is `side * (exit_open / entry_open - 1) * 10000` bps.
- **Common admission and nested flow.** One greedy chronological admission
  per `(rule, TF, side, H)`: the next admitted entry must be at or after the
  previous admitted entry + H; other candidates are counted in
  `common_overlap_rejected`. The admitted cohort is `base`. On the **same**
  admitted cohort the flow layer classifies the decision bar with
  `side * (2*taker_buy - volume)/volume > 0` (strictly positive; exact zero
  is reject; invalid/missing aggressor data is unknown). Near zero a fast
  float path falls back to an exact Decimal comparison of market decimal
  values (shared boundary pattern). Report `base`, `flow_aligned`,
  `flow_reject`, `flow_unknown`; subsets never re-admit.
- **Drift baseline.** Per TF/side/H/window, every eligible completed decision
  bar of that TF (at or after the TF warmup gate) is taken in that side with
  the same greedy non-overlap admission and same outcome function. Report
  baseline admitted/scored counts, baseline
  gross mean and `timing_value_bps = rule gross - baseline gross`
  (observational, never a certification).
- **Diagnostic cost.** `13` bps round trip is reported separately as
  `diagnostic_cost_bps`; `margin_after_cost_bps = gross_mean_bps - 13` is a
  continuous diagnostic margin, not executed PnL or fills.
- **Funding diagnostic (optional).** Read-only `--funding-file` accepts a
  validated 8h-grid table with rows `[timestamp_ms, rate]` (real path
  `D:/RTB-Flow/data/btcusdt/funding_rate/funding_rates.json`, covering
  `2025-11-01`..`2026-12-14` only). For each scored trade,
  `funding_bps = -side * sum(rate * 10000)` over settlements with
  `entry < ts <= exit` (long pays a positive rate). If any settlement in the
  hold window is absent from the table, funding is unknown for that trade.
  Report mean `funding_bps`, known/unknown counts, known-subset gross mean
  and `margin_after_cost_and_funding_bps = gross_known_funding_mean - cost +
  funding_mean` only over trades with known funding. Funding is never mixed
  into `gross_mean_bps`. Without `--funding-file`, funding columns are blank.
  The swing-horizon package validates the funding file strictly and locally
  (no permissive shared parser): invalid JSON/top-level, missing/extra row
  fields, non-finite or non-numeric rates, booleans, non-integer/off-grid or
  duplicate/non-increasing timestamps, and rates beyond the sanity cap fail
  closed with exit 2, empty stdout, no output directory, and unchanged input
  bytes. Real-schema files with `schema_version`/`symbol`/`source_url`/
  `retrieved_at_utc` metadata and valid `[timestamp_ms, rate]` rows remain
  accepted.

## Windows, floors and multiplicity

Preregistered in one run (labelled, ordered, non-overlapping inclusive UTC):

- `design`: `2020-01-02`..`2022-12-31`
- `eval`: `2023-01-01`..`2025-10-31`
- `later`: `2026-01-01`..`2026-12-12`

The CLI accepts N labelled windows (`--window LABEL:FROM:TO`) in ordered
non-overlapping order with unique labels. Each window is evaluated
independently with fresh TF state, its own warmup, admission and coverage;
later-window data cannot change design/eval rows.

Floors are label-based reporting diagnostics, not gates: `design` requires
scored trades `>= 60`, `eval` `>= 30`, and `later`/every other label `>= 15`.
Active UTC days are reported with **no day floor**. Descriptive confidence
intervals reuse the shared active-UTC-day block bootstrap
`backend_nautilus.analysis.edge_scan.stats.block_bootstrap_mean_ci`
(`bootstrap_resamples` default 1000, `seed` default 12345); no p-value or
certification is claimed.

Rule/TF variants are 9 (`tsmom_4h_lb6`, `tsmom_1d_lb1`, `tsmom_1d_lb7`,
`donchian_1d_lb20`, `donchian_4h_lb30`, `large_move_cont_4h`,
`large_move_cont_1d`, `large_move_rev_4h`, `large_move_rev_1d`). Rule rows
(rule × side × horizon) are `9 × 2 × 3 = 54` per window (`162` across three
windows); result rows including the 4 nested groups are `216` per window
(`648` total). `SUMMARY.md` reports this multiplicity explicitly.

## Data and safety

- Read-only `CompressionMarketSource` from
  `backend_nautilus/analysis/compression_study/source.py` (no edits to that
  prior package): `--data-dir` points to a root containing
  `btcusdt/klines_1m/`; optional `--extra-klines-dir` points directly to
  older daily 1m Parquet files and only fills missing primary slots (real
  path `D:/RTB-Flow/results/research_data/btcusdt/klines_1m`). Both
  directory options must be existing directories; an existing file or a
  nonexistent path fails closed with exit 2, empty stdout and no output
  directory. `--funding-file` must be an existing strictly valid file when
  supplied (see the funding diagnostic rule above); all input bytes are left
  unchanged.
- Coverage per window reports total/with-data/missing/complete/partial UTC
  days, expected/observed/missing minutes, extra-directory filled minutes,
  known/unknown `taker_buy_volume` minute counts and missing dates. Gaps are
  reported, never fabricated. Required schema/funding violations fail with
  exit 2.
- Bounded streaming: one 1m day buffer at a time (with a short pending window
  for holds crossing days), compact per-TF state (at most 30/20 bars + 14
  TRs) and compact per-group aggregates/day vectors; max pending hold is 24h.
  No worktree scratch files are written.
- Memory safety reuses edge-scan `MemoryGuard` (`--min-free-ram-gb` default
  15, `--max-rss-gb` default 5) and `--low-priority` lowers CPU priority
  where supported. Exit codes: `0` reports written, `2` invalid inputs/IO
  error, `3` memory abort. Failures write only stderr with empty stdout and
  publish no output directory; reports are staged in a system temp directory
  and atomically renamed after a final memory check.

## T2 command (frozen three-window run)

Executable parent-owned T2 command (explicit read-only data roots, optional
funding table, new output directory; results are gitignored):

```bash
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B scripts/research/swing_horizon_study.py \
  --data-dir D:/RTB-Flow/data \
  --extra-klines-dir D:/RTB-Flow/results/research_data/btcusdt/klines_1m \
  --funding-file D:/RTB-Flow/data/btcusdt/funding_rate/funding_rates.json \
  --window design:2020-01-02:2022-12-31 \
  --window eval:2023-01-01:2025-10-31 \
  --window later:2026-01-01:2026-12-12 \
  --out D:/RTB-Flow/results/swing_horizon/btc_swing_horizon_2020_2026 \
  --low-priority
```

## CLI and artifacts

`--help` lists all switches. `--out` must be a new directory (default
`results/swing_horizon/<UTC timestamp>/`) and cannot be inside a data input
or the Cribado cache. Optional `--bootstrap-resamples` (2–4000, default
1000), `--seed` (default 12345), `--low-priority`, `--min-free-ram-gb`
(default 15), `--max-rss-gb` (default 5). Reports are deterministic (no
timestamp inside file content; stable row ordering window → rule → side →
horizon → group), staged and published atomically:

- `results.csv`: one row per `window × rule × TF × side × horizon × group`
  (4 groups: `base`, `flow_aligned`, `flow_reject`, `flow_unknown`).
  Columns: `raw_events`, `common_overlap_rejected`, `admitted`, `scored`,
  `entry_unavailable`, `path_unavailable`, `split_censored`, `active_days`,
  `flow_aligned`/`flow_reject`/`flow_unknown`, `gross_mean_bps`,
  `gross_day_ci_low_bps`/`gross_day_ci_high_bps`, `baseline_admitted`,
  `baseline_scored`, `baseline_gross_mean_bps`, `timing_value_bps`,
  `diagnostic_cost_bps`, `margin_after_cost_bps`, `funding_known`,
  `funding_unknown`, `funding_mean_bps`, `gross_known_funding_mean_bps`,
  `margin_after_cost_and_funding_bps`, `count_floor`, `count_floor_met`,
  `floors_met`.
- `SUMMARY.md`: frozen rules, multiplicity, preregistered protocol windows,
  configured run windows, per-window coverage/first-eligible-decision/resource
  sections, funding status and full rule table.

Focused tests: `backend_nautilus/tests/analysis/test_swing_horizon_study.py`
(synthetic 1m fixtures; no historical outcomes).
