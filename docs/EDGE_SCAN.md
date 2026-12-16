# Edge Scan — conditional forward returns of order-flow registry keys

**Research-only.** `scripts/research/edge_scan.py` measures, from existing data,
which single registry-key conditions at 5m bar close have forward returns better
than chance and net of round-trip cost, before asking the LLM Generator for
strategies. It **never feeds the Signal Engine or bots**, never builds or
modifies the Cribado cache, and **its output is research evidence, not strategy
approval or promotion evidence** (finalists still require a fresh Replay
Nautilus).

It complements the [Setup Probability Engine](SETUP_PROBABILITY_ENGINE.md):
SPE studies A–I are daily-session structural studies and cannot condition on
generator/YAML registry keys; edge scan consumes the Cribado cache 5m registry
snapshots directly. For predeclared intraday price and positioning events with
next-minute entry, stop/target execution and design-frozen holdout evaluation,
see [Setup Lab](SETUP_LAB.md). Unlike Edge Scan, Setup Lab never accesses Cribado.

## CLI

```bash
.venv-nautilus/Scripts/python.exe scripts/research/edge_scan.py \
  --design-from 2026-08-26 --design-to 2026-10-26 \
  --holdout-from 2026-10-27 --holdout-to 2026-11-10 \
  --horizons 3,6,12 --cost-bps 13 --min-n 60 \
  --native-engine 'absorption,aggressive,bar_stats,changepoint,cvd,delta,extras,flow_confluence,flow_ema,footprint,funding,general_accumulators,imbalance,level_rejection,liquidation,net_positions,ohlcv,oi_signals,oi_tracker,price_levels,sweep,technical,trapped,velocity,volume_profile,vwap,vwap_multiperiod' \
  --out results/edge_scan/run1
```

`--help` documents every flag. The cache is read read-only through the existing
`CacheStorage.load()` helper (`backend_nautilus/backtest/cache.py`) using
`resolve_nautilus_cache_context()` (the same identity Lab uses). `--native-engine`
sets `RTB_NATIVE_ENGINE` before resolving the identity; if omitted, the current
`RTB_NATIVE_ENGINE` environment is honored. The resolved `code_hash` and covered
dates are printed and written to `SUMMARY.md`. If any requested design or
holdout date has no valid coverage, the CLI refuses with **exit 2** and a clear
message (it never creates or rebuilds the cache directory).

## Method

- **Conditions** are built only on the design window and frozen for holdout:
  - numeric keys: design-window quantile thresholds `<= q10`, `<= q20`,
    `>= q80`, `>= q90`;
  - boolean/categorical keys: `== value` per value with design count `>= --min-n`;
  - excluded: `oi_*`, `liq_*`, `net_*` (net positions), constant keys,
    container-valued keys, and keys missing on >50% of design bars.
- **Outcome**: entry at the close of the signal bar, exit at the close `H` 5m
  bars later (`--horizons`, default 3/6/12 = 15m/30m/60m), LONG and SHORT
  readings. Gross bps; net = gross − cost (`--cost-bps`, default 13 bps round
  trip); MFE/MAE over the horizon from bar high/low.
- **De-overlap**: after a signal, the next signal for the same condition counts
  only after `H` bars.
- **Stats** per condition × horizon × side: N, mean gross/net bps, hit rate of
  `net > 0` with 95% Wilson CI, 95% CI of the mean via deterministic day-block
  bootstrap (`--seed`, default 12345), and lift vs the unconditional baseline
  (all bars, same horizon/side/window). Design p-values use a two-sided normal
  approximation with the block-bootstrap standard error; Benjamini–Hochberg FDR
  is applied across the whole tested design family at `--bh-q` (default 0.05).
- **Survivor** (S6): design BH-significant with mean net > 0 and bootstrap CI
  lower bound > 0, AND holdout N >= `min_n / 2` with mean net > 0 and the same
  sign of lift. Survivors are ranked by holdout mean net bps; nothing is ranked
  by Cribado strategy PnL.
- **Outputs** under `--out` (default `results/edge_scan/<UTC timestamp>/`):
  `conditions.csv` (all tested rows, byte-identical for identical inputs) and
  `SUMMARY.md` (survivors, family size, BH threshold, windows, code_hash,
  coverage).

## Condition combinations

`--pairs-top-k K` selects the top K single conditions by design lift for each
side, horizon and regime and evaluates distinct-key AND pairs. `--triples-top-k K`
does the same for triples. Selection and combination design outcomes are censored
at the end of the design window, so holdout prices cannot affect selection;
the corresponding combination design baseline uses the same boundary. The full BH family
includes singles and eligible combinations. `--max-pairs` defaults to 20000 and
refuses larger selected pair families before evaluating combinations. The CSV
adds `arity`, `key2`, `op2`, `threshold2`, `key3`, `op3`, `threshold3` when
combinations are requested; without those options the existing format is unchanged.

## Host safety

`--low-priority` requests below-normal CPU priority using psutil; if unavailable,
the CLI warns and continues without changing priority. `--min-free-ram-gb`
(default 15 GiB) limits host pressure; `--max-rss-gb` (default 5 GiB) caps the
scan process's own resident memory. A monitor samples both every 250 ms and
latches a breach even if memory subsequently recovers. Loading, evaluation and
CSV writing check the guard at work boundaries. Breaches exit 3 and remove
staged files without replacing existing outputs. The two final renames are not
a single filesystem transaction. psutil is required for memory monitoring; an
unavailable monitor causes exit 3. This is a sampled limit, not a reservation or
an OS-enforced cap: a single allocation can overshoot before the next check.

## Regime split (optional)

- `--regime trend` classifies every 5m bar **causally** (only closes up to that
  bar's close) by its trailing return over `--regime-lookback-days` (default 3
  days): `close[i] / close[i - lookback] - 1`. Bars without an exact lookback
  bar get regime `NONE` and are excluded from regime rows/baselines; their
  counts are reported as `regime_none_bars: design=... holdout=...` in
  `SUMMARY.md` (and stdout). Design-window terciles of that trailing return
  (33.3% / 66.7%) are computed **only on design valid bars and frozen** for
  holdout: `BULL` (>= upper tercile), `BEAR` (<= lower tercile), `RANGE`
  (middle).
- `--regime session` assigns each UTC close timestamp to ASIA [00:00,08:00),
  EUROPE [08:00,13:00), US [13:00,21:00), or LATE [21:00,24:00).
- `--regime-key <key>` is the alternative using an existing categorical or
  boolean registry key as the regime label (missing values become `NONE`);
  it is mutually exclusive with `--regime trend`.
- Every condition × horizon × side is evaluated **separately per regime**,
  with de-overlap, baselines and lift computed within the same regime and
  window. BH FDR is applied across the whole family including regimes, and the
  survivor rule requires the holdout of the **same** regime. `SUMMARY.md` adds
  per-regime bar counts, per-regime baselines and per-regime survivor counts;
  `conditions.csv` gains a `regime` column (inserted after `threshold`).
- Without `--regime`/`--regime-key`, `conditions.csv` is byte-identical to the
  pre-regime version (no `regime` column). Regime labels never change
  condition thresholds (still design-window quantiles across all design bars).

## Memory-bounded streaming and load errors

- Cache days are streamed one at a time; each day is reduced to compact
  columnar arrays (timestamps, OHLC, scalar numeric/bool/string values only),
  dropping container values and excluded families immediately. Design days are
  loaded first and define the candidate keys; holdout-only days keep only those
  keys. Raw snapshots are released after each day. Numeric values use float32
  only when the conversion is lossless; OHLC, threshold math and comparisons
  retain float64 precision.
- Regimes share the same columns and forward outcomes. Holdout events are
  retained only for the current LONG/SHORT pair, rather than across the entire
  condition family. Bootstrap indices are reused in a bounded cache by active
  day count and gathered in batches. The CSV is written row by row to staging;
  only scalar result rows and BH/ranking data remain in memory.
- For the 299-day R1 session and R2 pairs runs, a rough post-fix estimate is
  **2–4 GiB RSS per scan**, not a measurement. The ~2.9 GiB earlier 299-day
  scan is a reference for loading and existing process overhead, not a guarantee.
  The estimate assumes comparable cache density and removes the event lists
  that previously accumulated with the number of tested rows. Measure both
  runs before relying on the estimate; keep the default 5 GiB RSS guard enabled.
- Days are loaded through `CacheStorage.load_strict()`, so the real exception
  is visible. Missing/stale/dead days remain coverage gaps (exit 2 with the
  uncovered dates), but any other failure for a day (for example `MemoryError`)
  exits 2 with an explicit error naming the day and exception type
  (`MemoryError while loading YYYY-MM-DD`), never mislabeled as “corrupt” or
  “no cache coverage”. The cache itself is never modified.
- The streamed path is verified byte-identical to the in-memory path on
  synthetic fixtures (`conditions.csv` equality test).

## Forward prices and limitations

- Primary forward OHLC source is the snapshot itself (`ohlcv_5m_close`,
  `ohlcv_5m_high`, `ohlcv_5m_low`, or `ohlcv_5m_current`); real cache snapshots
  on disk carry those keys. If a snapshot lacks per-bar high/low/close, the
  scanner fills them from `data/{symbol}/klines_1m/YYYY-MM-DD.parquet`
  resampled to 5m (max high / min low / last close, exact bar-close timestamp).
  Missing klines leave the field empty (bar dropped from outcomes) — prices are
  never fabricated.
- **5m close-to-close only**: no intrabar fills, no execution simulation, no
  fees/slippage model beyond the flat `--cost-bps` round-trip subtraction.
- Registry values are **Cribado snapshot approximations** (screening context),
  not a fresh Replay Nautilus; some high-TF keys are legitimately masked during
  cold start, and depth keys are absent from the 5m cache.
- **OI excluded**: historical OI on disk starts 2026-07-25 and earlier periods
  are under-seeded; OI (`oi_*`), liquidation (`liq_*`) and net-position
  (`net_*`) families are excluded from conditions by design.
