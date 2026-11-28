# Cache builder baseline (PR0)

Measured with `scripts/profile_cache_build.py` (pass-through stage timers, no change to the build
path). One sample per configuration: medians and p95 are **not established**. Instrumentation overhead
was not measured separately.

## Setup

| Item | Value |
|---|---|
| Window | 2026-02-02 .. 2026-02-06 (5 UTC days; includes 3 of the 5 largest aggTrades files — 02-05 170.5 MB, 02-06 136.1 MB, 02-02 88.8 MB — but is not the five largest days) |
| Source | `C:/Users/Administrator/Desktop/RTB-Flow-v1.0/data` (read-only), 30,455,977 aggTrades ticks, 546,663,096 bytes |
| Builder args | `--workers 1`, defaults otherwise (chunk 30 d, warmup-days 60, warmup-before-from 0 → one cold chunk) |
| Output | fresh `%TEMP%/rtb_pr0_*` directory per run; no existing cache touched |
| Host | Windows, 20 logical CPUs, 63.8 GiB RAM; Python venv-nautilus: nautilus_trader 1.227.0, pandas 2.3.3, pyarrow 24.0.0, numpy 2.5.1 |
| Before | pristine `git archive 520d3473` (origin/master code), code_hash `ed244264f188eb38` |
| After | pristine `git archive 43639cb6` (master + phase5 e3ee722c + this branch), code_hash `ccbd18b643bcba36`. Besides phase5's indicator changes, this tree also contains PR2 (`cache.py` skip guard) and the source-manifest module; the skip guard measured ~0 s and the manifest module is not on the build path, so the delta is attributed to phase5 by elimination, not by an isolated A/B. Both reports record `git_head: null` (archives are not repos); `code_hash` identifies the measured tree. |
| actor_plan_hash / engine_order_hash | `5f49419e79e1b9be` / `c81528e3ae0e0978` (both runs) |

Auxiliary feed coverage for the window (source-manifest smoke): klines_1m and funding present;
**oi_history, liquidations and net_positions absent** for all five days. OI actors logged
`no OI data ... NOT fabricating 0.0`. The window therefore exercises the heaviest tick load, not the
full auxiliary feature set.

## Results

| Metric | Before (master) | After (phase5) | Change |
|---|---|---|---|
| Wall time (builder `main()`) | 15,111.1 s | 11,302.5 s | **−25.2 %** |
| Ticks/s | 2,015 | 2,695 | +33.7 % |
| Engine + actors (derived) | 14,965.7 s (99.0 %) | 11,178.9 s (98.9 %) | −25.3 % |
| `trade_ticks_from_df` | 107.0 s | 85.0 s | |
| Cache save (pickle+gzip+atomic write) | 23.3 s | 21.8 s | |
| `read_parquet` (3,193 calls) | 12.5 s | 31.2 s | |
| `DataFrame.sort_values` (33 calls) | 16.9 s | 8.9 s | |
| `bars_from_df` | 6.7 s | 5.2 s | |
| Checkpoint capture+write (4) | 3.3 s | 3.1 s | |
| Skip guard | ~0 s | ~0 s | |
| Peak working set | 5.11 GB (4.76 GiB) | 5.09 GB (4.74 GiB) | |
| Bytes written (final dir footprint incl. `_checkpoints` and report) | 184,207,090 | 184,207,123 | |
| Bytes read (window aggTrades parquet sizes only; excludes seed/aux reads) | 546,663,096 | 546,663,096 | |

Engine time is a **derived residual** (`replay_one_day − trade_ticks − bars`): `BacktestEngine` is an
immutable Cython class, so `add_data`, `sort_data`, `run` and `clear_data` are not timed individually.
It is **not exclusive time**: kline seed loads inside `engine.run` (instrumented `read_parquet` and
`sort_values`) are counted both in the residual and in their own rows, so the rows sum to more than
wall time (at least 24.3 s of overlap before, 31.7 s after).
Non-engine stages vary run to run (e.g. `read_parquet` 12.5 s vs 31.2 s with identical call counts),
which is consistent with OS page-cache and host-load noise; a single sample cannot separate them.

## Output equivalence

All 5 × 288 snapshots of the two runs were compared value by value (NaN-aware, containers deep) with an
ad-hoc script that unpickled both temp caches; the script is not committed and its result is not in the
raw reports, so this claim is reproducible only by repeating that procedure:
**0 differing snapshots**. The phase5 indicator changes produced identical cache content on this window
with a cold chunk (warmup-before-from 0). This does not cover the production 60-day warmup prefix.

## Three largest wall-time costs

1. **Engine + 27 actors per tick (~99 %).** The only lever that moves the total. Phase5 cut it by ~25 %.
2. **Warmup overlap between chunks (not measured here).** A one-chunk build has none; multi-chunk builds
   replay warmup per chunk (spec H03). Needs the chunk-size experiment (PR3).
3. **Tick conversion (`trade_ticks_from_df`, ~0.7 %).** Everything else in the I/O and conversion path is
   below 0.3 % each.

## What this refutes or reprioritizes

- H04 (Parquet → pandas → TradeTick/bars as a bottleneck): **refuted** for this workload; the whole
  conversion/I/O path (ticks, bars, parquet, sort, save, checkpoint) is about 1.1 % before and 1.4 % after.
- H05/PR2 (skip-guard triple read): correct and merged as a hardening, but it does not affect build
  time; it helps runs that preflight many already-built days.
- 3,193 `read_parquet` calls for 5 days are mostly kline seed loads (see
  `CACHE_SOURCE_DEPENDENCIES.md`); cheap today, unattributed per call site.

## Caveats

- Single sample per configuration; no repetition, no cold/warm disk split.
- The window lacks OI, liquidations and net positions, so actors depending on them do less work than
  on a fully covered window.
- Rebuild-time extrapolation to 299 days from these five heavy days is not established.
- The scheduled 03:00 full Nautilus suite did not run during these measurements (last suite log
  is from 2026-09-04). Its guard now also recognizes the profiler command line.

## Reproduce

```
git archive <commit> | tar -x -C <src>; cp scripts/profile_cache_build.py <src>/scripts/
cd <src> && <repo>/.venv-nautilus/Scripts/python.exe -B scripts/profile_cache_build.py \
  --from 2026-02-02 --to 2026-02-06 --data-dir <data> \
  --out-dir <repo>/results/cache_builder_perf/pr0 --run-id <id> --source-root <src> --source-commit <commit>
```
New reports include `replayed_ticks`, throughput based on those rows, `process_cpu_ns`, and explicit byte footprint scopes. Timings are inclusive; engine time remains a derived, non-exclusive residual. `--source-commit` identifies archive sources without Git metadata.

Raw reports: `results/cache_builder_perf/pr0/{baseline,phase5}_20260202_06/baseline.json` (gitignored).
