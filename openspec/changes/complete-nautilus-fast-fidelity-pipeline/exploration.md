# Exploration: complete-nautilus-fast-fidelity-pipeline

## Status

complete_with_blockers

## Executive Summary

The current Nautilus migration direction is correct, but the product is not yet functional for long-range strategy iteration. Full non-cached `BacktestEngine` replay is a valid fidelity gate, not a practical daily search engine: recent evidence shows ~8.2s for 50k ticks after optimizations and ~755s for full-day determinism x3, which extrapolates poorly for 100+ days.

The definitive architecture must be two-lane:

1. **Validation lane**: full Nautilus `BacktestEngine` replay remains the truth source for final candidates, using full or parity-approved dependency actor plans, native order submission, `SimulatedExchange`, and Nautilus order/fill/position events.
2. **Exploration lane**: a Nautilus-computed indicator stream cache enables fast batch evaluation of many YAML strategies. Cache results are screening results until cache-vs-fresh parity gates promote them.

Current uncommitted optimization work improves startup/warmup and logging but does not solve the product problem by itself. It also exceeds the approved review budget and must be split into chained work units.

## Memory / Prior Work Reviewed

Engram and prior session summaries show:

- The legacy backend had backtest/live fidelity risks, including convention-based determinism and bugs around historical indicator seeding.
- `backend_nautilus/` is canonical for new development; `backend/` remains legacy.
- Minimal strategy-specific actor plans previously diverged in PnL and were not fidelity-equivalent.
- Dependency actor planner parity has been proven in bounded cases and must stay a hard gate.
- A canonical indicator cache exists (`backend_nautilus/backtest/cache.py`) with a strict key, but another cache path (`nautilus_cache.py` / `nautilus_cache_evaluator.py`) still exists and can drift.
- Native Nautilus fills exist as `nautilus_trade_fill`, but are still experimental and not the default production execution path.

## Current State Findings

### 1. Workspace / Review Risk

Current tracked diff is large: approximately 17 tracked files and ~1.4k insertions. It includes:

- Quiet default / verbose guard.
- Shared `klines_1m` loader cache.
- Bounded warmup metadata.
- Vectorized kline aggregation / conversion.
- CVD duplicate load removal.
- BarStats pre-rounded cache micro-optimization.
- API/UI progress reporting changes.
- Expanded tests.

This exceeds the approved 400-line review budget and is not suitable as one review unit.

### 2. Performance Optimizations

Kept / likely safe with parity tests:

- `BacktestConfig.verbose=False` and API no-`--verbose` guard.
- Shared kline cache and vectorized pure DataFrame transforms.
- Bounded warmup only when the actor receives a real `replay_start_ms` and the required lookback is proven.
- BarStats pre-rounded window cache, if covered by calculator parity/determinism tests.

Rejected / reverted according to OpenSpec and memory:

- VolumeProfile dirty-cache memoization: passed some local parity but regressed full-pipeline smoke.
- Registry publication throttling: correctness was plausible, but runtime regressed.
- Per-tick datetime allocation reduction: correct but negligible impact and too sensitive.

Open blocker:

- Encoded performance target was >=60% reduction, but evidence shows about 40% improvement for 50k ticks. This is useful, not definitive.

### 3. Canonical Path Fidelity Risk

A scout found that the canonical BacktestEngine raw actor path may still call actor `on_start()` / `_seed_all()` paths without passing `replay_start_ms` for some actors. In that case bounded warmup falls back to full-history loading. The compat builder path does pass `replay_start_ms` explicitly.

Action needed:

- Either make canonical actor startup receive/use `replay_start_ms` everywhere, or scope bounded warmup claims to the compat path only.
- Add explicit tests proving bounded warmup vs full warmup indicator parity on real replay boundaries.

### 4. Architecture / Migration Gaps

The migration is not complete until:

- `YAMLSignalStrategy` submits Nautilus orders by default for validation/paper paths.
- Fills, fees, positions, and PnL come from `SimulatedExchange` / Nautilus events.
- Live paper uses the same strategy/execution path as backtest.
- `TradeSimulator` remains only as a compatibility baseline, not execution truth.
- Module 3.0, 3.1, and 3.3 actor coverage is dependency-planned and parity-approved.
- Module 3.2/depth/L2 is explicitly out of scope for current trade-fill validation or introduced as a separate L2 milestone.

Current code still shows:

- `scripts/run_live_nautilus.py` paper mode uses `TradeSimulator` and no exec client.
- `YAMLSignalStrategy` defaults to `compat_fixed_slippage` and marks `nautilus_trade_fill` experimental.
- `nautilus_l2_fill` is not implemented.

### 5. Cache Gaps

Two cache concepts coexist:

- `backend_nautilus/backtest/cache.py`: canonical strict-key cache with `CacheKey(date, symbol, code_hash, actor_plan_hash, execution_mode)`.
- `backend_nautilus/backtest/nautilus_cache.py` and `nautilus_cache_evaluator.py`: another path used by CLI `--use-nautilus-cache`, with different behavior.

This must be consolidated. A fast path is acceptable only if it is generated by Nautilus actors from real replay/catalog data and then proven equivalent to fresh replay over signals, trades, exits, and final metrics.

## Professional Architecture Recommendation

### Lane A — Fast Exploration

```text
aggTrades / ParquetDataCatalog
  -> Nautilus BacktestEngine with full/parity-approved actor plan
  -> Bar/indicator snapshot actor at every strategy-relevant boundary
  -> Canonical DayCache / RangeCache with strict key
  -> Batch YAML evaluator over snapshots
  -> result label: SCREENING
```

Properties:

- Used for evaluating many strategies over 100+ days.
- Does not recompute indicators per strategy.
- Must include all data required by entries, exits, sizing, market mode, context invalidation, and 3.3 technical indicators.
- Never marketed as final edge proof until promoted by validation lane.

### Lane B — Fidelity Validation

```text
aggTrades / ParquetDataCatalog
  -> Nautilus BacktestEngine
  -> full or parity-approved dependency actor plan
  -> YAMLSignalStrategy
  -> submit_order / close order
  -> SimulatedExchange
  -> OrderFilled / PositionOpened / PositionClosed events
  -> metrics from Nautilus event ledger
  -> result label: VALIDATED
```

Properties:

- Used for final candidates and promotion gates.
- Slower by design.
- Must be deterministic and paper/live equivalent.

## Mandatory Gates

- Determinism x3 for identical config/data.
- No wall-clock leak in backtest decision paths.
- Raw parquet vs Nautilus catalog parity for tick/bar ingestion.
- Full actor plan vs dependency actor plan parity.
- Cache replay vs fresh BacktestEngine parity for indicator snapshots, signals, trades, exits, and PnL.
- Compat simulator baseline preserved until native fills are approved.
- Native event ledger lifecycle sanity: signal -> order -> fill -> position -> close -> PnL/fees.
- Paper/live replay gate: recorded live market data replayed through backtest reproduces paper signals/orders.

## Risks

- One oversized PR would hide fidelity regressions.
- Cache implementations can drift unless consolidated.
- Cache missing exit/context data can silently overstate strategy performance.
- Actor planner can break fidelity if implicit dependencies are incomplete.
- Native fills can change PnL due to fill model differences; this is expected but must be explicit and tested.
- Depth/L2 realism is still missing for scalping-grade fill fidelity.

## Next Recommended Phase

Proceed to proposal for a chained SDD program:

1. Stabilize/review current non-cached replay optimizations as small chained PRs.
2. Consolidate one canonical Nautilus indicator stream cache.
3. Implement batch YAML evaluation from cache as SCREENING only.
4. Complete Nautilus-native validation execution path.
5. Add paper/live same-path replay gates.

## Source Artifacts

Agent reports:

- `.pi/agent-reports/sdd-explore-current-diff.md`
- `.pi/agent-reports/sdd-explore-architecture-gaps.md`
- `.pi/agent-reports/sdd-explore-professional-alternatives.md`

Relevant OpenSpec changes reviewed:

- `openspec/changes/optimize-nautilus-replay-performance/`
- `openspec/changes/profile-nautilus-tick-dispatch-performance/`
- `openspec/changes/throttle-nautilus-registry-publications/`

Skill resolution: paths-injected.
