# BTC Positioning Study (4h / daily, positioning data)

Research-only BTCUSDT perpetual study requested by the owner (L1): start from
zero in BTC, 4h and daily ideas, with the same problem of few trades. It tests
six preregistered ideas (P1–P6) using futures positioning metrics, funding,
spot 1h flow, and daily trend-ensemble exposure. It never feeds the Signal
Engine or bots, never touches the Cribado cache or its hashed surface, and is
not strategy approval, certification, or promotion evidence.

## Frozen preregistration

The authoritative preregistration is copied verbatim under `## Specs` in
[`odd/tasks/btc-positioning.md`](../odd/tasks/btc-positioning.md). Summary:

- **Stages (S2):** Discovery decisions 2021-03-01..2023-12-31; Confirmation
  2024-01-01..2026-12-20. BTC prices of both periods were already examined by
  earlier studies with other rules; only the positioning data is new, so
  **confirmation is not pristine**. Trades may not cross stage boundaries.
- **Timing (S3):** decision at T; 5m positioning metrics use the last row with
  `ts` in [T-60min, T-10min]; funding feature uses 3 settlements strictly
  before T-1min; 1h spot bars must have closed by T; entry is the 1m open at
  T+5min, exit at entry+H. One position at a time per idea (both sides
  together), path completeness from entry through exit inclusive.
- **Causal thresholds (S4):** trailing 180-day percentiles of the same feature
  on the same decision schedule, excluding the current value, requiring at
  least 80% of expected samples (540 P1, 1080 P2–P5). No full-sample statistic.
- **Costs (S5):** 13 bps round trip + signed funding for settlements
  `entry < ts <= exit` (long pays positive rates); 11 and 20 bps also reported.
- **Ideas (S6):** P1 `funding_neg_long`, P2 `oi_flush_long`, P3
  `oi_backed_momentum`, P4 `smart_vs_crowd`, P5 `spot_led_flow` (all primary
  H=24h), P6 `trend_ensemble` (long/flat daily exposure, 9 lookbacks, 90-day
  volatility scaling to 25%, 6.5 bps per unit turnover, funding on exposure).
- **Neighbours (S7):** P1–P5 H=12h, H=48h, looser thresholds, tighter
  thresholds; P6 vol target off, lookbacks<=90, lookbacks>=30, rebalance only
  when target changes >=0.10. Never selectable; stability gate only.
- **Statistics and null (S8):** per-side counts, gross/funding/net mean/median,
  win rate, profit factor, worst trade, max drawdown, per-year, top-5%-removed
  mean, UTC-month block bootstrap (10,000 draws, fixed seed); P6 daily series,
  annualized return, Sharpe, max drawdown, time in market, turnover, timing
  excess. Timing null circularly shifts the signal (P6: exposure) series within
  the stage by a random offset of at least 10 days, same admission/costs/
  funding, 10,000 draws, one-sided p.
- **Gates (S9–S11):** discovery needs all four gates per idea (scored >=80,
  net mean >0, timing-null p<=0.10, >=3/4 neighbours positive); confirmation
  only for survivors needs all five (scored >=60, net mean >0, both p-values
  Holm-adjusted <=0.05, trimmed mean >0, >=3/4 neighbours). P6 floors use 700
  days and annualized/timing-excess criteria. No parameter changes after
  results. Even CONFIRMED only warrants building a tradable version with a stop
  and a fresh Replay Nautilus.

## Recorded implementation choices (least favourable, before coding)

These choices are also logged as L3 in the task file before source edits:

- A 24h OI change compares snapshots obtained by the same S3 rule at T and
  T-24h; 24h price return uses completed 1m closes at T and T-24h. Null, zero,
  and non-finite required values are missing.
- P5 needs all 1440 perp 1m bars and all 24 spot 1h bars closed by T, each with
  finite non-negative volume and `0 <= taker_buy <= volume`, sum volume > 0;
  otherwise the feature is missing.
- Thresholds use half-open [T-180d, T), numpy linear quantiles, inclusive
  `<=`/`>=` boundaries; if mutually exclusive conditions both fire on a
  degenerate threshold the signal is 0.
- P1 requires all three settlements strictly before T-1min. Trades missing any
  settlement in the hold are funding-unknown, excluded from net statistics and
  from the scored floor, and counted. P6 daily returns require the full 1m path,
  entry/exit open, and all settlements in the interval.
- Split-censored entries (`exit >= stage_end`) consume admission. P6 realizes
  returns only for days whose next-day T+5 exit is in the stage; last stage day
  has no realized P6 return/exposure and fresh stage starts at zero exposure.
- P6 incomplete/missing daily close resets all state/warmup; missing or zero
  90-return volatility gives scaling 0 (fail closed); sample std ddof=1 simple
  daily returns annualized with sqrt(365); entry when flat and close == max of
  lookback including today, exit on strict close < running-max midpoint stop.
- Timing-null offsets satisfy `min(s, N-s) >= 10 days`; p =
  `(1 + #{null >= observed}) / (valid_draws + 1)`. Bootstrap p is the share of
  month-block resamples <= 0.
- Scored/net floors require outcome scored and funding known; top-5% removal
  removes `ceil(0.05*N)` largest values; P6 best-1% removal uses
  `ceil(0.01*N)` largest daily returns. P6 annualized return is geometric over
  valid scored days; time in market = fraction valid days with exposure > 0;
  turnover = sum |delta exposure| over realized days.
- Confirmation Holm family is the conservative 2*k p-values (timing-null and
  bootstrap for k survivors) at alpha 0.05, standard step-down Holm. Confirmation
  compares config/code/input fingerprints recorded by discovery on the shared
  discovery prefix (<= 2023-12-31), recomputes discovery survivors from the
  stored gate statuses/booleans and refuses exit 2 with no output if the
  survivor list or survivor booleans disagree, refuses when there is no
  survivor or any fingerprint differs, and evaluates only survivors.
- Discovery loaders and fingerprints never expose data/rows/days after
  2023-12-31 23:59 UTC. P4 failing only the scored-count floor is labelled
  `INSUFFICIENT DATA` and remains not a survivor.

## Data-quality facts (supplied by parent, no outcomes inspected)

- `futures_metrics_5m.parquet`: 662,899 rows, 2020-09-01..2026-12-22, no missing
  day, no off-grid stamp, duplicates already removed; `ts` is the snapshot time
  (verified against recorded OI history at zero shift). Toptrader ratios are
  null for most of 2022-01..2022-12 (~86k rows), so P4 has no signal then and
  needs time to recover 80% of the 180-day sample. OI is 0 in 356 rows (299 in
  2024-07), treated as missing as specified.
- `premium_index_1h.parquet` (6 gaps) and `spot_klines_1h.parquet` (15 gaps)
  cover 2020-01-01..2026-12-22. Premium is reported in coverage only; no idea
  uses it. P5 a missing spot hour or perp minute makes the 24h feature missing.
- Perp 1m klines live read-only under `D:/RTB-Flow/data/btcusdt/klines_1m`
  (recent) plus `D:/RTB-Flow/results/research_data/btcusdt/klines_1m` (older,
  fills missing slots). Spot 1m prehistory 2017-08-17..2019-12-31 lives under
  `D:/RTB-Flow/results/research_data/btcusdt/spot_klines_1m_grid`.

## CLI

Exact discovery command (parent T2 run; produces artifacts only, no real run
was performed by T1):

```bash
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B \
  scripts/research/positioning_study.py \
  --stage discovery \
  --data-dir D:/RTB-Flow/data \
  --extra-klines-dir D:/RTB-Flow/results/research_data/btcusdt/klines_1m \
  --metrics-file D:/RTB-Flow/results/research_data/btcusdt/futures_metrics_5m.parquet \
  --funding-file D:/RTB-Flow/results/research_data/btcusdt/funding_rates_2020_2026.json \
  --premium-file D:/RTB-Flow/results/research_data/btcusdt/premium_index_1h.parquet \
  --spot-1h-file D:/RTB-Flow/results/research_data/btcusdt/spot_klines_1h.parquet \
  --spot-prehistory-dir D:/RTB-Flow/results/research_data/btcusdt/spot_klines_1m_grid \
  --output D:/RTB-Flow/results/positioning_study/btc_positioning_discovery_v1 \
  --low-priority
```

Confirmation uses the same inputs with `--stage confirmation --discovery-dir
D:/RTB-Flow/results/positioning_study/btc_positioning_discovery_v1 --output
<new dir>` and runs only discovery survivors; it refuses exit 2 if discovery
has no survivor or any config/code/input fingerprint differs.

All listed input flags are required and read-only. Optional flags:
`--low-priority`, `--bootstrap-draws` (default 10000), `--timing-null-draws`
(default 10000), `--seed` (12345), `--min-free-ram-gb` (0.5), `--max-rss-gb`
(2.5). Exit codes: `0` artifacts written; `2` invalid input/IO/refusal with
empty stdout and no output directory; `3` memory abort.

## Artifacts (deterministic, atomically published)

- `SUMMARY.md`: gate table FIRST, plain wording, disclosure that confirmation
  is not pristine, statistics/timing-null/MDE table, P6 detail, neighbours,
  coverage/input notes, determinism.
- `gates.json`: stage, fingerprints, config, per-idea stats/timing/bootstrap/
  neighbours/gates/label/survivor (discovery) or verdicts/Holm details
  (confirmation), survivors/confirmed.
- `trades.csv`: admitted P1–P5 trade rows (including censored/unavailable
  statuses, filled entry/exit prices for scored rows, gross/funding/net at
  11/13/20 bps) and P6 realized daily rows (filled entry/exit open prices,
  exposure, returns, net, timing excess).
- `per_year.csv`: per-idea yearly stats (P1–P5 UTC entry year; P6 decision
  day year) including `net_11bps_mean_bps` and `net_20bps_mean_bps`, and
  annualized/Sharpe/drawdown/time-in-market/turnover for P6.
- `neighbours.csv`: four stability neighbours per idea with scored count,
  net mean / timing excess, positive flag.
- `null.csv`: timing-null distribution summary, p-value, MDE from null spread,
  and bootstrap CI/p per idea.
- `coverage.csv`: monthly feature availability / threshold readiness / signals
  / scored trades per evaluated idea, plus `spot_klines_1h` and
  `premium_index_1h` input coverage rows (premium coverage-only).

## Implementation and safety

- Package: `backend_nautilus/analysis/positioning_study/` (`models.py`,
  `inputs.py`, `engine.py`, `report.py`, `cli.py`); script:
  `scripts/research/positioning_study.py`; tests:
  `backend_nautilus/tests/analysis/test_positioning_study.py`.
- Reuses read-only imports from `compression_study` / `setup_lab` (adapter and
  outcome helpers) and `edge_scan.safety` (MemoryGuard / low priority); no
  edits to reused packages, no hashed Cribado cache surface edits.
- Bounded streaming: one 1m UTC day at a time, compact pending events and
  precomputed per-decision outcome arrays so timing nulls are cheap; target
  process RSS <2.5 GB floor/default.
- T1 tests are synthetic-only; no real historical outcome was computed or
  inspected. Real discovery/confirmation runs belong to parent T2 (results
  gitignored; commits pending).


## Result (T2 real runs, commit `82f4f88b`)

Artifacts (read from the SUMMARY files; no rerun after the reporting fixes):

- `D:/RTB-Flow/results/positioning_study/btc_positioning_discovery_v1/SUMMARY.md`
- `D:/RTB-Flow/results/positioning_study/btc_positioning_confirmation_v1/SUMMARY.md`

**Run provenance.** Both runs used commit `82f4f88b`. The reporting fixes in
L5 came afterwards: they fill `trades.csv` entry/exit prices, add the
`per_year.csv` 11/20 bps columns, and make confirmation recompute survivors
from stored gate statuses/booleans. They change no spec, gate, parameter or
statistic; they do change the code fingerprint recorded for future runs.

### Discovery (2021-03-01..2023-12-31)

Survivors: **P1 and P4**.

| Idea | Scored | Net mean bps | Timing-null p | Neighbours positive | Gates a/b/c/d | Outcome |
|---|---:|---:|---:|---:|---|---|
| P1 funding_neg_long | 193 | +18.56 | 0.09099 | 3/4 | PASS/PASS/PASS/PASS | SURVIVOR |
| P4 smart_vs_crowd | 245 | +49.17 | 0.0007999 | 4/4 | PASS/PASS/PASS/PASS | SURVIVOR |
| P2 oi_flush_long | 72 | -26.82 | 0.6577 | 1/4 | FAIL/FAIL/FAIL/FAIL | NOT SURVIVOR |
| P3 oi_backed_momentum | 223 | +10.57 | 0.1467 | 1/4 | PASS/PASS/FAIL/FAIL | NOT SURVIVOR |
| P5 spot_led_flow | 372 | +3.97 | 0.1568 | 0/4 | PASS/PASS/FAIL/FAIL | NOT SURVIVOR |
| P6 trend_ensemble | 1035 days | +0.58 bps/day | 0.4447 | 3/4 | PASS/PASS/FAIL/PASS | NOT SURVIVOR |

Discovery minimum detectable effects from the timing-null spread: P1 54.61
bps, P4 53.66 bps (MDE formula in S11).

### Confirmation (2024-01-01..2026-12-20; only P1 and P4 evaluated)

**Confirmed: none. Both survivors are NOT CONFIRMED (gates c and d).**

| Idea | Scored | Net mean bps | Gate c (Holm timing p / bootstrap p) | Gate d trimmed mean bps | Verdict |
|---|---:|---:|---|---:|---|
| P1 funding_neg_long | 191 | +11.33 | FAIL (p=0.07529, boot=0.2176) | FAIL (-18.03) | NOT CONFIRMED |
| P4 smart_vs_crowd | 361 | +6.18 | FAIL (p=0.08529, boot=0.3228) | FAIL (-31.94) | NOT CONFIRMED |

Both passed gates a (scored floor), b (net mean > 0) and e (neighbours 4/4);
both failed Holm-corrected gate c and top-5%-removed gate d. Confirmation
minimum detectable effects: P1 40.23 bps, P4 35.25 bps. P2, P3, P5 and P6
confirmation outcomes were never computed (not survivors).

**Independent check.** Blind independent recomputation matched all trades and
all discovery/confirmation gates in both stages. Ratio and OI timestamps match
the live API at zero shift.

**Caveats.** About 73% of P4's discovery profit came from May-July 2021. The
minimum detectable effect is 35-40 bps, so this is a failure to confirm, not
proof that there is no edge. P2, P3, P5 and P6 were not confirmed. Do not
retune on this data.
