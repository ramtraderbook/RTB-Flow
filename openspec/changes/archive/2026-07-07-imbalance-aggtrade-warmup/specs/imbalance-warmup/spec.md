# Spec: Imbalance AggTrade Warmup

## Purpose

Define requirements for warming `ImbalanceCalculator` history from prior aggTrades while preserving backtest/live fidelity.

## Requirements

### R1 — AggTrades-Only Warmup

Imbalance warmup SHALL use aggTrades or a proven equivalent aggTrade-derived cache. It SHALL NOT use klines/OHLCV as an approximation source.

#### Scenario: kline seed is rejected

- **GIVEN** only klines are available before replay start
- **WHEN** imbalance warmup is requested
- **THEN** the system does not fabricate imbalance history from klines
- **AND** it logs/reports warmup unavailable or falls back to cold start

### R2 — No Future Data Leak

Warmup SHALL process only trades with `timestamp < replay_start_ms`.

#### Scenario: boundary trade excluded

- **GIVEN** trades at `replay_start_ms - 1`, `replay_start_ms`, and `replay_start_ms + 1`
- **WHEN** warmup runs
- **THEN** only the trade at `replay_start_ms - 1` is included in warmup

### R3 — Same Calculator Path

Warmup SHALL use `ImbalanceCalculator.add_trade()` and `ImbalanceCalculator.close_period()` with the same normalized trade dictionaries as normal replay.

#### Scenario: warmup and replay produce equivalent history

- **GIVEN** a fixed pre-start aggTrade sequence and canonical TF boundaries
- **WHEN** it is processed by warmup
- **THEN** the resulting `_history` equals processing the same sequence through normal replay period closes

### R4 — Determinism

Warmup SHALL be deterministic: same data/config produces identical `_history` and first published values.

#### Scenario: two warmup runs match

- **GIVEN** identical warmup trades and config
- **WHEN** warmup runs twice
- **THEN** all warmed history snapshots are equal element-by-element

### R5 — Configurable and Bounded

Warmup SHALL be bounded by configuration. Default behavior SHOULD cover the maximum required imbalance lookback without unbounded replay.

#### Scenario: warmup disabled

- **GIVEN** warmup is disabled
- **WHEN** the actor starts
- **THEN** `ImbalanceCalculator` starts cold and existing behavior is preserved

### R6 — Cache/Fidelity Metadata

If warmup affects Nautilus screening cache outputs, the warmup config SHALL be included in cache hash/metadata or the cache SHALL be invalidated when warmup settings change.

#### Scenario: changed warmup window changes cache identity

- **GIVEN** two cache builds with different imbalance warmup window settings
- **WHEN** cache keys are computed
- **THEN** the cache identity differs or the build is rejected as incompatible

## Non-Goals

- No formula/threshold changes.
- No depth/DOM seeding.
- No kline approximation.
