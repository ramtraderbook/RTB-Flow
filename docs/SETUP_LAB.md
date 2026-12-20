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

To run only a liquidation family on the full research split (use a new
output directory each time):

```bash
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B scripts/research/setup_lab.py \
  --setups liquidation_cascade --data-dir D:/RTB-Flow/data \
  --extra-klines-dir D:/RTB-Flow/results/research_data/btcusdt/klines_1m \
  --design-from 2025-06-28 --design-to 2026-06-30 \
  --holdout-from 2026-07-01 --holdout-to 2026-12-13 \
  --out D:/RTB-Flow/results/setup_lab/liquidation_cascade_2025_2026 --low-priority

D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B scripts/research/setup_lab.py \
  --setups liquidation_context --data-dir D:/RTB-Flow/data \
  --extra-klines-dir D:/RTB-Flow/results/research_data/btcusdt/klines_1m \
  --design-from 2025-06-28 --design-to 2026-06-30 \
  --holdout-from 2026-07-01 --holdout-to 2026-12-13 \
  --out D:/RTB-Flow/results/setup_lab/liquidation_context_2025_2026 --low-priority
```

Add `--entry-model maker` (see "Maker LIMIT execution model" below) to simulate
passive maker entry fills instead of taking the next 1m open; the default
`--entry-model taker` leaves every existing report byte-identical.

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
| `klines_1m/YYYY-MM-DD.parquet` | `open_time`, `close_time` (ms; close is the final ms of the minute), `open`, `high`, `low`, `close`, `volume`, `quote_volume`; optional `taker_buy_volume` (missing or invalid values are unknown, never zero) |
| `oi_history/YYYY-MM-DD.parquet` | 5m `timestamp` (ms), `sum_open_interest`, `sum_open_interest_value` |
| `net_positions/YYYY-MM-DD.parquet` | 5m `timestamp` (ms), `longAccount`, `shortAccount`, `longShortRatio` |
| `funding_rate/funding_rates.json` | Object with `schema_version`, `symbol`, `source_url`, `retrieved_at_utc`, and `rows`: `[timestamp_ms, rate]` pairs. Rates are fractions; the observed schema version is `1.0`. |
| `liquidations/YYYY-MM-DD.parquet` | Read only for `liquidation_cascade` and `liquidation_context`: `timestamp` (ms), `price`, `quantity`, `side` (forceOrder `SELL` = long liquidated; `BUY` = short liquidated). |

`--extra-klines-dir` points directly to optional daily 1m files of the same
schema; valid primary slots always win. Missing, invalid and duplicate
slots are unavailable (never filled forward). When an extra file supplies a
missing primary slot it also supplies that slot's `taker_buy_volume` when
valid. A present slot whose primary file lacks `taker_buy_volume` keeps the
primary price bar and leaves taker buy volume unknown. Absent complete prior days,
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
| `liquidation_context` | Same causal 5/15/60-minute forceOrder cascades, filtered by design-frozen relative intensity (notional / traded quote volume), forced-flow price displacement in ATR, and event context (24h trend, session VWAP side/distance, OI change). Enters either next bar or after exhaustion (1 or 3 below-median minutes, 30-minute cap). 13 predeclared variant combinations; see below. |
| `vp_levels` | Causal daily Volume Profile levels (prior UTC day VAH/VAL/VPOC, developing current-day VAH/VAL/VPOC, naked VPOCs of the previous 5 days), events (rejection, accepted breakout, failed breakout, VPOC magnet) and predeclared flow confirmations on 5m/15m/1h bars. 14 variants, 6,048 rows including the exit grid; see below. |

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

### Liquidation context family

`liquidation_context` reuses the same causal rolling forceOrder windows and
burst cooldown, with independent cooldown state per trigger (raw p99,
relative-intensity p95/p99). Its frozen grid has 13 predeclared variants
(`fade`/`continuation` × `next`/`exh1`/`exh3` × trigger × displacement ×
filter), so 13 × 3 TFs × 2 sides × 72 exit configs = 5,616 hypothesis rows.
The 13 variants are `fade_next_ratio99_d1_none`,
`fade_exh1_ratio99_d1_none`, `fade_exh3_ratio99_d1_none`,
`fade_exh1_raw99_d1_none`, `fade_exh1_ratio95_d1_none`,
`fade_exh1_ratio99_d2_none`, `fade_exh1_ratio99_d1_trend`,
`fade_exh1_ratio99_d1_vwap`, `fade_exh1_ratio99_d1_vwapdist`,
`fade_exh1_ratio99_d1_oi`, `fade_exh1_ratio99_d2_oi`,
`continuation_exh1_ratio99_d1_none` and
`continuation_exh1_ratio99_d1_trend`.
All thresholds are fitted or predeclared on the design window only:

- **Trigger.** `raw99` uses the design p99 of raw rolling notional.
  `ratio95`/`ratio99` use the design p95/p99 of rolling notional divided by
the rolling quote volume of the same complete 1m bars window. Any missing
1m bar or missing design liquidation day invalidates that window (unknown,
never zero). Known zero-liquidation windows count in calibration.
- **Forced-flow displacement.** Open of the first window minute to close of
the last window minute, divided by the most recent aligned ATR at or before
the event close, signed in the forced-flow direction (`SELL` = long
liquidations expect a fall; `BUY` = short liquidations expect a rise).
Thresholds are design-fixed at ≥1 or ≥2 ATR.
- **Context filters.** `trend` requires the trailing 24h close-to-close
return to oppose the forced-flow direction; `vwap` requires price on the
forced-flow side of the current UTC session VWAP; `vwapdist` requires
absolute distance from session VWAP ≥1 ATR; `oi` requires fractional OI
change over the cascade window <0 (deleveraging) using only OI samples
known by the event close. If any required OI sample is missing, the OI
filter yields no event and increments `liquidation_context_oi_unknown`.
- **Entry.** `next` is the control entering at the next 1m open. `exh1` and
`exh3` enter on the first 1m close strictly after the cascade where
per-minute liquidation notional on that side falls below its design median
for 1 or 3 consecutive minutes, respectively. Because recorded minutes are
mostly zero, the design
median is calibrated on positive per-minute notionals (known active design
minutes); observed zero minutes count as exhausted below that median. The
wait is capped at 30 minutes after the cascade close; unresolved events are
dropped and counted (`..._max_wait`). Crossing
UTC midnight uses the next day's liquidation file when available and the
next day is inside the same research window; missing data is unknown and
dropped, never treated as zero. Entry ATR remains the most recent aligned
ATR at the cascade close.

`SUMMARY.md` also includes trade-count weighted per-dimension summaries
across the family grid (mode, entry, trigger, displacement filter, TF and
side) with gross/net design and holdout figures, so concentration is
visible beyond survivors; these tables are descriptive, not a gate. When
neither liquidation family is selected, existing family reports are
unchanged.

### Volume profile levels family

`vp_levels` builds causal Volume Profile levels from completed 1m bars. The
prior UTC day profile exists only when all 1,440 minutes are valid and total
volume is positive; otherwise its VAH/VAL/VPOC are unknown. Minute volume is
assigned to its HLC/3 typical price in **$10 buckets** (finer than the $25
buckets of `value_area`; the width is predeclared). The 70% value area uses
the same contiguous expansion approach as `value_area`; VAL/VAH are the
lower/upper bucket edges and VPOC is the center of the highest-volume bucket
(lowest bucket on a tie). The developing current-day profile recomputes from
the same bucketing using only the current day's completed 1m bars up to the
event close; a missing or invalid minute makes the developing profile
unknown. Naked VPOCs are the VPOC of each complete profile of the previous
5 UTC days not yet traded through (`low <= VPOC <= high` on any later
completed 1m bar) before the signal bar starts. The active naked set is unique,
sorted and causal; a touch during the current signal bar still counts for that
bar and is removed from later bars.

The "session" for profile-family flow features is the current UTC day from
00:00. Daily VWAP is cumulative typical-price volume weighting from the day
start through the event close. Event-bar delta is the sum over its 1m bars of
`taker_buy_volume - (volume - taker_buy_volume)`. Session CVD is the cumulative
sum of those 1m deltas from the day start through the event close. Relative
volume divides the event signal-TF bar volume by the trailing 20 UTC-day mean
of the same TF bar ending at the same UTC clock slot (same UTC hour and
intra-hour offset); all 20 prior days must be present, valid and have a
positive mean. Missing or invalid `taker_buy_volume` leaves delta/CVD unknown
(never zero). All thresholds below are predeclared/fixed, not fitted on the
holdout.

Events on 5m/15m/1h signal bars:

- **Rejection at a level.** At prior VAH/VAL, a bar approaching from inside
  touches the boundary (`open < VAH <= high` closing below VAH, or
  `low <= VAL < open` closing above VAL) and trades back inside with the
  rejection. At prior VPOC and naked VPOC, both support/resistance directions
  are tested (`open > L`, `low <= L <= high`, `close > L` is LONG; the mirror
  is SHORT); when several naked VPOCs trigger the same side, the nearest to
  the close is used.
- **Breakout with acceptance.** `accept_prior_va_n1` requires a fresh close
  beyond prior VAH/VAL plus one subsequent close beyond (the close before the
  streak is back on the original side). `accept_dev_va_n2` applies the same
  fresh-breakout rule to the developing VAH/VAL for two subsequent closes.
  Trades with the breakout.
- **Failed breakout.** `fail_prior_va_n1`/`fail_prior_va_n2` require one/two
  consecutive closes beyond prior VAH/VAL followed by a close back inside;
  trades back inside.
- **VPOC magnet.** `magnet_dev_vpoc` trades toward the developing VPOC when
  the close is inside the developing value area and
  `abs(VPOC - close) >= 1 ATR`.

Structural target options use the simulator's structural target cap together
with the full 72-config ATR/R exit grid (target_R remains the minimum accepted
structural distance): rejections/failed breakouts target the opposite prior
value-area boundary, and the magnet targets the developing VPOC. Accepted
breakouts use the ATR/R grid only because the opposite boundary/VPOC lies
behind the breakout entry direction.

Predeclared variants (14 × 3 TFs × 2 sides × 72 exit configs = **6,048
hypothesis rows**, pruned to the ~6,000 bound):

| Variant | Level | Event | Confirmation | Structural target |
|---|---|---|---|---|
| `reject_prior_va_none` | `prior_va` | reject | `none` | opposite boundary |
| `reject_prior_va_delta_favor` | `prior_va` | reject | `delta_favor` | opposite boundary |
| `reject_prior_va_delta_against` | `prior_va` | reject | `delta_against` | opposite boundary |
| `reject_prior_va_cvd_div` | `prior_va` | reject | `cvd_divergence` | opposite boundary |
| `reject_prior_va_rel_vol` | `prior_va` | reject | `rel_volume` | opposite boundary |
| `reject_prior_va_vwap_side` | `prior_va` | reject | `vwap_side` | opposite boundary |
| `reject_prior_va_vwap_conf` | `prior_va` | reject | `vwap_confluence` | opposite boundary |
| `reject_prior_vpoc` | `prior_vpoc` | reject | `none` | opposite boundary |
| `reject_naked_vpoc` | `naked_vpoc` | reject | `none` | prior opposite boundary |
| `accept_prior_va_n1` | `prior_va` | accept_n1 | `none` | grid only |
| `accept_dev_va_n2` | `dev_va` | accept_n2 | `none` | grid only |
| `fail_prior_va_n1` | `prior_va` | fail_n1 | `none` | opposite boundary |
| `fail_prior_va_n2` | `prior_va` | fail_n2 | `none` | opposite boundary |
| `magnet_dev_vpoc` | `dev_vpoc` | magnet | `none` | VPOC |

The six flow confirmations are separate predeclared filters compared with
their `none` control on the `reject_prior_va` anchor: `delta_favor`/`delta_against`
require event-bar delta sign aligned/opposed to the trade; `cvd_divergence`
requires the session price extreme in the trade direction (LONG new session
low, SHORT new session high) while session CVD does not make the matching new
extreme; `rel_volume` requires event-bar volume ≥1.5× the trailing 20-day
mean; `vwap_side` requires the close on the trade-favorable side of daily
VWAP; `vwap_confluence` requires the triggered level within 0.5 ATR of daily
VWAP. Missing/invalid delta, CVD, relative volume or VWAP increments the
corresponding `vp_levels_*_unknown` missing counter and produces no signal.
`SUMMARY.md` includes trade-count weighted per-dimension gross/net summaries
for level, event, timeframe, confirmation and side when `vp_levels` is
selected; reports with only other families are unchanged.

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
- Mean gross/net returns use entry notional; in the default taker model costs
  are fixed at `2 × (taker-bps + slippage-bps)`, default 13 bps regardless of
  exit path. In the opt-in maker model each leg is charged separately as
  described below. MFE/MAE in initial R omit unknowable excursions on the
  terminal touch bar (timeout includes its full bar). Net-R drawdown tracks the
  running peak-to-trough drop. Profit factor is net gains divided by net losses.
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

## Maker LIMIT execution model (opt-in, research only)

`--entry-model taker` is the default and preserves prior outputs byte-for-byte.
`--entry-model maker` applies to all families and adds these parameters:
`--maker-offset-bps` (default 2), `--maker-timeout-minutes` (default 5),
`--maker-fill-rule cross|touch` (default `cross`), `--maker-bps` per side
(default 2), and `--tp-maker` (flag).

At the signal bar close a passive LIMIT is placed at the reference close ×
`(1 − offset_bps/10000)` for LONG or × `(1 + offset_bps/10000)` for SHORT,
rounded passively to the 0.1 price increment (floor for LONG, ceiling for
SHORT). It fills only in a later 1m bar within the timeout whose low (LONG) or
high (SHORT) trades strictly beyond the limit under `cross`, or reaches it
under `touch`; the fill price is always the limit price. If no bar fills it by
the timeout, the trade is missed and counted. A resting order occupies its
timeout window for non-overlap, and exits/timeouts are measured from the fill
bar. Pessimism: if the stop level is also reached in the fill bar, the stop is
assumed to hit after the fill in that same bar and takes precedence (marked
ambiguous when the target is also touched in that bar); a target touched in
the fill bar is never allowed to fill before the entry.

With `--tp-maker`, take-profit legs (TP1 partial and final target) are also
LIMIT orders at the target price using the same fill rule and maker cost.
Entry legs always use `--maker-bps`; take-profit legs use `--maker-bps` when
`--tp-maker` is set, otherwise they use taker cost and touch behavior. Stops,
breakevens and timeouts always use taker cost. Taker exit cost per side is
`--taker-bps + --slippage-bps` (the default round trip is 13 bps). For a
partial trade the exit cost is weighted 50/50 between the TP1 and remainder
legs. Net bps uses these maker-model costs; gross bps remains price-only.

When maker mode is on, `trades_summary.csv` adds `entry_model` and the maker
parameter columns (`maker_offset_bps`, `maker_timeout_minutes`,
`maker_fill_rule`, `maker_bps`, `tp_maker`) to every row, plus per-window
`filled_entries`, `missed_entries`, `fill_rate = filled / (filled + missed)`
and `mean_entry_improvement_bps` for design and holdout. Entry improvement is
the signed bps difference of the fill price against the next 1m open
reference (`side × (next_open − fill) / next_open × 10000`). `SUMMARY.md` adds a
"Maker entry model" section with the parameters, overall missed entries, fill
rate and mean entry improvement, and the same figures per
family/setup/TF/side hypothesis summed across the selected exit grid. The
parameters are omitted from taker-mode reports so default output is unchanged.

Maker LIMIT fills are still an OHLC approximation: a 1m bar cannot resolve
queue position, partial fills, order priority, adverse selection or the true
intrabar path. `cross` vs `touch` only bounds the optimism of the fill
condition. These results are research evidence, not an executable edge or a
promotion path.

Minute OHLC cannot resolve the true tick sequence, queue position or adverse
selection. The profile is not a tick-volume profile, position data are
sampled at 5m, and the p-values are approximations under dependence. These
outputs are research evidence, not a claim of executable edge.
