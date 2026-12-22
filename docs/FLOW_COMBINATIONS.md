# Flow Combinations — catalog combination research screen

**Research-only.** `scripts/research/flow_combinations.py` screens predeclared,
role-distinct indicator combinations for incremental forward-return information
using existing Nautilus Cribado 5m observations read-only plus exact 1m klines.
It **never feeds the Signal Engine or bots**, never builds or modifies the
Cribado cache, never reads Cribado strategy PnL, and **its output is research
evidence only, not strategy approval, promotion evidence or simulated PnL**.
Fresh Replay Nautilus remains the only validation path; no live or promoted
YAML is produced here.

T1 ships the frozen protocol, additive implementation, deterministic tests and
this doc. T2 runs the frozen study on confirmed real data/identity and reports
results. The owner request and full specs live in
`odd/tasks/btc-flow-combinations.md` (S1–S8).

## Mechanism-first hypotheses

Two predeclared, opposing priors justify mechanism roles only — never forward
profitability:

- **Impact failure / fade** — Silantyev 2019:
  <https://ideas.repec.org/a/spr/digfin/v1y2019i1d10.1007_s42521-019-00007-w.html>.
  Large aggressive flow with weak or opposite price response is absorbed and
  tends to fade; structural context via value/position.
- **Efficient impact / continuation** — Cont et al.:
  <https://arxiv.org/abs/1011.6402>. Strong flow with compatible price
  displacement tends to continue; regime context from trend flow.

## Preset and mechanism corrections (logged before forward outcomes)

Corrections after independent verification, applied before any real forward
outcome was inspected:

1. **Closed target price is derived from exact 1m Parquet.** Registry
   `ohlcv_{15m,1h}_open/close` publish intrabar, so at `T+5` they can hold the
   next bar's partial open/close. The target label bar `[T-TF, T)` open/close
   is now aggregated strictly from exact UTC 1m bars (no missing minutes); the
   same method is used for 5m. Registry OHLC keys are not used for signal direction.
2. **Fade context is no longer a developing-profile categorical key.** The
   intrabar `value_area_state_4h` was removed. Fade context now compares the
   closed target bar close with the **last fully completed UTC-aligned 4h bar
   VWAP**, computed from exact 1m bars over
   `[floor(T/4h)-4h, floor(T/4h))`:
   `sum(((high+low+close)/3) * volume) / sum(volume)`, with strict 240-minute
   completeness and `sum(volume) > 0`; missing minutes or zero volume are
   unknown, never filled. Fade SHORT requires target close above that VWAP;
   fade LONG requires target close below it. This removes all categorical
   dependence from the runner.
3. **Continuation context interpretation corrected.** `delta_accum_zscore_4h`
   is a closed-bar standardized measure relative to its trailing history, not
   the sign of net accumulated flow. It is interpreted only as above/at the
   trailing flow baseline (`>= 0` LONG) or below (`<= 0` SHORT). At a 4h
   boundary `B`, decision waits for snapshot `B+5m` where the closed 4h value is
   verified available; unavailable keys are not carried forward.
4. **One admitted base cohort; nested filters.** Each mechanism/TF/side/horizon/
   window selects one chronological de-overlapped `base_price` cohort. The flow
   and context filters are evaluated on the same admitted opportunities so
   counts truly nest. Missing filter indicators are counted as `missing_indicator`
   (unknown), never as rejections; kept/rejected gross means and their simple
   observational difference are reported without paired inference.
5. **Old benchmark semantics corrected.** The old benchmark is **120 design
   active UTC days / 90 holdout active UTC days**, separate from the current
   evidence trade floors (`60` design trades / `30` holdout trades). Evidence
   floors never imply edge and qualification remains diagnostic only.
6. **Explicit invalid extra klines root fails closed.** A non-existent or
   non-directory `--extra-klines-dir` exits 2 with no reports; a valid directory
   with a missing day keeps its existing missing-minute fail-closed behavior.

## Frozen preset and exact catalog key map

Constants are immutable (`ProtocolPreset`/`PRESET`) and predeclared before any
outcome is observed; T1/T2 do not tune thresholds, keys, horizons or splits.

- Decision timeframes: `5`, `15`, `60` minutes (catalog tokens `5m`, `15m`, `1h`).
- Fixed horizons: `15`, `30`, `60` minutes, identical everywhere.
- Flow threshold: `±0.25` normalized signed flow.
- Continuation displacement: `±0.5` ATR; fade weak-response limit: `0.0` ATR.
- Evidence floors: design `60` trades, holdout `30` trades, with active UTC days
  reported. Old benchmark: `120` design active UTC days / `90` holdout active
  UTC days, reported separately and never required to pass.
- Cost reference: `13` bps default (`--cost-bps`), diagnostic subtraction only,
  never simulated PnL or qualification evidence.

Required exact numeric catalog keys:

| Role | Keys / exact computation |
|---|---|
| 5m closed target price | exact UTC 1m OHLC aggregation over `[T-5m, T)`, no missing minutes |
| 5m volatility / flow | `atr_5m`, `delta_buy_volume_5m`, `delta_sell_volume_5m` |
| 15m closed target price | exact UTC 1m OHLC aggregation over `[T-15m, T)`, no missing minutes |
| 15m volatility / flow | `atr_15m`, `delta_buy_volume_15m`, `delta_sell_volume_15m` |
| 1h closed target price | exact UTC 1m OHLC aggregation over `[T-60m, T)`, no missing minutes |
| 1h volatility / flow | `atr_1h`, `delta_buy_volume_1h`, `delta_sell_volume_1h` |
| Fade structural context | completed 4h UTC-aligned VWAP from exact 1m bars (formula above) |
| Continuation regime context | `delta_accum_zscore_4h` (above/at vs below trailing flow baseline) |

Signed flow is `(buy - sell) / (buy + sell)` from the closed target TF delta
buy/sell volume keys; invalid or zero volume fails closed/unknown. Missing keys,
wrong key kinds or keys with no values in a requested window fail closed
(CLI exit 2). No aliases or categorical domains are guessed.

## Timing, alignment, cohort and split rules

`backend_nautilus/backtest/bar_snapshot_actor.py` documents the fixed dispatch
order `("5m", "15m", "1h", "4h", "1D")`: at a coincident boundary the 5m
snapshot is captured **before** higher-TF actors update their keys. The screen
therefore separates target label, decision and entry:

- **Target label boundary `T`** closes bar `[T-TF, T)`; its open/close come from
  exact 1m aggregation (strict completeness).
- **5m decision** uses snapshot `T` for closed `atr_5m` / delta volume.
- **15m/60m decision** uses the first later 5m snapshot `T+5m` for closed
  `atr_*` / delta volume, because snapshot `T` is PRE-boundary for higher TFs.
- **Continuation at a 4h boundary `B`** waits until snapshot `B+5m` where the
  closed 4h z-score is verified available. The recorded decision/entry delay is
  the actual difference between entry/decision timestamp and target boundary `T`.
- **Entry** is the exact 1m open at the decision snapshot timestamp (never the
  signal close). Exact UTC minute grid is required; missing entry minute,
  missing forward path minute, invalid klines schema, or absent coverage fails
  closed with no forward fill.
- **De-overlap** selects one chronological `base_price` cohort per mechanism/TF/
  side/horizon/window. Flow and context filters evaluated on that cohort cannot
  re-anchor or admit earlier/overlapping signals.
- **Strict split**: design and holdout are chronological and non-overlapping
  (`design_to < holdout_from`); forward paths extending past their own window
  end are inadmissible.

## Inputs and host safety

- Cache is read **read-only** through `CacheStorage`/`load_strict` via the
  existing streamed compact loader `stream_compact_bars` from
  `backend_nautilus.analysis.edge_scan.source`. Cache identity is resolved with
  `resolve_nautilus_cache_context()` (never a hardcoded digest);
  `--native-engine` sets `RTB_NATIVE_ENGINE` before resolution, or the current
  environment is honored. Missing/stale/dead cache days fail closed (exit 2).
- 1m klines are read from `--data-dir/<symbol>/klines_1m/YYYY-MM-DD.parquet`;
  `--extra-klines-dir` must be an existing directory and fills only missing
  primary minute slots. Invalid/non-directory explicit extra roots exit 2 before
  reports; missing day files inside a valid directory remain missing minutes.
  No input files or directories are created or modified.
- Shared `MemoryGuard` and optional `--low-priority` are reused from
  `backend_nautilus.analysis.edge_scan.safety`. Memory breaches exit 3 before
  publishing staged outputs; `--out` is written atomically per file.

## CLI

```bash
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B \
  scripts/research/flow_combinations.py \
  --design-from 2026-01-01 --design-to 2026-06-30 \
  --holdout-from 2026-07-01 --holdout-to 2026-12-12 \
  --cache-dir D:/RTB-Flow/data/nautilus_indicator_cache/btcusdt_precise \
  --data-dir D:/RTB-Flow/data \
  --extra-klines-dir D:/RTB-Flow/data/btcusdt/klines_1m \
  --native-engine 'absorption,aggressive,bar_stats,changepoint,cvd,delta,extras,flow_confluence,flow_ema,footprint,funding,general_accumulators,imbalance,level_rejection,liquidation,net_positions,ohlcv,oi_signals,oi_tracker,price_levels,sweep,technical,trapped,velocity,volume_profile,vwap,vwap_multiperiod' \
  --out results/flow_combinations/run1 --low-priority
```

`--help` documents all flags. `--out` defaults to
`results/flow_combinations/<UTC timestamp>/`. Exit codes: `0` report written,
`2` invalid arguments/coverage/missing key/invalid extra root/IO error, `3`
memory abort.

## OI-conditioning extension (T3, S10)

The research-only companion CLI `scripts/research/flow_oi_conditioning.py` adds
an OI conditioning view **inside the same nonoverlapping admitted price+flow
cohort** (same price+delta trigger, mechanisms, timeframes, sides, horizons,
split, cost reference and floors). It does not select new events, re-admit
overlaps or shift entry times/outcomes: it only partitions the already admitted
`plus_flow` events and reuses the existing gross outcome/statistics computation.
The original `scripts/research/flow_combinations.py` CLI remains unchanged by
default and its output bytes/help are preserved.

- Input: read-only raw Parquet under
  `--data-dir/<symbol>/oi_history/YYYY-MM-DD.parquet`, using the exact columns
  `timestamp` and `sum_open_interest` (BTC contracts/base asset amount, **not**
  the USD notional `sum_open_interest_value`). No silent fallback to cache OI
  keys is allowed.
- Strict provider/guards: same config, cache, klines, coverage and memory guard
  path as the base screen. Malformed OI schema (missing columns/wrong type),
  non-5m-grid/out-of-day/null timestamps or duplicate timestamps fail closed
  (exit `2`, no outputs). Missing daily files/slots and nonpositive/nonfinite OI
  observations are unavailable (`unknown`), never zero and never forward-filled.
- Prior padding: enough prior UTC days are loaded for the maximum decision TF
  plus one 5m slot (`65` minutes -> 1 prior day if available). Missing prior
  days remain unknown.
- Measure: for each target boundary `T` and trigger timeframe `TF`,
  `OI(T-5m) - OI(T-5m-TF)` at exact UTC 5m endpoints, strictly prior to target
  close (publication latency is assumed conservatively, not measured). Values
  classify into `rising`, `falling`, `unchanged`, `unknown`; unavailable
  observations never count as flat or zero.
- Output (`rows.csv`/`SUMMARY.md`): each stratum count, UTC entry days, gross
  return/excursion, fixed cost diagnostic (default `13` bps), row CI reuse when
  available, holdout/coverage metadata, separate `60`/`30` trade floors and
  `120`/`90` active-day benchmark, plus explicit observational comparison to the
  full matched price+flow cohort and `cohort_unknown_n`. Strata partition the
  full cohort exactly; no statistical difference between strata is claimed.

Exact real T4 command (shown only; not run by this implementation):

```bash
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B \
  scripts/research/flow_oi_conditioning.py \
  --design-from 2026-01-01 --design-to 2026-06-30 \
  --holdout-from 2026-07-01 --holdout-to 2026-12-12 \
  --cache-dir D:/RTB-Flow/data/nautilus_indicator_cache/btcusdt_precise \
  --data-dir D:/RTB-Flow/data \
  --extra-klines-dir D:/RTB-Flow/data/btcusdt/klines_1m \
  --native-engine 'absorption,aggressive,bar_stats,changepoint,cvd,delta,extras,flow_confluence,flow_ema,footprint,funding,general_accumulators,imbalance,level_rejection,liquidation,net_positions,ohlcv,oi_signals,oi_tracker,price_levels,sweep,technical,trapped,velocity,volume_profile,vwap,vwap_multiperiod' \
  --out results/flow_oi_conditioning/btc_2026_frozen_v1 --low-priority
```

## Outputs and reporting

`rows.csv` has one row per mechanism × layer × decision TF × side × horizon ×
window and includes: `raw_events`, `n_trades`, `unique_event_days`,
`min_trades_required`, `prev_stage_n`, `prev_stage_mean_gross_bps`,
`rejected_n`, `rejected_mean_gross_bps`, `missing_indicator_n`,
`missing_indicator_mean_gross_bps`, `kept_minus_rejected_gross_bps`,
`mean_gross_bps`, `mean_mfe_bps`, `mean_mae_bps`, `cost_bps`,
`mean_cost_diagnostic_net_bps`, `ci_low_bps`, `ci_high_bps`, `uncertainty`,
`decision_delay_mean_minutes`, `decision_delay_max_minutes`,
`entry_delay_mean_minutes`, `skipped_overlap`, `skipped_split_straddle`,
`skipped_missing_entry`, `skipped_missing_path`, `evidence_floor_met`,
`qualified`, `diagnostic_only`, `old_benchmark_met`,
`old_benchmark_required_active_days`.

`SUMMARY.md` records resolved code hash/identity, windows and cache coverage,
preset constants, exact key map, key/snapshot/target-bar/klines coverage,
nested counts, and admitted diagnostic rows. Uncertainty is a deterministic
day-block bootstrap 95% interval over active UTC entry days for the kept row
mean, or an explicit `no_inference_*` label for empty/single-day samples.
`kept_minus_rejected_gross_bps` is an observational mean difference only (no
paired inferential CI). **Even a qualified positive row is diagnostic only;
underpowered rows can never become a pass, and a trade-count floor implies no
edge.** The old `120` design active UTC days / `90` holdout active UTC days
benchmark is reported separately.

## Scope and limitations

- Uses Cribado registry observations only as historical indicator context; no
  Cribado PnL/WR is read or used, and no cache hash surface is touched.
- Gross return/excursion only (`1m` open/high/low/close); cost is a fixed
  diagnostic reference, not simulated execution/PnL.
- Registry values are screening approximations; high-TF cold-start masks and
  missing key/data/timeframe coverage are reported and fail closed.
- Results are research evidence only and never approve, promote or arm a
  strategy; finalists still require a fresh Replay Nautilus.
- No separate executable policy or second exit grid is added here; if a later
  task requires executable policy it must be predeclared separately.
