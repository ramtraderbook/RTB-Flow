# Setup Lab — intraday event research

Setup Lab tests predeclared BTCUSDT setups on completed 5m, 15m and 1h bars.
It simulates 1m OHLC fills, not tick or order-book execution. It does not
feed the Signal Engine or bots, use Cribado, or approve strategies for any
operating lane. Use fresh Replay Nautilus for execution validation.

## Run

```bash
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe scripts/research/setup_lab.py \
  --data-dir D:/RTB-Flow/data \
  --design-from 2026-01-01 --design-to 2026-01-31 \
  --holdout-from 2026-02-01 --holdout-to 2026-02-14 \
  --low-priority --min-free-ram-gb 15 --max-rss-gb 4
```

To run only the liquidation family on the full research split (use a new
output directory each time):

```bash
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B scripts/research/setup_lab.py \
  --setups liquidation_cascade --data-dir D:/RTB-Flow/data \
  --extra-klines-dir D:/RTB-Flow/results/research_data/btcusdt/klines_1m \
  --design-from 2025-06-28 --design-to 2026-06-30 \
  --holdout-from 2026-07-01 --holdout-to 2026-12-13 \
  --out D:/RTB-Flow/results/setup_lab/liquidation_cascade_2025_2026 --low-priority
```

`--help` lists the switches. Dates are inclusive UTC calendar dates; design
must end before holdout starts. `--setups` accepts `all` or comma-separated
family names from the table below. `--out` is a **new** directory; default
`results/setup_lab/<UTC timestamp>/`. The two reports are staged together
and published by a directory rename only after a final memory check. Exit 2
means invalid inputs or IO error; exit 3 means resource abort. The shared
edge-scan guard checks available RAM and RSS every 250 ms and at checkpoints
(defaults: 15 GiB available, 5 GiB RSS ceiling); `--low-priority` lowers CPU
priority where supported.

## Inputs and coverage

Under `--data-dir` (default `data`), read only:

| Source under `btcusdt/` | Fields / format |
|---|---|
| `klines_1m/YYYY-MM-DD.parquet` | `open_time`, `close_time` (ms; close is the final ms of the minute), `open`, `high`, `low`, `close`, `volume`, `quote_volume` |
| `oi_history/YYYY-MM-DD.parquet` | 5m `timestamp` (ms), `sum_open_interest`, `sum_open_interest_value` |
| `net_positions/YYYY-MM-DD.parquet` | 5m `timestamp` (ms), `longAccount`, `shortAccount`, `longShortRatio` |
| `funding_rate/funding_rates.json` | Object with `schema_version`, `symbol`, `source_url`, `retrieved_at_utc`, and `rows`: `[timestamp_ms, rate]` pairs. Rates are fractions; the observed schema version is `1.0`. |
| `liquidations/YYYY-MM-DD.parquet` | Read only for `liquidation_cascade`: `timestamp` (ms), `price`, `quantity`, `side` (forceOrder `SELL` = long liquidated; `BUY` = short liquidated). |

`--extra-klines-dir` points directly to optional daily 1m files of the same
schema; valid primary slots always win. Missing, invalid and duplicate
slots are unavailable (never filled forward). Absent complete prior days,
missing signal inputs, missing entries, interrupted trade paths and window
censoring are counted separately from scored trades. Daily coverage lists
observed slots against expected 1,440 / 288 / 288 / 3. Price bars are streamed
in daily slices with up to 12h next-day execution lookahead, and trade history
is reduced to running stats and entry-day sums/counts rather than retained.

Liquidation file coverage for this study: 347/347 days from 2026-01-01
through 2026-12-13, but only 89/187 from 2025-06-28 through 2025-12-31.
`SUMMARY.md` counts present and missing days per window and lists missing
UTC dates. A missing file is **unknown**, never zero: it produces no events
and any rolling window touching it is excluded from fitting and signaling.
An observed minute with no recorded orders contributes zero. File presence
does not certify uninterrupted capture, and Binance forceOrder is a sampled
stream (at most one reported liquidation per symbol per second), not total
market liquidation flow.

## Signal definitions

Bars align to UTC and decisions use only data available by the last
millisecond of the signal bar. OI, ratio and funding never read later slots.
Liquidations evaluate rolling windows at every 1m close, not just aligned
5m/15m/1h closes.
Direction is mirrored unless a specific quadrant fixes the side.

| `--setups` name | Rule |
|---|---|
| `prior_sweep` | Sweep yesterday's high/low and close back inside yesterday's range; direction is back into the range. |
| `prior_breakout` | Fresh close across yesterday's high/low relative to the preceding signal-TF close. |
| `opening_range` | First 30m or 60m from ASIA 00:00, EUROPE 08:00 or US 13:30. Until the next session starts, test a fresh close through the frozen range or a wick through it followed by a close inside. |
| `session_vwap` | Cumulative session VWAP and volume-weighted population sigma from 1m HLC/3. Test ±2σ touches closing inside (reversion), and closes outside (continuation). |
| `value_area` | Open beyond yesterday's VAH/VAL, then first complete close inside. Approximate the 70% volume profile by assigning each minute's volume to its HLC/3 $25 bucket and expanding contiguously from the highest-volume bucket. Target the opposite boundary; the target-R setting is a minimum distance in R for accepting this structural target. |
| `quarter_hour`, `funding_clock` | First 5m or 15m after a quarter hour or 00/08/16 UTC. Compare the direction from post-mark open to close with that of the immediately preceding equal-length bar; test continuation and reversal in the observed post-mark direction. No 1h clock variants. |
| `oi_quadrant` | 1h and 4h price × OI sign quadrants; follow price direction only if signed OI change is in its design-frozen upper/lower quintile for that horizon and TF. |
| `oi_spike` | 1h OI-change z-score > 2 using design mean/population SD by TF; trade the 1h price direction. |
| `funding_extreme` | Within the 1h before/after a settlement, trade against the latest known extreme funding (design top/bottom decile; before settlement, use the previous published rate). Funding is a signal input, not a modeled cash transfer. |
| `ratio_extreme` | Trade against a top design decile of long/short account ratio; trade long on its bottom decile. |
| `liquidation_cascade` | Sum recorded `price × quantity` over the last 5/15/60 complete minutes, separately for `SELL` and `BUY`. A cascade starts strictly above a frozen design p95/p99/p99.5 (CSV suffix `p95`/`p99`/`p99_5`). Fade goes long after `SELL` and short after `BUY`; continuation does the opposite. |

Design thresholds (including spike center/scale) are computed on the whole
design window and frozen before holdout. Design results are in-sample, not a
walk-forward claim. Insufficient or constant calibration data do not create
signals. The day before each window seeds causal Wilder ATR(14) and supplies
prior-day levels when available. A gap resets ATR warm-up.

Cascade percentiles use every known design window for that side and horizon,
including observed zero notionals. Rolling windows can cross UTC midnight
between adjacent observed days, but not a missing day or the start of either
research split. Per side, horizon and percentile, an above-threshold close
can start a new event only if at least one lookback-length has elapsed since
the last above-threshold close. This prevents a sustained burst from emitting
repeated entries. Cascades require a known 1m signal close, use the most recent
completed UTC-aligned ATR bar for their horizon, and enter at the next 1m
open. No price-displacement filter is applied. The two hypotheses at three
percentile levels share the exit simulator and contribute 2,592 rows to the
selected BH grid.

## Execution and reports

- Enter at the next 1m open; don't jump forward over a missing entry. Stop
  distances are 1/1.5/2 ATR; targets are 1/1.5/2/3R, with the structural
  exception above. Timeouts are 1/2/6h for 5m and 2/6/12h for 15m and 1h.
- The 72 exit variants per setup/side/TF include full exits and a 50% TP1 at
  1R with breakeven stop on the rest. If TP1 equals the final target, take
  the full target. A bar touching stop and target exits stop first and is
  marked ambiguous. A newly moved breakeven stop can trigger on the TP1
  bar; the stop takes precedence if TP2 is also touched. Stops gapping
  through their level fill at the worse open, and targets never get price
  improvement. Timeout exits at the last allowed 1m close. No overlap for
  the same setup/side/TF/exit config. Trades without a known exit before a
  missing bar or the end of the window are censored, not force-closed.
- Mean gross/net returns use entry notional; costs fixed at
  `2 × (taker-bps + slippage-bps)`, default 13 bps regardless of exit path.
  MFE/MAE in initial R omit unknowable excursions on the terminal touch
  bar (timeout includes its full bar). Net-R drawdown tracks the running
  peak-to-trough drop. Profit factor is net gains divided by net losses.
- `trades_summary.csv` includes **all** selected grid rows, even with no
  trades. It reports Wilson win-rate CIs and fixed-seed percentile CIs from
  95% day-block bootstrap (whole active UTC entry days, trade-count-weighted).
  Design p-values use a two-sided normal approximation with bootstrap SE;
  low-N or degenerate designs have p=1. BH across the entire selected grid
  includes these rows. There is no separate holdout significance gate.
- `SURVIVOR` requires BH significance, positive design net mean and CI
  lower bound, then holdout N ≥ max(30, ceil(`min-n`/2)), net mean > 0 and
  PF > 1.1. Robustness is the fraction of immediate neighbours in the four
  grid dimensions with positive mean net in both windows (unscored is not
  positive). `SUMMARY.md` contains coverage, frozen thresholds, family size,
  survivors and the descriptive holdout top 20; that list does not promote
  a setup. Report bytes are deterministic for the same inputs/settings.

Minute OHLC cannot resolve the true tick sequence, queue position or adverse
selection. The profile is not a tick-volume profile, position data are
sampled at 5m, and the p-values are approximations under dependence. These
outputs are research evidence, not a claim of executable edge.
