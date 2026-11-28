# Cache build source dependencies (PR0)

Which raw data a Nautilus Cribado cache build reads, and whether that data is part of any identity
used to reuse a cache day or a checkpoint. Inspected at branch `perf/cache-builder-hardening`
(code_hash `ccbd18b643bcba36`). Read-only analysis; no code was changed for this document.

## Identity today

| Identity | What it binds | Data content? |
|---|---|---|
| `CacheKey` (`backend_nautilus/backtest/cache.py`) | date, symbol, `code_hash`, `actor_plan_hash`, execution mode, `engine_order_hash` | No |
| `code_hash` (`_compute_hash_for_backend_nautilus`) | selected indicator/builder source files | No (code only) |
| Checkpoint `_input_fingerprint` (`scripts/build_cache_nautilus.py:627-643`) | `relpath:size:mtime_ns` of the aggTrades parquets already replayed in the chunk | Partial: aggTrades only, metadata not bytes |

No auxiliary feed (klines, OI, funding, liquidations, net positions) enters any identity. A corrected
auxiliary file leaves every cached day and checkpoint looking valid.

## Feeds read during a build

| Feed | Reader (path:line) | Window read | In an identity? |
|---|---|---|---|
| aggTrades `data/<sym>/aggTrades/<day>.parquet` | `scripts/build_cache_nautilus.py:994` (`pd.read_parquet`), replayed via `replay_one_day`; also seed reads in `indicators/general/general_accumulators_actor.py:236-244` (`_load_aggtrade_counts`) | the replayed days, **plus up to 138 days before replay start** for accumulator seeding (opt-in imbalance warmup also reads pre-start trades) | checkpoint only, size+mtime, and only for replayed chunk days — the 138-day seed window is not fingerprinted |
| klines_1m `data/<sym>/klines_1m/<day>.parquet` | `backend_nautilus/data/klines.py:112-115` (helper), called by seed actors e.g. `indicators/general/vwap_multiperiod_actor.py:58-60,132` | historical seed lookback per actor (e.g. 365 daily bars for multi-period VWAP, `vwap_multiperiod_actor.py:18-19`), aggregated to 1h/1D | no |
| klines 1D aggregation | `backend_nautilus/data/klines_1d.py`, `vwap_actor.py:42` | historical seed | no |
| oi_history `data/<sym>/oi_history/<day>.parquet` | `backend_nautilus/data/oi_lookup.py:109-112` | all available history loaded into a lookup | no |
| net_positions `data/<sym>/net_positions/*.parquet` | `indicators/general/net_positions_actor.py:168-204` (wired at `backtest/engine_runner.py:1110`) | every file in the directory loaded once in `__init__`, filtered to `ts >= replay_start_ms` | no |
| liquidations `data/<sym>/liquidations/*.parquet` | `indicators/orderflow/liquidations_actor.py:148` (`_load_recorded_events`), wired at `backtest/engine_runner.py:1280` | available date range loaded once, events filtered at `replay_start_ms` | no |
| funding | `FundingActor` (`indicators/general/funding_actor.py`) needs externally injected mark events (`seed_mark_events`), which the cache builder does not call; `backtest/funding_rates.py` is the settlement table used by backtest funding accrual, not by this actor | **not consumed by the cache build** | n/a |

## Observed I/O (baseline run 2026-02-02..06, master code)

- 3,193 `pandas.read_parquet` calls for a 5-day build, 12.5 s total. Five are aggTrades days; the rest
  are most likely kline seed loads repeated per actor (`klines.py:112-115` iterates per-day files).
  Attribution per call site was not measured. Cheap in time today, but it means a single corrected
  kline file silently feeds every actor's seed.

## Conservative invalidation note

Because klines, OI and net positions are read with multi-day or whole-history windows, a change to
one auxiliary file can affect every later cached day whose seed window covers it, not only the day it
names. Until auxiliary data enters an identity, the safe rule is: a corrected auxiliary file invalidates
all cached days from its date to the end of the cached range. PR1/PR1b source manifests make such
changes detectable (`--profile cache_build`) but do not yet gate cache reuse.

## Open items

- Attribute the 3,193 parquet reads per call site (profile `klines.py` loaders).
- Bind a source dataset manifest root into the checkpoint/cache identity (spec section 5.2) in a
  versioned, opt-in way.
