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

For the aggTrades footprint family:

```bash
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B scripts/research/setup_lab.py \
  --setups footprint --data-dir D:/RTB-Flow/data \
  --design-from 2025-11-01 --design-to 2026-06-30 \
  --holdout-from 2026-07-01 --holdout-to 2026-12-13 \
  --out D:/RTB-Flow/results/setup_lab/footprint_2025_2026_taker --low-priority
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
| `klines_1m/YYYY-MM-DD.parquet` | `open_time`, `close_time` (ms; close is the final ms of the minute), `open`, `high`, `low`, `close`, `volume`, `quote_volume`; optional `taker_buy_volume` (missing or invalid values are unknown, never zero) |
| `oi_history/YYYY-MM-DD.parquet` | 5m `timestamp` (ms), `sum_open_interest`, `sum_open_interest_value` |
| `net_positions/YYYY-MM-DD.parquet` | 5m `timestamp` (ms), `longAccount`, `shortAccount`, `longShortRatio` |
| `funding_rate/funding_rates.json` | Object with `schema_version`, `symbol`, `source_url`, `retrieved_at_utc`, and `rows`: `[timestamp_ms, rate]` pairs. Rates are fractions; the observed schema version is `1.0`. |
| `liquidations/YYYY-MM-DD.parquet` | Read only for `liquidation_cascade` and `liquidation_context`: `timestamp` (ms), `price`, `quantity`, `side` (forceOrder `SELL` = long liquidated; `BUY` = short liquidated). |
| `aggTrades/YYYY-MM-DD.parquet` | Read only for `footprint`: `timestamp` (UTC ms), `price`, `quantity`, `is_buyer_maker` (True = SELL aggressor, False = BUY aggressor). Each valid day is streamed in 262,144-row batches and reduced per minute into 5m/15m/1h bars with a bounded two-day cache; missing or invalid days are unknown, never filled. |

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

For `footprint`, a missing or invalid aggTrades day is likewise **unknown**:
it produces no events, is excluded from design threshold calibration and is
reported per window as `aggTrades footprint files: ... UTC days` with the
unavailable UTC dates and reasons (`missing` or `invalid`). An invalid day is
any file whose required columns or dtypes are wrong, or that has a null,
non-positive/non-finite price or quantity, a price at or above $10M, or a
timestamp outside that UTC day. A valid day with no trades contributes zero
trades. Trades are assigned to the UTC minute containing their timestamp and
aggregated causally into the signal bar ending at the bar close; no later
trade or later day is read for a completed bar.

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
| `mp_structure` | Causal Market Profile structure (session Initial Balance and extensions, completed-day type and P/b/D shape, developing value-area migration, prior-day LVN/HVN and poor highs/lows, prior-session and prior-5-day composite VAH/VAL), events (IB acceptance/failure, LVN traverse, HVN rejection, poor-extreme retest, weekly/session VA rejection), regime filters and management exits on 5m/15m/1h bars. 72 variants × 12 exit/management configs = 5,184 rows; see below. |
| `footprint` | Causal aggTrades footprint per 1m minute aggregated into 5m/15m/1h signal bars: $10 price buckets with buy/sell aggressor volume, bar delta, delta at bar high/low, max trade notional, large-trade counts/notional, trade speed. Events: absorption, thin/heavy exhaustion and consecutive-push delta decline, unfinished-auction retest, stacked diagonal imbalances (continuation and retest), large-order print clusters (continuation and fade), tape acceleration. 10 bases × 5 context filters × 3 TFs × 2 sides × 12 exit/management configs = 3,600 rows; see below. |
| `l2_zone_trigger` | 1-minute decision clock at prior UTC-day VAH/VAL/VPOC zone touches with a causal S7 L2 feature filter (`none`, `absorb`, `pull`, `stack`, `imbalance`, `absorb_pull`) and bps stop/target exits (15/20 bps stop, 30/45 bps target, 15/30/60 min timeout). 18 zone×variant setups × applicable sides × 12 exit configs = 288 rows; reads `--l2-zone-dir`; see below. |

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

### Market Profile structure and management family

`mp_structure` builds causal structure features from completed 1m bars on
UTC sessions **Asia 00–08, Europe 08–13, US 13–21** and on completed UTC
days. No feature uses a later minute or an unfinished day/session:

- **Initial Balance (IB).** Each session's first 60 minutes (indices
  `start..start+59`) must be complete and valid; otherwise its IB is unknown.
  IB high/low are exposed only once the hour completes. Extensions are IB
  high/low shifted by 1.0× and 1.5× the IB range.
- **Day type and profile shape.** A completed UTC day is `trend` when its
  full-day range is ≥1.5× its first-60m IB range, otherwise `balance`.
  Profile shape uses the completed prior day's VPOC location within its
  range: `P` in the upper third, `b` in the lower third, `D` in the middle.
  These classifications are used only for subsequent session/day decisions.
- **Developing value area and migration.** The current UTC day's $10-bucket
  profile (typical price HLC/3, 70% value area via the existing contiguous
  expansion rule) is recomputed from completed minutes up to the event
  close. Migration vs the prior completed day is `higher` when both
  developing VAL and VAH are above the prior VAL/VAH, `lower` when both are
  below, and `overlapping` otherwise.
- **LVN/HVN.** The prior complete day's $10-bucket histogram is smoothed
  with a 3-bucket centred moving average. Interior strict local minima with
  smoothed volume ≤0.5× the mean smoothed volume are LVNs; strict local
  maxima ≥1.5× the mean are HVNs. Levels are bucket centres, capped to the
  16 strongest per side, sorted. Unknown without a complete valid prior day.
- **Poor highs/lows.** From the prior complete day: the extreme minute has a
  poor high/low when its excess tail (upper/lower wick beyond the candle
  body) is <10% of the day range, and the summed volume of the 3 minutes
  ending at the extreme minute is ≥1.5× the day's mean 1m volume.
- **Composite weekly profile.** VAH/VAL/VPOC of the prior 5 complete UTC days
  merged from their $10-bucket histograms; unknown if any of the 5 days is
  incomplete.
- **Session profile.** Prior-session VAH/VAL/VPOC from its completed 60m+
  session bars: Asia uses yesterday's US session (13:00–21:00), Europe uses
  today's Asia, US uses today's Europe.
- **Regime inputs.** Realized volatility is the percentile rank of the last
  completed day's daily range/close within the trailing 20 completed days;
  design-quantile thresholds are measured on the design window and frozen
  (low ≤1/3 quantile, high ≥2/3 quantile). Daily trend is the sign of the
  trailing 5-day return (`close(previous day) / close(5 days earlier) − 1`,
  i.e. six completed daily closes).

Events on 5m/15m/1h bars (all events — IB and non-IB — only inside a session,
with the signal bar ending strictly before the session end; bars ending at the
session close and bars in the 21:00–24:00 UTC gap emit no Market Profile event;
IB events additionally require the IB hour completed):

- **IB acceptance and failure.** `ib_accept_ext1`/`ib_accept_ext15` require a
  fresh close beyond the session IB high (LONG) or low (SHORT) plus one
  subsequent close beyond; structural target is the 1.0×/1.5× IB extension
  in the trade direction. `ib_fail` requires a close beyond then back inside
  the IB, trading back toward the opposite IB boundary.
- **LVN fast-traverse.** A fresh close across a prior-day LVN (`prev_close`
  on one side, `close` beyond) toward the next prior-day HVN ahead of the
  close; structural target is that next HVN, trigger level the crossed LVN.
- **HVN rejection.** Bar touches a prior-day HVN and closes back on the
  approach side; structural target is the opposite prior-day value-area
  boundary.
- **Poor high/low retest.** Retest of a prior-day poor high/low trading
  toward the unfinished extreme (distance ≥1 ATR), structural target the
  extreme; trigger level for invalidation is the retest bar's adverse
  extreme.
- **Weekly/Session VA rejection.** Rejection at the prior-5-day composite
  VAH/VAL or the prior-session VAH/VAL, structural target the opposite
  boundary.

Predeclared regime filters (each compared with `none`) are `vol_low`,
`vol_high`, `trend_up`, `trend_down`, `prior_balance`, `prior_trend`,
`va_align` and `va_against` (VA migration aligned/opposed to the trade side).
Unknown regime inputs emit no event and increment the corresponding
`mp_structure_*_unknown` counter.

Eight event bases (`ib_accept_ext1`, `ib_accept_ext15`, `ib_fail`,
`lvn_traverse`, `hvn_reject`, `poor_retest`, `weekly_va_reject`,
`session_va_reject`) × 9 filters × 3 TFs × 2 sides × **12 exit/management
configs = 5,184 rows**. The 12 predeclared configs per TF are 4 ATR/R grid
points (including one partial TP1/breakeven), 2 structural-target exits, 2
invalidation exits, 2 ATR trailing exits (`trail_1r`) and 2 session-close
hold exits. Management semantics:

- `atr`: pure ATR stop/target grid (ignores the structural cap); `structural`:
  target forced to the variant's structural cap (rejected if not at least the
  grid minimum).
- `invalidation`: exit at the first 1m close back beyond the triggering level
  (LONG close below, SHORT above); risk exits take priority over targets on
  the same bar and mark ambiguity.
- `trail_1r`: initial stop and ATR target; once completed favorable
  excursion reaches +1R, a 1×ATR trailing stop (`best − ATR`, never looser
  than the initial stop) is active from the next bar, evaluated stop-first.
- `session_close`: ATR stop/target with timeout replaced by the current UTC
  session's final 1m close. The session is resolved from the entry bar's UTC
  minute-of-day, so an entry at or after 24:00 UTC belongs to the next UTC
  day's Asia session (00:00–08:00) and exits at that session's final 1m close
  (07:59) instead of being censored at the day boundary.

All management modes remain causal on 1m OHLC with the existing stop-first
ambiguity rule and work with both `--entry-model taker` and maker flags.
`SUMMARY.md` adds a "Market Profile dimension summaries" section
(trade-count weighted gross/net by event, level, timeframe, regime filter,
management mode and side) and the frozen realized-volatility percentile
thresholds when `mp_structure` is selected; reports for other families are
unchanged.

### Footprint absorption, exhaustion and order-flow family

`footprint` reads `aggTrades` day by day with the 5 GiB RSS guard and a
two-day loader cache (never all days at once). Each valid day is validated in
262,144-row Parquet batches, assigned to UTC minutes and reduced into 5m/15m/1h
signal bars. Price buckets are **$10** wide (same width as the Volume Profile
family). For each signal bar the footprint records buy and sell aggressor
volume per bucket (`is_buyer_maker=True` is a SELL aggressor; `False` is a BUY
aggressor), total volume, bar delta (buy − sell), volume/delta in the bucket
containing the bar high and low, total buy/sell volume in a two-bucket zone at
each extreme, max per-trade notional, counts and notional of large trades,
trade count and trades per second (`trades / (TF minutes × 60)`), and the
longest stacked-imbalance run centers. All bar decisions use only trades in
that bar's completed minutes and completed prior bars; a missing or invalid day
yields unknown footprint fields, no events, resets cross-bar footprint state
and is excluded from calibration.

Design-only thresholds are fitted over the valid design aggTrades days and
frozen before holdout:

- **Large-order threshold.** The design p99.9 of per-trade notional
  (`price × quantity`). The distribution is kept as a bounded log-bin histogram
  (base `1.0001`, 0.01% relative bins) and the threshold is the upper edge of
  the bin containing the 99.9th percentile rank. A trade is large when
  `notional >= threshold`; without design trades the threshold is unknown and
  no large-order events are produced.
- **Tape speed p95 by TF.** The design 95th percentile of per-bar trades per
  second, computed per TF from all complete bars of valid design days.
- **Volatility regime thresholds.** Reused from the trailing 20-day realized
  volatility percentile rank of daily range/close (`low` ≤ 1/3 quantile,
  `high` ≥ 2/3 quantile of the design values), identical to the Market Profile
  family.

Events on 5m/15m/1h bars (trade direction documented; side-specific events
emit only the observed side; all require a valid footprint bar with positive
volume and finite OHLC):

- **Absorption (`absorb`).** Bar closes down with negative delta at least 20%
  of volume, sell volume in the two buckets at the low at least 40% of volume,
  and close off the low by at least 25% of the bar range → LONG reversal
  (mirror: up bar, positive delta, high-zone buy share, close off high → SHORT).
- **Exhaustion, thin vs heavy extreme (`exhaust_thin`, `exhaust_heavy`).**
  Volume in the bucket containing the bar high (low) is ≤10% (thin) or ≥30%
  (heavy) of bar volume and the close reclaims at least 25% of the bar range
  from that extreme → reversal away from the high (low).
- **Exhaustion, delta decline across pushes (`exhaust_delta_dec`).** Two
  consecutive prior bars and the current bar push to successive new highs with
  strictly decreasing bar delta (`delta_cur < delta_prev1 < delta_prev2`) →
  SHORT reversal; mirror successive new lows with increasing delta → LONG.
- **Unfinished-auction retest (`unfinished_retest`).** The previous completed
  bar had a thin high (low); the current bar retests it (`high >= prior_high`
  and `close < prior_high`, mirror for low) → reversal away from the unfinished
  extreme.
- **Stacked imbalances (`stacked_cont`, `stacked_retest`).** Diagonal
  convention: buy imbalance at bucket `i` when `buy_i >= 3 × sell_{i-1}` and
  `sell_{i-1} > 0`; sell imbalance at bucket `i` when
  `sell_i >= 3 × buy_{i+1}` and `buy_{i+1} > 0`. A stack is a run of at least
  three consecutive buckets with the same-side diagonal imbalance; the longest
  run wins (ties: center nearest the close, then lower center). `stacked_cont`
  trades with the stack direction on the current bar; `stacked_retest` trades
  with the prior bar's stack direction when the current bar trades into the
  prior stack center (`low <= center`/`close > center` for buy support; mirror
  for sell resistance).
- **Large-order print clusters (`large_order_cont`, `large_order_fade`).** At
  least three large trades on one side in the bar with that side's large
  notional greater than the opposite side's. Continuation trades with the
  cluster; fade trades against it.
- **Tape acceleration (`tape_accel_cont`).** Bar trades per second is strictly
  above the design p95 threshold for its TF and bar delta is non-zero; trade
  with the delta sign.

Optional context filters are each predeclared and compared with `none`:
`prior_va` requires the close within 0.5 ATR of any prior UTC-day VAH/VAL/VPOC
from the causal `vp_levels` state, `vwap_side` requires the close on the
trade-favorable side of the current UTC-day session VWAP, and `vol_low`/
`vol_high` require the trailing 20-day realized-vol percentile at or below the
design lower/upper third. Unknown filter inputs emit no event and increment
`footprint_prior_va_unknown`, `footprint_vwap_unknown` or `footprint_rv_unknown`.

Ten event bases × five filters × three TFs × two sides × **12 exit/management
configs = 3,600 rows**. The 12 configs reuse `mp_exit_grid` per TF: four ATR/R
grid points (including one partial TP1/breakeven), two structural-target
exits, two invalidation exits, two `trail_1r` trailing exits and two
`session_close` exits. Structural targets use the predeclared projection
`close + side × (bar high − bar low)`; invalidation exits use the signal bar low
for LONG and high for SHORT. Management modes, stop-first ambiguity and both
`--entry-model taker` and maker flags are identical to the existing
simulation. `SUMMARY.md` adds a "Footprint dimension summaries" section
(trade-count weighted gross/net by event, timeframe, filter and side) and the
frozen footprint thresholds when `footprint` is selected; reports for other
families are unchanged.

### L2 zone trigger family (research only)

`l2_zone_trigger` uses a **1-minute decision clock** (the only Setup Lab
family with `tf_minutes = 1`): a 1m bar whose high/low range contains a prior
complete UTC day's VAH, VAL or VPOC (the same $10-bucket 70% profile as
`vp_levels`) is a zone event. VAL touches are LONG; VAH touches are SHORT; a
VPOC touch is LONG when the bar opened above it and SHORT when it opened below
(an open equal to VPOC emits no VPOC event). The **decision cutoff** is `T`,
the 1m bar's exclusive end; the zone bar is complete at `T`, and entry is at
the next 1m open. All thresholds are fitted on the design window only and
frozen before holdout.

Variants are evaluated on the 60 seconds before the 1m close using the S7 L2
feature rows (`--l2-zone-dir`, built by `scripts/research/l2_zone_build.py`
from `l2_windows.py`). The L2 **sampling timestamp** is the last whole-second
sample at or before `T - 1 s` (a separate concept from cutoff `T`); its
features use the trailing 60 s, and nothing with timestamp `>= T` may affect
the signal. An event is admitted only when all 60 required one-second rows
ending at the sampling timestamp are present and `usable = true`; a missing or
unusable row excludes the event from **all** variants including `none`, and
`SUMMARY.md` reports admitted and excluded event counts per window. aggTrades
are validated causally against the cutoff: an event whose `[T - 60 s, T)` slice
lies entirely before the day's first invalid trade row is unaffected; an event
whose slice contains or follows that first invalid row is excluded from
admission for every variant including `none` and is counted with its own
`agg_invalid` exclusion reason. Variants:

- `none`: control (every admitted event).
- `absorb`: aggressive quantity against the trade side over the 60 s bar,
  counting trades with timestamp in `[T - 60 s, T)` (`SELL` aggressor for LONG,
  `BUY` aggressor for SHORT, from streamed aggTrades), is in the top design
  quintile (>= the design 80th percentile of
  admitted design events' against-side 60 s volume) **and** own-side 10 bps
  depth keeps at least 70% of its level 60 s earlier (current >= 0.7 × earlier).
- `pull`: opposite-side 10 bps depth falls at least 30% in 60 s (current <= 0.7 ×
  earlier).
- `stack`: own-side 10 bps depth rises at least 30% in 60 s (current >= 1.3 ×
  earlier).
- `imbalance`: 10 bps depth imbalance is at least 0.3 in the trade direction
  (`side × imbalance_10bps >= 0.3`).
- `absorb_pull`: both `absorb` and `pull`.

Variant names are `<zone>_<variant>` (`val`, `vah`, `vpoc` × the six triggers).
`val` rows are LONG only, `vah` rows SHORT only, and `vpoc` uses both sides.
Exits are in **basis points of the entry price** (management `bps`), not ATR
multiples: stop 15 or 20 bps, target 30 or 45 bps, timeout 15, 30 or 60
minutes; 12 configs per setup/side, with same-bar stop-first ambiguity. In the
report the `stop_atr`/`target_r` columns hold these bps values. Default taker
cost is `2 × (--taker-bps + --slippage-bps)` (13 bps round trip); `--entry-model
maker` and the maker flags reuse the existing passive fill model (default fill
rule `cross`), with bps target/stop distances measured from the actual maker
fill. The grid is 24 setup/side combinations × 12 exits = **288 rows**. A
missing aggTrades file or structural schema failure leaves aggressive volume
unknown (no `absorb` or `absorb_pull` trigger on that day) and increments
`l2_zone_agg_unknown`; a malformed row is handled causally as above.

S7 feature builder (writes one Parquet per UTC day plus `<day>.manifest.json`
and a root `manifest.json`; each day is written to a temp file and renamed
atomically, and a day with matching inputs is skipped on rerun). The skip
manifest fingerprints the selected raw L2 files (`path`, `size`,
modification time) and the event windows; replacing raw files at the same
paths rebuilds the day. It covers every file the reader can consult (the
previous, current and next day's diff/checkpoint files and the previous through
next-plus-one day reports) and records absent report paths so a report
appearing later also rebuilds the day. Overlapping or adjacent S5 event windows of a day are
merged before reading, and each window includes 120 s of history before its
first decision sampling second so the trailing 60 s features are available.
Largest-level age is capped at 120 s, so merged and unmerged reads with at
least 120 s of history give identical full feature rows. `--l2-root` is
repeatable and absolute; the first root that has the day's `diff` data wins
and roots are never mixed within a day. Days run in parallel with `--workers`
and use the shared free-RAM/RSS guards and `--max-seconds` per-day budget:

```bash
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B scripts/research/l2_zone_build.py \
  --l2-root D:/RTB-Flow/results/data-recovery/historical/cryptohftdata/btcusdt/depth_l2_raw \
  --data-dir D:/RTB-Flow/data \
  --from 2026-06-17 --to 2026-12-13 \
  --out D:/RTB-Flow/results/setup_lab/l2_zone_trigger_features \
  --workers 6 --low-priority
```

Screen command (the screen reads only the S7 directory and never reconstructs
L2; `--l2-zone-dir` is required for this family, and `--setups all` without it
keeps the previous families only):

```bash
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B scripts/research/setup_lab.py \
  --setups l2_zone_trigger \
  --l2-zone-dir D:/RTB-Flow/results/setup_lab/l2_zone_trigger_features \
  --data-dir D:/RTB-Flow/data \
  --design-from 2026-06-18 --design-to 2026-09-30 \
  --holdout-from 2026-10-01 --holdout-to 2026-12-13 \
  --out D:/RTB-Flow/results/setup_lab/l2_zone_trigger_screen --low-priority
```

`SUMMARY.md` adds an "L2 zone trigger events" section with the S7 directory,
admitted/excluded counts per window and the frozen absorb volume quintile
threshold when `l2_zone_trigger` is selected; reports for other families are
unchanged. It also includes an **event-level uplift table**: every admitted
event is simulated independently (no overlap skipping) per zone, side, exit
config and window, while the CSV/de-overlapped grid statistics stay as before.
For each variant the table reports triggered N, mean gross bps of triggered
events, mean gross bps of all admitted events, their difference, and a
deterministic day-block bootstrap 95% interval of the difference. The bootstrap
interval is conditional on resampled draws that contain a triggered event. The
30-trade floor of the S6 verdict uses the de-overlapped holdout trade count,
not the event-level table count.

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
  Date blocks use the UTC day of the actual entry fill: for maker trades, a
  resting LIMIT placed before midnight that fills on the next UTC day belongs
  to the next day's block.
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

## Causal L2 window features (research only)

`backend_nautilus/analysis/setup_lab/l2_windows.py` reads raw `@depth@100ms`
L2 windows from an absolute `--l2-root` (the parent of `btcusdt/depth_l2_raw`
or the raw directory itself) and returns one causal row per UTC second:
`ts_ms`, `mid`, `spread_bps`, bid/ask depth and imbalance inside 5/10/25 bps of
mid, the largest resting level per side within 25 bps (price, quantity, age in
seconds capped at 120 s), the trailing 10 s and 60 s change in 10 bps depth per
side, and
`usable`. `usable` is false when the second carries a declared gap, cold start,
continuity/seam flag, or an empty/crossed book; unusable rows never produce a
trigger. Features at second `t` use only book data with timestamp `<= t`.
Windows warm-start from checkpoints and are read in chunks of at most 20
minutes (`MAX_CHUNK_MS`); the book and continuity helpers are imported read-only
from the recorder and book-shock modules, and no input is modified.

The S4 one-day benchmark counts 3-minute windows ending at each 1m close whose
bar range contains the prior UTC day's VAH, VAL or VPOC, then writes one-row-per-
second Parquet output under `results/setup_lab/l2_zone_trigger_bench/`:

```bash
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B scripts/research/l2_zone_bench.py \
  --l2-root D:/RTB-Flow/results/data-recovery/historical/cryptohftdata/btcusdt/depth_l2_raw \
  --data-dir D:/RTB-Flow/data \
  --day 2026-10-05 \
  --out D:/RTB-Flow/results/setup_lab/l2_zone_trigger_bench/2026-10-05 \
  --low-priority
```

The benchmark applies the shared memory guard (default 5 GiB RSS ceiling),
prints window count, rows, usable fraction, wall time, rows/s and peak RSS, and
stores `rows.parquet` plus `summary.json` in the output directory.
