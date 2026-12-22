# BTC Compression Study — rolling-box breakouts (5m/15m/1h)

Standalone, read-only research diagnostic comparing compressed rolling-box
breakouts with the common de-overlapped base first-box breaks on BTCUSDT
5m/15m/1h klines. It is additive and isolated: it never feeds the Signal
Engine or bots, does not access the Cribado cache or its hashed surface, and
is not strategy approval, certification, or promotion evidence. Historical
windows below were used with other rules and are not untouched future
evidence.

## Rules (frozen; no tuning)

- **Timeframes.** UTC-aligned completed 5m, 15m and 1h bars are aggregated
  from the read-only 1m klines. The 1m slots of a TF bar must all be present
  and valid; otherwise the TF bar is incomplete and is never fabricated.
- **Box.** The previous **exactly 4 completed TF bars excluding the trigger
  bar**. Box high = maximum high, box low = minimum low, width = high - low.
- **ATR14 (deterministic trailing simple ATR).** At trigger bar `t`, ATR14 is
  the simple mean of the true ranges of the 14 completed TF bars strictly
  before the trigger (`t-14 .. t-1`). Each true range uses only closed bars:
  `max(high - low, |high - prev_close|, |low - prev_close|)`. After a fresh
  start or gap reset, the first completed bar contributes `high - low` as its
  true range, the next bar can use that bar's close, and ATR14 becomes
  available after 14 contiguous completed bars. A missing/incomplete TF bar
  resets both ATR and box history; a gap is never bridged. UTC midnight is
  **not** a gap when bars are continuous across it (`last_start + tf ==
  next_start`); only missing/incomplete bars reset.
- **Compression ratio.** `box_width / ATR14`, evaluated only when the
  trigger bar is complete and the previous 4 bars plus ATR14 are eligible.
- **q20 threshold.** Fitted independently per TF as the 20th percentile
  (linear quantile, `numpy.quantile(..., 0.20)`) of the compression ratios of
  all complete eligible **design-window boxes**. The fit pass reads no
  outcomes and never reads the evaluation window. The thresholds are frozen
  before any outcome scoring and are not refit or tuned.
- **Trigger.** Strict close break beyond the box opposite edge, mirrored per
  side: LONG if `close > box_high`, SHORT if `close < box_low` (equality does
  not trigger). Because the box includes the preceding bar, the previous
  close is inside the box and the first bar closing outside is a fresh break
  relative to that box. As the box rolls forward, later bars in an extended
  move can again close outside their own refreshed boxes; those repeated
  rolling breaks are handled by the common non-overlap admission below, not
  by a separate rule or admission fork.
- **Common admission / de-overlapping.** One greedy admission per
  `(TF, side, fixed horizon)` runs over all base first-box breaks in
  chronological order. A break is admitted only when its next-1m-open entry
  timestamp is at or after the previous admitted entry timestamp plus that
  horizon; otherwise it is counted in `common_overlap_rejected`. The base cohort is
  the common admitted cohort; the compressed group and both aggressor-filter
  groups are strict subsets of those same admitted events. There is no
  separate rolling admission pass for compressed or optional filtered
  groups, so an overlapping later break cannot sneak in through a subset
  layer.
- **Aggressor-imbalance filter.** On the accepted trigger/breakout TF bar,
  aggregate the bar's 1m volumes and `taker_buy_volume` values and compute
  `signed_imbalance = (2*taker_buy_volume - volume) / volume`. The filter
  retains same-direction events with `side * signed_imbalance >= 0.20`
  (LONG positive imbalance, SHORT negative imbalance mirrored; inclusive
  boundary) as `pass`/retained; known events below that threshold are
  `reject`/rejected. A fast float path decides values clearly away from the
  inclusive boundary; values near the boundary use an exact `Decimal` fallback
  built from each market float's shortest decimal string (`Decimal(str(value))`)
  and compared as `Decimal(side) * exact_imbalance >= Decimal('0.20')`. There is
  no blanket tolerance: exact `±0.20` passes both sides while just-outside
  values reject. Any missing, invalid, partially unknown or zero-volume
  aggressor data is `unknown`, tracked separately and never treated as zero,
  pass or reject. `taker_buy_volume` is optional in the source schema;
  missing/invalid values remain unknown.
- **Outcome timing.** Entry is the exact **open of the next 1m bar** after the
  trigger bar close (one minute boundary after the trigger bar ends), never
  the trigger close. Exit is the exact **open of the 1m bar at
  `entry_timestamp + H`** for fixed horizons `H = 15, 30, 60` minutes. All 1m
  bar slots from entry through the exit-open slot inclusive must be present
  and valid (contiguous eligible path); a missing next open is
  `entry_unavailable`, a gap anywhere in the exact path is
  `path_unavailable`. There is no forward search to a later open, no fill at
  trigger close, and no exit optimization. Entry/exit are allowed to cross
  UTC midnight when the next UTC day is contiguous and inside the same
  window; crossing the evaluation/design split or window end fails closed as
  `split_censored`. Gross forward return is
  `side * (exit_open / entry_open - 1) * 10000` bps. The same admitted events
  and outcomes are shared by every compared group.
- **Diagnostic cost.** `13` bps round trip is reported separately as
  `diagnostic_cost_bps`; `margin_after_cost_bps = gross_mean_bps - 13` is a
  continuous diagnostic margin, not executed fills or PnL. Actual maker/taker
  fills would require a future fresh Replay Nautilus if a candidate emerges.

## Data and coverage

The study uses the local read-only `CompressionMarketSource` adapter in
`backend_nautilus/analysis/compression_study/source.py` (bounded `lru_cache`
of 4 days). Normal valid-schema files reuse Setup Lab's existing
`backend_nautilus/analysis/setup_lab/source.py::_price_rows` read path; no
shared Setup Lab file is modified or monkeypatched.

- `--data-dir` points to a root containing `btcusdt/klines_1m/` (explicit
  `D:/RTB-Flow/data` for the fixed study). Any other ticker directory is not
  read.
- `--extra-klines-dir` points **directly** to optional older daily 1m
  Parquet files (for example
  `D:/RTB-Flow/results/research_data/btcusdt/klines_1m`). Primary valid slots
  always win (price and any known flow); extra files only fill missing primary
  slots, including extra price and any valid extra `taker_buy_volume` for that
  filled slot. Primary missing slots caused by invalid rows or duplicates are
  eligible for extra fill, while duplicate slots in either file stay missing
  and later slots never forward-fill an earlier gap.
- Required schema is strictly validated: missing required klines columns or
  non-integer timestamps / non-numeric OHLCV or quote-volume types raise a true
  error (CLI exit 2), not a silent unknown. The source validates
  `open_time`/`close_time`, positive/coherent OHLC, volume and quote volume.
  Missing files, invalid rows and duplicate minute slots are unavailable
  (never filled forward or duplicated).
- `taker_buy_volume` is optional. Numeric or absent columns follow the normal
  Setup Lab path. An unsupported optional Arrow type (for example string
  values such as `'unavailable'`) keeps the observed price bars valid and
  marks all flow for that file/slot unknown; it never substitutes alternate
  flow for a valid primary price bar. If the secondary alone supplies a price
  slot with an unsupported optional column, that price is kept and its flow
  stays unknown. Missing/invalid numeric values also remain unknown.
- Coverage reports per window: total/with-data/missing/complete/partial UTC
  days, expected/observed/missing minutes, extra-directory filled minutes,
  known/unknown observed `taker_buy_volume` minutes, and missing UTC dates.
  Gaps are reported, never fabricated.
- Memory is bounded by streaming: the immediately preceding UTC day is read
  for warmup, then one 1m day plus at most one pending event day are held;
  only compact per-group counts/day-value vectors are retained. The design fit
  holds the per-TF compression values in compact numeric arrays. No worktree
  scratch files are written and input data is never modified.

## Windows and T2 command

Frozen historical comparison windows (previously used with other rules, not
untouched future evidence):

- Design: `2020-01-02`..`2022-12-31` inclusive UTC (q20 fit + reported).
- Evaluation: `2023-01-01`..`2025-10-31` inclusive UTC (reported only; never
  enters fit).

Executable T2 command (explicit primary data root and older kline directory as
secondary; new output directory, results are gitignored):

```bash
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B scripts/research/compression_study.py \
  --data-dir D:/RTB-Flow/data \
  --extra-klines-dir D:/RTB-Flow/results/research_data/btcusdt/klines_1m \
  --design-from 2020-01-02 --design-to 2022-12-31 \
  --eval-from 2023-01-01 --eval-to 2025-10-31 \
  --out D:/RTB-Flow/results/compression_study/btc_compression_2020_2025 \
  --low-priority
```

## CLI and outputs

`--help` lists all switches. Dates are inclusive UTC `YYYY-MM-DD`; design
must end before evaluation starts. `--out` must be a new directory (default
`results/compression_study/<UTC timestamp>/`) and cannot be inside a data
input or the Cribado cache. Optional `--bootstrap-resamples` (2–4000, default
1000), `--seed` (default 12345), `--low-priority`, `--min-free-ram-gb`
(default 15), `--max-rss-gb` (default 5). The shared edge-scan `MemoryGuard`
checks RAM/RSS; `--low-priority` lowers CPU priority where supported.
Exit codes: `0` reports written, `2` invalid inputs/IO error, `3` memory
abort. Failures write the error to stderr with empty stdout and publish no
output directory; reports are staged in a system temp directory and renamed
only after a final memory check.

Artifacts are deterministic (no timestamps in file content; input-driven
ordering; deterministic bootstrap seed):

- `thresholds.csv`: `tf_minutes,fit_n,q20_ratio` (design-only fit counts and
  frozen thresholds).
- `results.csv`: one row per
  `window × TF × side × horizon × group` (`8` groups: `base`, `compressed`,
  `base_flow_pass`, `base_flow_reject`, `base_flow_unknown`,
  `compressed_flow_pass`, `compressed_flow_reject`,
  `compressed_flow_unknown`). Columns: `common_raw_breaks`,
  `common_overlap_rejected` (explicitly labeled inclusive base/common totals
  for that window/TF/side/horizon, copied to every group row so smaller subset
  rows are unambiguous—not group-specific raw/overlap counts), `admitted`,
  `scored`, `entry_unavailable`, `path_unavailable`,
  `split_censored`, `active_days`, `flow_pass`/`flow_reject`/`flow_unknown`
  (retained/rejected/unknown), `gross_mean_bps`,
  `gross_day_ci_low_bps`/`gross_day_ci_high_bps` (active-UTC-day bootstrap via
  the shared `block_bootstrap_mean_ci` helper; descriptive only, no p-value
  or certification), `base_gross_mean_bps`, `delta_vs_base_bps` (versus the
  common base cohort), `common_base_admitted`, `compressed_retention`,
  `diagnostic_cost_bps`, `margin_after_cost_bps`, floor fields
  (`count_floor` 60 design/30 eval, `days_floor` 120 design/90 eval) and
  booleans. Active UTC days are the distinct UTC days of exact 1m entry.
- `SUMMARY.md`: rules, thresholds, coverage/split/resource summary, and the
  full group table.

Floors (`60/30` scored subset floor and `120/90` active UTC day floor) and the
13 bps continuous margin are reporting diagnostics, not approval gates. This
is not a full catalogue study and grants no promotion.
