# BTC Zone + Order-Flow Study

Research-only, preregistered study on BTCUSDT perpetual: completed day/week
footprint value-area and extreme zones, 5m order-flow triggers, daily UTC trend
filter, structural stop, and 72 h hold (with 24/48/120 h and other neighbours
for stability only). It never feeds the Signal Engine or bots and touches no
Cribado cache hash surface. The authoritative preregistration is
`odd/tasks/btc-zone-flow.md` (`## Specs`, S1–S13); this document describes the
implementation and how to run it.

## Run commands

Python (single process, low priority where supported):

```text
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B scripts/research/zone_flow_study.py --stage discovery --data-dir D:/RTB-Flow/data --extra-klines-dir D:/RTB-Flow/results/research_data/btcusdt/klines_1m --footprint-dir D:/RTB-Flow/results/research_data/btcusdt/footprint_1m --funding-file D:/RTB-Flow/results/research_data/btcusdt/funding_rates_2020_2026.json --output D:/RTB-Flow/results/zone_flow/discovery_v1 --low-priority
```

Confirmation (only after discovery outputs exist with at least one survivor;
runs once, survivors only, plus G0 as control for uplift context):

```text
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B scripts/research/zone_flow_study.py --stage confirmation --data-dir D:/RTB-Flow/data --extra-klines-dir D:/RTB-Flow/results/research_data/btcusdt/klines_1m --footprint-dir D:/RTB-Flow/results/research_data/btcusdt/footprint_1m --funding-file D:/RTB-Flow/results/research_data/btcusdt/funding_rates_2020_2026.json --discovery-dir D:/RTB-Flow/results/zone_flow/discovery_v1 --output D:/RTB-Flow/results/zone_flow/confirmation_v1 --low-priority
```

`--output` must be a new directory outside the input directories and outside
`nautilus_indicator_cache`. Bad paths, bad schemas, existing output, tampered
discovery gates, missing survivors, or mismatched code/config/input
fingerprints exit 2 with empty stdout and no output directory. Memory-guard
abort exits 3 (`--min-free-ram-gb`, default 0.5; `--max-rss-gb` default 2.5).
Optional deterministic flags: `--null-draws` (default 5000),
`--bootstrap-draws` (default 10000), `--seed` (default 12345). Discovery never
opens kline or footprint files after 2023-12-31; confirmation ends 2026-12-15
and no position crosses either boundary (forced close at the last minute).

## Result

T1 implementation and the discovery run are done.

- **Discovery** (code commit `3b4cf13f`, artifacts in
  `D:/RTB-Flow/results/zone_flow/discovery_v1/`, see `SUMMARY.md`): **no
  survivor**. A blind recomputation matched 2,420 trades and all 30 gates.
  G0 zone-and-trend-only was -13.75 bps, equal to random entries; the
  structural stop was hit in 73–83% of trades.
- **Follow-up exploration** on 2020–2023 (`diagnostics/`: about 150
  feature-horizon pairs, 5 stops, 4 flow rules) led to four rules frozen in
  `PROTOCOL_V2.md`. An independent single run on 2024-01-01..2026-12-15
  (`confirmation_v2/`, script sha256
  `e77d2db12d06981d2c404b5de5f0b87eeaa706c5c120f5fa369f9d5500342d08`)
  produced: K1 +6.1 bps (187 trades, p 0.523), K2 -20.2 bps (241 trades),
  K3 -3.5%/yr, K4 -19.4%/yr, zone-only control -22.5 bps; **all NOT
  CONFIRMED**. K3 had p 0.0002 on 2020–2023, a clear example of selection.
  Minimum detectable effects were 60–90 bps per trade; 2024–2026 is now spent
  for these rules and no study rerun or rule/gate/statistic change is allowed.
- **Data note**: monthly Binance aggTrades archives for 2020-04, 2020-05,
  2020-11 and 2022-08..11 are cut or duplicated; the daily archives are
  complete (37 days were rebuilt from daily archives; see also the footprint
  L4 update: absent minute rows in an existing day file are zero flow, not
  missing data).

## Frozen rules (preregistered)

- **Data**: 1m klines read via the existing `CompressionMarketSource`
  (primary `data/btcusdt/klines_1m` plus `--extra-klines-dir` fill-only).
  Order flow: compact daily `{date}.fp.parquet` (`minute_ms`, `bucket` =
  `floor(price/10)*10` USD, `buy`, `sell`, `n`) and `{date}.sz.parquet`
  (`minute_ms`, `q_buy_t0..q_sell_t3` and `n_buy_t0..n_sell_t3`, tiers by
  aggregated-trade USD notional: t0 <10k, t1 10k–100k, t2 100k–1M, t3 >=1M).
  Per-minute footprint volume can differ from klines at minute boundaries; day
  totals match. An existing fp+sz day file pair is a present day; absent
  minute rows inside it are zero flow (not missing data), per the 2026-12-23
  update (2,548 days, none absent; 11 days have 1381-1438 minute rows). A
  missing/invalid day file pair leaves its day/week zones and order-flow
  statistics missing (never filled silently).
- **Stages**: discovery decision days 2020-03-01..2023-12-31; confirmation
  2024-01-01..2026-12-15. BTC prices of both stages were used by many earlier
  studies, so confirmation is not pristine. Signals whose entry minute falls
  after the stage end are skipped; positions are closed at the 1m close of the
  stage's last minute.
- **Trend (00:00 UTC day D from completed days)**: daily bars require all 1440
  valid minutes. With 25 consecutive completed closes D-25..D-1,
  `SMA20(D-1)=mean(D-20..D-1)`, `SMA20(D-6)=mean(D-25..D-6)`; UP if
  `close(D-1) > SMA20(D-1)` and `SMA20(D-1) > SMA20(D-6)`; DOWN mirrored;
  otherwise no new trades that day (strict inequalities; any gap -> none).
- **ATR**: 14-day simple mean of true ranges of 15 consecutive completed days
  D-15..D-1, each TR using the prior day's close; any gap -> unavailable.
- **Zones (completed periods only)**: profile volume per `$10` bucket is
  `buy+sell` from the footprint day(s). 70% value area expands from the VPOC
  (lowest bucket on a volume tie) by the larger immediate neighbouring bucket
  volume; equal positive neighbours include both. `VAL = low_idx*10`,
  `VAH = (high_idx+1)*10`, `VPOC = (poc_idx+0.5)*10`. Prior-day zones need the
  prior day's complete klines+footprint; prior completed ISO week (Mon–Sun)
  needs all seven footprint days. UP supports: `day_val, day_vpoc, day_low,
  week_val, week_vpoc`; DOWN resistances: `day_vah, day_vpoc, day_high,
  week_vah, week_vpoc`.
- **Touch (5m bars)**: UP: `low <= zone + 0.05*ATR` and previous 5m close
  `> zone + 0.05*ATR`; DOWN mirrored. First touch per zone per day; later
  zones with strict distance `< 0.10*ATR` from an already touched zone that
  day count as the same zone. Equal-bar hits follow the zone order above. A
  setup lives 48 five-minute bars including the touch bar (closes strictly
  before touch-close + 4 h; 2 h neighbour = 24 bars), carries across UTC
  midnight with its touch-day zones/ATR, and dies on a 5m close strictly
  beyond `zone -/+ 0.25*ATR`. An invalid 5m bar during its life kills it.
- **Triggers (first qualifying bar per setup/family; entry next 1m open)**:
  - G0 `zone_only` control: only the touch bar itself, UP close
    `> zone - 0.25*ATR` (strict; DOWN mirrored).
  - G1 `absorption`: last 15m footprint delta ratio `(buy-sell)/(buy+sell)`
    `<= p10` (DOWN `>= p90`) of the trailing distribution; UP close
    `>= zone` and `>= low15 + 0.5*(high15-low15)` (DOWN mirrored with
    `<= high15 - 0.5*range`).
  - G2 `delta_flip`: delta summed over the 120 minutes immediately before the
    touch bar start `<0` (DOWN `>0`); last 15m ratio `>= p90` (DOWN `<= p10`);
    UP close `> zone` (DOWN `< zone`).
  - G3 `big_vs_small`: last 60m large-trade (t2+t3) delta ratio `>0` and
    `>= p80` (DOWN `<0` and `<= p20`), small-trade (t0) ratio `<0` (DOWN `>0`),
    UP close `> zone` (DOWN `< zone`).
  - G4 `failed_break`: an earlier 5m close beyond the zone after the touch,
    then a later 5m close back beyond it (`>` for UP, `<` for DOWN) with 15m
    delta ratio `>0` (DOWN `<0`).
  - Trailing percentiles use the 288 five-minute closes of each of the 30
    completed UTC days before the decision day (expected 8640 samples; require
    at least 6912 = 80% valid); the current day/current value are excluded.
    A missing footprint day makes all that day's order-flow statistics missing.
- **Stop / exit**: UP stop = `min(min low of valid 5m bars from touch bar
  through trigger bar, zone) - 0.10*ATR` (DOWN mirrored with max high and
  `+`). Skip when `|entry - stop| / ATR < 0.15` or `> 1.0` (bounds inclusive
  allowed). Stop triggers on any 1m low/high from the entry minute through
  the minute before the timeout open (or the stage's last minute); fill =
  `min(stop, open) * (1 - 0.0005)` for UP and `max(stop, open) * (1 + 0.0005)`
  for DOWN (adverse 5 bps). Otherwise exit at the 1m open `entry + 72h`
  (neighbours 24/48/120 h), or at the last stage minute close if forced. No
  target, trailing or trend exit.
- **Admission**: one open/pending position at a time per trigger family
  across both directions. A signal at a 5m close is ignored if a position is
  open or pending at that close (including a position timing out at the next
  open). The setup/family trigger is still consumed; ignored signals are never
  queued.
- **Costs/funding**: 13 bps round trip primary; 8 bps (maker entry, taker
  exit; labelled optimistic) and 20 bps also reported. Funding settlements
  satisfy `entry_ms < stamp_ms <= exit_ms`; long pays a positive rate:
  `funding_cost_bps = side * sum(rate*10000)`, `net = gross - cost -
  funding_cost`. Any missing settlement in the hold makes net unknown/unscored.
  The 5 bps stop slip is part of the exit price/gross.
- **Neighbours (stability only, never selectable)**: hold 24 h, hold 48 h,
  hold 120 h, trigger window 2 h, stop buffer 0.25*ATR. Note: G0 fires only
  on the touch bar itself (age 0), so its 2 h trigger-window neighbour is
  identical to its primary run and still counts as one of the five listed
  neighbour variants.
- **Matched random null**: per observed primary scored trade, draw a random 5m
  decision slot among stage days with the same trend direction and same
  decision-date calendar quarter, apply the observed stop distance in ATR
  units to the drawn day's ATR, same 72 h hold/stage forced close, stop fill,
  costs and funding, and chronological one-position admission (candidate
  entry boundary must be strictly greater than the previous position's
  block-until: timeout open boundary or stop minute). 5000 fixed-seed draws
  per trigger; one-sided `p = (1 + #{null >= observed}) / (valid_draws + 1)`;
  MDE at the 5% one-sided level = `(1.6448536269514722 + 0.8416212335729143)
  * null_sd`; MDE at the 1.25% one-sided level used by the G1–G4 discovery
  gate = `(2.2414027276049464 + 0.8416212335729143) * null_sd` (both are
  reported; no gate or statistic changed). The null uses a sparse
  range-min/max table built once per run for fast draws under 3 GB.
- **Uplift over G0**: net mean difference (trigger − G0) with paired
  month-block bootstrap over all UTC calendar months of the stage (10000
  draws, fixed seed), one-sided `p = (1 + #{draw_diff <= 0}) / (valid + 1)`.
- **Gates**: discovery per trigger: (a) >=80 scored trades, (b) net mean >0,
  (c) matched-null p <= 0.0125 for G1–G4 (G0: 0.05), (d) >=4/5 neighbours net
  >0, (e) least-favourable single-quarter-removal net mean >0, (f) >=3/4 years
  net >0. G0 is judged with the same discovery gate but reported apart as
  "zone and trend only" and excluded from the survivor list. S11 does not
  require uplift over G0: discovery uplift is descriptive only; confirmation
  survivors only: (a) >=50, (b) net mean >0, (c) Holm rejects both matched-null
  and uplift-bootstrap p-values (alpha 0.05 across all survivors' 2k p-values),
  (d) >=4/5 neighbours, (e) quarter-removal mean >0, (f) >=2/3 years net >0.
  G0 stays a control in confirmation.
- **Statistics**: per trigger and per year/side, win rate, average win/loss
  (loss as positive magnitude), payoff, profit factor, net mean/median, average
  R (`net_bps / stop_distance_bps`), stop rate, median hours held, MFE/MAE in
  ATR, worst trade, max drawdown, annualized return at 1x (geometric product
  of scored net returns over stage calendar days / 365.25), per zone type and
  per direction descriptive tables, and MDE at both the 5% and 1.25%
  one-sided levels. Years/quarters use decision date.

## Artifacts

Deterministic, timestamp/path-free, published atomically into the new output
directory:

- `SUMMARY.md` — gate table first, plain wording, disclosure, statistics,
  per-year, per-direction/per-zone descriptive tables, neighbours, null/uplift,
  coverage notes and an explicit whether order flow adds over zone and trend
  statement.
- `gates.json` — stage, fingerprints, config, per-trigger gates/stats/null/
  uplift/breakdowns, survivors or confirmed list, disclosures.
- `trades.csv` — every admitted primary trade with prices, timestamps, zone,
  trigger metrics/thresholds, stop, exit reason, gross/funding/net at 13/8/20
  bps, R, hours, MFE/MAE ATR.
- `per_year.csv` — trigger × stage year statistics and side counts.
- `neighbours.csv` — trigger × five stability variants.
- `null.csv` — matched-null and uplift-bootstrap rows.
- `coverage.csv` — per month × trigger data availability, missing footprint
  days, trend/ATR/zone readiness, setups, signals, admissions, scored trades
  and skip counters.

## Implementation and reuse

Package: `backend_nautilus/analysis/zone_flow/` (`models.py`, `profile.py`,
`inputs.py`, `engine.py`, `report.py`, `cli.py`) and CLI wrapper
`scripts/research/zone_flow_study.py`. Tests are synthetic-only:
`backend_nautilus/tests/analysis/test_zone_flow.py` and
`backend_nautilus/tests/analysis/test_zone_flow_causality.py`.

Reused read-only helpers (never edited): `CompressionMarketSource`
(`compression_study/source.py`), funding loader/tolerance and `holm_reject` /
`funding_rate_sum` (`positioning_study`), `min_quarter_removal`
(`external_study`), `MemoryGuard`/`lower_priority` (`edge_scan.safety`),
deterministic atomic report pattern. No file from
`_HASHED_INDICATOR_DIRS`/`_HASHED_SPECIFIC_FILES` or any other Cribado cache
hash surface was changed.

## Test verification (T1; synthetic only)

Focused test command (one process, low priority):

```text
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B -m pytest backend_nautilus/tests/analysis/test_zone_flow.py backend_nautilus/tests/analysis/test_zone_flow_causality.py -q
```

The suite covers value area (hand example, tie both sides, VPOC tie), trend
timing/strictness and ATR causality, touch/first-touch/merge rules, each
trigger both directions at thresholds, stop placement/gap fill/entry-bar
stop/skip bounds/72 h timeout, funding sign/boundary/unknown, null pool
matching and admission, all gates on both sides, synthetic planted edge vs
noise, completed-period zoning + missing footprint day fail-closed, poison
after decision/exit causality, stage isolation via unreadable poison files
after 2023-12-31, tampered-gate/no-survivor/bad-input refusals, and byte-level
determinism. The causality file adds the post-decision flow-poison check,
the exact prior-2h delta window boundary and the 5/10/11 null-admission
boundary. No real historical outcome is computed or inspected in T1; the
parent runs the real discovery/confirmation studies.
