# Indicator Cache Specification

## Purpose

Nautilus indicator stream cache accelerates strategy evaluation. It is a filtered read layer: pre-computed indicator snapshots keyed by date + symbol + code hash + actor plan hash + execution mode. It MUST NOT replace execution truth. Parity with full replay is a hard gate.

## Requirements

### Requirement: Cache Architecture

The cache stores registry snapshots at indicator-update intervals for a given date/symbol/mode. Cache keys MUST include: date, symbol, code hash, actor plan hash, execution mode. A cache hit returns pre-computed values; a miss triggers full replay.

#### Scenario: Cache hit skips replay

- GIVEN a cache entry exists for 2026-03-10, BTCUSDT, current code hash, full actor plan
- WHEN a strategy evaluation requests that date
- THEN indicators are read from cache without running actor replay; signal evaluation uses cached values

#### Scenario: Cache miss triggers full replay

- GIVEN no cache entry for 2026-03-15
- WHEN a strategy evaluation requests that date
- THEN full Nautilus actor replay runs; results are optionally cached for future use

### Requirement: Parity Gate Before Use

Cached indicator values MUST match full replay output within floating-point tolerance (1e-10) before the cache is trusted for signal evaluation. Parity tests MUST be runnable on demand.

#### Scenario: Parity verification on cache build

- GIVEN a freshly built cache for a test date
- WHEN parity verification runs
- THEN every registry value at every tick matches the full replay within 1e-10 absolute tolerance

#### Scenario: Parity failure blocks cache use

- GIVEN a cache where parity verification fails
- WHEN a strategy evaluation attempts to use it
- THEN the system MUST fall back to full replay and MUST log a warning with the failing key/date

### Requirement: Cache Invalidation

The cache MUST be invalidated when any of these change: indicator actor code, snapshot capture logic, engine runner wiring, actor plan composition, or execution mode. The `code_hash` MUST be computed over ALL of the following source paths:

- `backend_nautilus/indicators/general/`
- `backend_nautilus/indicators/orderflow/`
- `backend_nautilus/indicators/technical/`
- `backend_nautilus/backtest/bar_snapshot_actor.py`
- `backend_nautilus/backtest/engine_runner.py`

Stale cache MUST NOT produce results silently.

(Previously: `code_hash` covered indicator directories only; changes to `bar_snapshot_actor.py` or `engine_runner.py` were not detected, allowing stale capture behavior to serve incorrect cached values without warning.)

#### Scenario: Indicator actor code change invalidates cache

- GIVEN a cache built with code hash H1
- WHEN any monitored source file changes (new hash H2 ≠ H1)
- THEN cache lookups MUST warn and MUST NOT return stale values without explicit rebuild

#### Scenario: Actor plan change invalidates cache

- GIVEN a cache built with a full actor plan
- WHEN a dependency-aware plan with different actor composition is used
- THEN cache lookups detect the plan hash mismatch and trigger rebuild

#### Scenario: Snapshot actor change invalidates cache

- GIVEN a cache built with hash H1
- WHEN `bar_snapshot_actor.py` is modified
- THEN `_compute_hash_for_backend_nautilus()` returns H2 ≠ H1
- AND storage lookups using key H1 return a miss

#### Scenario: Change outside monitored paths preserves hash

- GIVEN only files outside `backend_nautilus/indicators/` and `backend_nautilus/backtest/` change
- WHEN `_compute_hash_for_backend_nautilus()` is called
- THEN the hash is unchanged (no spurious invalidation)

### Requirement: Cache is Not Execution Truth

The cache accelerates signal evaluation for strategy hunting only. Final candidate strategies MUST still run through full Nautilus backtest with real order/fill events. Cache MUST NOT be used as the source of trade/PnL results.

#### Scenario: Cache used for screening only

- GIVEN 500 YAML strategies evaluated via cache
- WHEN a strategy is selected as a candidate
- THEN it MUST be re-run through a full Nautilus native backtest before claiming edge

#### Scenario: Cache-only results labeled

- GIVEN results derived solely from cached indicators
- WHEN results are reported
- THEN they MUST include a label: "screening results — not verified execution"

### Requirement: Incremental Build

The cache MUST support incremental building: adding new dates without rebuilding existing ones. Building is idempotent — re-running for already-cached dates is a no-op.

#### Scenario: Incremental date extension

- GIVEN cache exists for 2026-01-01 through 2026-03-31
- WHEN incremental build runs for 2026-01-01 through 2026-06-30
- THEN only April through June are built; existing dates are left untouched

#### Scenario: Idempotent re-run

- GIVEN cache exists for 2026-03-10
- WHEN build runs again for the same date with same hashes
- THEN the existing cache entry is preserved; no redundant replay occurs