# BTC External-Feature Study (Q1–Q5)

Research-only BTCUSDT external-feature study for the owner request L1. It tests
five preregistered ideas using new external inputs (Coinbase premium, Deribit
DVOL, COIN-M quarterly basis, stablecoin supply, QQQ) on the same BTC years as
earlier studies. It never feeds the Signal Engine or bots, never touches the
Cribado cache or its hashed surface, and is not strategy approval,
certification, or promotion evidence.

## Frozen preregistration

The authoritative preregistration is copied verbatim under `## Specs` in
[`odd/tasks/btc-external.md`](../odd/tasks/btc-external.md). Summary:

- **S1 inherited base:** same instrument, timing, costs, funding, admission,
  percentiles, timing null, month-block bootstrap and reporting as
  `backend_nautilus/analysis/positioning_study` (specs S1–S5, S8 there),
  imported and reused unchanged. Known reporting fixes (filled entry/exit
  prices, 11/20 bps per-year columns, survivors recomputed from stored gates)
  are preserved.
- **S2 stages:** Discovery decisions 2021-03-01..2023-12-31; confirmation
  2024-01-01..2026-12-20. BTC prices of both periods were used by many earlier
  studies; only the external features are new, so confirmation is not pristine.
  Discovery must not read or print BTC prices after 2023-12-31 23:59 UTC.
- **S3 ideas (primary H=24h, entry 1m open at T+5min):**
  - **Q1 `coinbase_premium`** (every 4h): hourly premium = Coinbase BTC-USD
    close / Binance spot BTCUSDT close − 1 for the same hour; d = mean last 24
    premiums − mean last 168. d ≥ p90 LONG; d ≤ p10 SHORT.
  - **Q2 `vol_premium_long`** (every 4h): DVOL last hourly close known at T
    (bar `ts` is open, close known at `ts+1h`) minus annualized realized vol
    of last 30 days from hourly perpetual log returns
    (`sqrt(24*365)`, vol points). v ≥ p90 LONG only.
  - **Q3 `basis_crowding`** (every 4h): annualized basis = (quarterly close /
    COIN-M perpetual close − 1) * 365 / days to expiry for the COIN-M BTCUSD
    quarterly with nearest expiry ≥30 days away; b = mean of last 24 hourly
    values from one contract (recomputed with contract chosen at T).
    b ≥ p90 SHORT; b ≤ p10 LONG.
  - **Q4 `stablecoin_growth`** (T=00:00 UTC daily): g = 7-day percent change
    of USD-pegged stablecoin supply using last daily value stamped ≤T−24h.
    g ≥ p80 LONG; g ≤ p20 SHORT. Supply history may have provider revisions:
    not point-in-time.
  - **Q5 `us_equity_lead`** (T=22:00 UTC on US trading days): r = QQQ
    adjusted close-to-close return of that day's session. r ≥ p80 LONG;
    r ≤ p20 SHORT over trailing 180 calendar days of sessions. Uses only
    sessions closed by T (20:00 EDT / 21:00 EST).
- **S4 percentiles:** trailing 180 days excluding current value, ≥80% of
  expected samples (Q5: of sessions in the window). Missing-hour limits: Q1
  ≥22/24 and ≥150/168 matched hours; Q3 ≥22/24; Q2 DVOL close not older than
  3h and ≥95% hourly returns. No forward-fill beyond these limits.
- **S5 neighbours (stability only, never selectable):** H=12h; H=48h; looser
  thresholds (90→85, 10→15, 80→70, 20→30); tighter (90→95, 10→5, 80→90,
  20→10).
- **S6 discovery gate (all five):** (a) ≥80 scored (Q5/Q4 ≥60); (b) net mean
  >0; (c) timing-null p ≤0.05; (d) ≥3/4 neighbours positive; (e) minimum
  remaining net mean over removing each calendar quarter >0 (L5 correction;
  single quarter fails). Only gate (a) failing is labelled `INSUFFICIENT
  DATA`, not a survivor.
- **S7 confirmation gate (survivors only, run once, all six):** (a) ≥60
  scored; (b) net mean >0; (c) timing-null p and month-block bootstrap p each
  ≤0.05 after Holm correction over two p-values per survivor plus the four
  previous-study confirmation p-values (0.07529, 0.2176, 0.08529, 0.3228);
  (d) minimum remaining net mean over removing each calendar quarter >0
  (L5 correction); (e) ≥3/4 neighbours positive; (f) net mean >0 in ≥2 of 3
  years. No parameter change after
  results; no survivor means confirmation is never computed.
- **S8 change:** best-quarter removal replaces top-5%-trade trimming in the
  gate; top-5%-removed mean and symmetric 5% trimming are still reported.
  Pre-run correction L5: the gate value is the **minimum** over all calendar
  quarters of the net mean of the remaining trades after removing that
  quarter (must be > 0; all trades in one quarter FAILS), and the quarter
  giving the minimum, its trade count and share of total net are reported.
- **S9:** even CONFIRMED only warrants building a tradable version with new
  data feeds, a stop and a fresh Replay. Report MDE per idea and the running
  count of BTC ideas tried in this search as a caveat.

## Recorded implementation choices (before source edits)

Logged as L2 in `odd/tasks/btc-external.md`. Key conservative choices:

- All external/price loaders filter `ts < stage_end` at Parquet read
  (discovery cutoff 2024-01-01T00:00Z; confirmation cutoff 2026-12-21T00:00Z).
  Input/config/code fingerprints always hash the shared discovery prefix
  (same positioning inputs plus all five external files filtered at
  2024-01-01T00:00Z). Confirmation compares fingerprints, recomputes discovery
  survivors from the stored five gates/labels/booleans, refuses with exit 2
  and no output if anything disagrees or there is no survivor, and evaluates
  only survivors.
- Q1 windows use hour-open timestamps `T-24h..T-1h` and `T-168h..T-1h`;
  matched hours require valid Coinbase and Binance spot closes. Spot 1h
  validity (rule documented after the run; inherited loader already enforced
  it before results): `close_time` must equal `open_time + 1h - 1ms`; an hour
  with a truncated `close_time` is invalid/missing and breaks the hour match.
- Q2 hourly perpetual close requires all 60 valid 1m bars of the UTC hour
  (minute-59 close); 720 log returns ending at T, ≥684 finite; realized vol is
  sample std (ddof=1) × `sqrt(24*365)` × 100 in vol points. DVOL picks latest
  present row in `[T-4h, T-1h]`; an invalid latest present row blocks older
  rows. Only long signals.
- Q3 chooses minimum-expiry quarterly from the loaded universe with
  `expiry - T >= 30d` inclusive; post-expiry rows are never used; days to
  expiry uses each hour-open timestamp to the contract's 08:00 UTC expiry in
  fractional days; no contract switching on missing hours; ≥22/24 required.
- Q4 uses latest present row stamp `<= T-24h` and requires an exact row at
  that stamp minus 7 days; an invalid latest row blocks fallback; daily
  thresholds need ≥144/180 finite samples.
- Q5 session close = actual session open + 6.5h; decision exists only on dates
  with a QQQ row whose close ≤22:00 UTC (holidays/weekends absent, null
  adjclose missing). Threshold expected count is stored session stamps in the
  trailing 180-day window including invalid sessions. Q5 timing null uses a
  zero-padded full calendar daily 22:00 grid so whole-calendar-day shifts and
  exact time admission are uniform; observed mean matches primary stats.
- Pre-run correction L5 (supersedes the earlier highest-mean removal): for
  every calendar quarter of scored trades by entry UTC date, compute the net
  mean of all trades remaining after removing that quarter; the gate value is
  the minimum of those remaining means and must be > 0, so a single-quarter
  set leaves no remainder and FAILS. Report the quarter giving that minimum
  (ties → earliest label), its trade count and its share of total net.
  Symmetric 5% trim removes `ceil(0.05*N)` from each tail. Confirmation Holm
  family order puts the four previous-study p-values first, then two p-values
  per survivor in Q1..Q5 order; standard step-down `holm_reject` (missing p
  as 1.0). Gate f counts years 2024/2025/2026 with scored mean >0; need ≥2.
- Running count caveat (reworded by L5): 5 ideas here, 11 with the
  positioning study, and earlier studies in this search screened thousands of
  rule variants on the same BTC prices, so nominal p-values understate the
  chance of a false positive. Report MDE per idea and this caveat in
  SUMMARY/gates; also disclose confirmation is not pristine, stablecoin supply
  is revised/not point-in-time, and external features are not wired into the
  trading engine so even CONFIRMED only warrants building a tradable version
  with new feeds, a stop and a fresh Replay.

## Data-quality facts (L3; no outcomes inspected)

- `coinbase_btcusd_1h.parquet`: 61,140 rows 2020-01-01..2026-12-23, 7 gaps
  (max 6h); hour alignment with Binance spot confirmed (median |premium| 4.2
  bps at zero shift, 24 bps at ±1h).
- `deribit_dvol_1h.parquet`: 50,400 rows from 2021-03-24, 1 gap (2h); Q2 has
  no percentile until about late August 2021.
- `cm_btcusd_1h.parquet`: 27 quarterlies plus `BTCUSD_PERP` (from
  2020-08-11); a contract with ≥30 days to expiry exists for 54,561 of 55,296
  hours since 2020-09-01; ~400 rows stamped after the contract's 08:00 UTC
  expiry are never used.
- `stablecoin_supply_1d.parquet`: daily, no gaps, 2019-06-09..2026-12-23; 29
  days with |change| >3% (early-2021 provider revisions/launches and May-2022
  UST collapse) are not cleaned; disclosed as not point-in-time.
- `qqq_1d.parquet`: one row per session, `ts` is regular open (13:30 or 14:30
  UTC); last row (2026-12-22) is null and treated as missing.

## CLI

Exact discovery command (for the parent; T1 did not run real outcomes):

```bash
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B \
  scripts/research/external_study.py \
  --stage discovery \
  --data-dir D:/RTB-Flow/data \
  --extra-klines-dir D:/RTB-Flow/results/research_data/btcusdt/klines_1m \
  --metrics-file D:/RTB-Flow/results/research_data/btcusdt/futures_metrics_5m.parquet \
  --funding-file D:/RTB-Flow/results/research_data/btcusdt/funding_rates_2020_2026.json \
  --premium-file D:/RTB-Flow/results/research_data/btcusdt/premium_index_1h.parquet \
  --spot-1h-file D:/RTB-Flow/results/research_data/btcusdt/spot_klines_1h.parquet \
  --spot-prehistory-dir D:/RTB-Flow/results/research_data/btcusdt/spot_klines_1m_grid \
  --external-dir D:/RTB-Flow/results/research_data/btcusdt/external \
  --output D:/RTB-Flow/results/external_study/btc_external_discovery_v1 \
  --low-priority
```

Confirmation uses the same inputs plus
`--stage confirmation --discovery-dir D:/RTB-Flow/results/external_study/btc_external_discovery_v1`
and a new `--output`, runs only discovery survivors, and refuses exit 2 if
discovery has no survivor or any fingerprint differs.

All listed flags are required and read-only. Optional: `--low-priority`,
`--bootstrap-draws` (10000), `--timing-null-draws` (10000), `--seed` (12345),
`--min-free-ram-gb` (0.5), `--max-rss-gb` (2.5). Exit codes: `0` artifacts
written, `2` invalid input/IO/refusal with empty stdout and no output, `3`
memory abort.

## Artifacts (deterministic, atomic)

- `SUMMARY.md`: gate table first (discovery a–e; confirmation a–f), plain
  wording, disclosures/clock boundaries, statistics table including top-5%
  removed, symmetric 5% trimmed, minimum-quarter-removal mean/quarter/trades/
  net share, timing-null p, bootstrap p, null summary and MDE, confirmation
  Holm family note,
  neighbours, coverage/inputs, determinism.
- `gates.json`: stage, fingerprints, config, per-idea stats/timing/bootstrap/
  neighbours/gates/label/survivor (discovery) or verdicts/Holm details
  (confirmation), survivors/confirmed, previous p-values, running counts
  (5 here, 11 with positioning study) and the rule-variants caveat.
- `trades.csv`: admitted Q1–Q5 trade rows including censored/unavailable
  statuses and filled entry/exit prices for scored rows, gross/funding/net at
  11/13/20 bps.
- `per_year.csv`: per-idea yearly stats with `net_11bps_mean_bps` and
  `net_20bps_mean_bps`.
- `neighbours.csv`: four stability neighbours per idea.
- `null.csv`: timing-null distribution summary, p-value, MDE and bootstrap.
- `coverage.csv`: monthly feature availability/threshold readiness/signals/
  scored trades per evaluated idea plus spot 1h input coverage.

## Implementation and safety

- Package: `backend_nautilus/analysis/external_study/` (`models.py`,
  `inputs.py`, `features.py`, `engine.py`, `report.py`, `cli.py`); script:
  `scripts/research/external_study.py`; tests:
  `backend_nautilus/tests/analysis/test_external_study.py`.
- Reuses `positioning_study` unchanged (thresholds, admission, costs/funding,
  timing null, month-block bootstrap, Holm, report field/format helpers),
  `compression_study.source` / `setup_lab.source` price adapter and
  `edge_scan.safety` memory guard; no hashed Cribado surface edits.
- Bounded streaming: one 1m UTC day at a time, external maps bounded by input
  files/180-day history windows, Q2 hourly ring bounded at 1024 hours, compact
  outcomes; target RSS <2.5 GB / free RAM floor, low priority optional.
- T1 tests are synthetic-only; no real historical outcome was computed or
  inspected. Real discovery/confirmation runs remain parent-owned and results
  are gitignored.

## Result (final; recorded after the single run, no rerun)

Run provenance: both stages used branch head commit
`1f5fedba6b6181684c46a135f55717497a0857fb`. Protocol records:
`D:/RTB-Flow/results/external_study/protocol_discovery_v1.txt` and
`.../protocol_confirmation_v1.txt`. Artifacts:
`D:/RTB-Flow/results/external_study/btc_external_discovery_v1/` and
`D:/RTB-Flow/results/external_study/btc_external_confirmation_v1/`.
No spec, gate, parameter or statistic changed after results; the study was
not rerun; no code under `external_study/` was edited (code fingerprint kept).

### Discovery (2021-03-01..2023-12-31)

**Survivor: Q1 only.** Q2–Q5 fail all with negative net mean and 0/4
neighbours positive.

| Idea | Scored | Net mean bps | Timing-null p | Neighbours positive | Min-quarter-removed mean bps | Label |
|---|---:|---:|---:|---:|---:|---|
| Q1 coinbase_premium | 236 | +22.15 | 0.0492 | 4/4 | +6.92 | SURVIVOR |
| Q2 vol_premium_long | 151 | -59.47 | 0.9762 | 0/4 | -98.16 | NOT SURVIVOR |
| Q3 basis_crowding | 359 | -17.55 | 0.6273 | 0/4 | -22.83 | NOT SURVIVOR |
| Q4 stablecoin_growth | 435 | -19.32 | 0.6450 | 0/4 | -39.35 | NOT SURVIVOR |
| Q5 us_equity_lead | 291 | -12.58 | 0.5084 | 0/4 | -23.71 | NOT SURVIVOR |

Q1 discovery gates a–e all pass; its minimum-quarter-removal statistic comes
from removing 2022Q2 (28 trades, 72.44% share of total net). Discovery Q1 MDE
was 52.33 bps (other ideas 40.80–60.49 bps).

### Confirmation (2024-01-01..2026-12-20; Q1 only, run once)

**Confirmed: none. Q1 is NOT CONFIRMED.**

| Idea | Scored | Net mean bps | Gate c Holm p (timing / bootstrap) | Gate d min-quarter-removed bps | Gate e (neighbours) | Gate f (years) | Verdict |
|---|---:|---:|---|---:|---|---|---|
| Q1 coinbase_premium | 288 | +4.47 | FAIL (0.104 / 0.4036) | FAIL (-4.54) | PASS (3/4) | PASS (2/3) | NOT CONFIRMED |

Gates a (288 scored) and b (+4.47 bps) pass; gates c and d fail. Confirmation
MDE was 35.64 bps. Q2–Q5 confirmation outcomes were never computed (only the
discovery survivor was evaluated).

### Verification and disclosures

- A blind independent recomputation matched all 1,472 discovery trades and
  gates. The confirmation run was not independently recomputed.
- **Finding B1 (disclosed before the confirmation run):** the inherited spot
  loader rejects hours with a truncated `close_time` (`close_time !=
  open_time + 1h - 1ms`). That rule was committed before results but was
  missing from the documented Q1 validity list; it is now documented above as
  added after the run. With it Q1 exact discovery p = 0.0490; without it
  (accepting those hours) p = 0.0699; restoring a single one of the six can
  flip the gate. The rule was not changed in either direction and does not
  alter the final confirmation verdict (NOT CONFIRMED).
- **Caveats:** Q1 also moves with USDT/USD (not only US spot demand); 2022Q2
  gave 72% of Q1 discovery profit; minimum detectable effect is 36–52 bps
  across these runs, so this is a failure to confirm, not proof of no edge.
  Q2–Q5 confirmation outcomes were never computed. Running count caveat:
  5 ideas here, 11 with the positioning study, and earlier studies in this
  search screened thousands of rule variants on the same BTC prices, so
  nominal p-values understate the chance of a false positive.
