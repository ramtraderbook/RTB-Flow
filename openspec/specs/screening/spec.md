# Nautilus Screening Specification

## Purpose

Define the batch evaluator contract for mass-strategy screening over the Nautilus-native cache.
Governs `batch_evaluate_from_nautilus_cache()` and its correctness, isolation, and classification invariants.

## Requirements

### Requirement: DayCache Single-Load

The batch evaluator MUST load each `pkl.gz` DayCache at most once per date range, regardless of N (number of strategies).

#### Scenario: N strategies over 1 day

- GIVEN N YAML strategies and a 1-day date range with a pre-built Nautilus cache
- WHEN `batch_evaluate_from_nautilus_cache()` is called
- THEN each DayCache `pkl.gz` for that day is loaded exactly once from disk
- AND the in-memory snapshot is shared across all N strategy evaluation loops

#### Scenario: N strategies over multi-day range

- GIVEN N YAML strategies and a D-day date range with cache covering all days
- WHEN `batch_evaluate_from_nautilus_cache()` is called
- THEN each DayCache `pkl.gz` is loaded exactly once per day
- AND no DayCache is re-read to serve a second or subsequent strategy

#### Scenario: Load count verifiable via read counter

- GIVEN a read counter or mock wrapping `CacheStorage.load_range_strict()`
- WHEN a batch of N strategies over D days is evaluated
- THEN the counter records exactly D loads, not N × D

### Requirement: Per-Strategy Registry Isolation

Each strategy MUST receive its own isolated `(RegistryAdapter, RegistryBridge, YAMLSignalStrategy, TradeSimulator)` tuple. Indicator state written for one strategy MUST NOT affect any other strategy's evaluation.

#### Scenario: Two strategies do not contaminate each other

- GIVEN two strategies with different entry conditions evaluated in the same batch
- WHEN both are fed the same in-memory snapshot
- THEN each strategy's registry contains only its own indicator writes
- AND no indicator value from strategy A appears in strategy B's registry

#### Scenario: reset_daily preserves open positions at midnight

- GIVEN a batch spanning multiple days where a strategy holds an open position at midnight
- WHEN the day boundary is reached
- THEN `reset_daily()` is called once per strategy per boundary
- AND the open position state is preserved (not cleared) across the boundary

### Requirement: Batch-Sequential Parity

`batch_evaluate_from_nautilus_cache()` MUST produce per-strategy SCREENING metrics that are byte-identical
to calling `evaluate_from_nautilus_cache()` once per strategy sequentially with the same inputs.
No cross-strategy contamination is permitted.

#### Scenario: Parity for 2 strategies over 1 day

- GIVEN strategies A and B and a 1-day range with cached data
- WHEN each strategy's batch metric is compared to its sequential single-call metric
- THEN every field in `BacktestMetrics` for A is byte-identical between batch and sequential
- AND every field in `BacktestMetrics` for B is byte-identical between batch and sequential

#### Scenario: Parity for N strategies over multi-day range

- GIVEN N ≥ 2 strategies and a multi-day range
- WHEN all batch and sequential results are compared per strategy
- THEN all per-strategy metric fields are byte-identical for every strategy in the set

### Requirement: Screening Classification

Every result produced by the batch evaluator MUST carry `result_class="SCREENING"` and
`cache_source="nautilus_native"`. The batch evaluator MUST NOT emit `result_class="VALIDATED"`.

#### Scenario: Batch result metadata is inspected

- GIVEN a completed batch run over any date range and any N
- WHEN all returned `BacktestMetrics` objects are inspected
- THEN each entry has `result_class="SCREENING"` and `cache_source="nautilus_native"`
- AND no entry has `result_class="VALIDATED"` or any other cache source

### Requirement: Batch Determinism

Running `batch_evaluate_from_nautilus_cache()` twice with identical inputs (same strategies, same date range,
same cache artifacts) MUST produce byte-identical per-strategy metrics.

#### Scenario: Repeated batch run

- GIVEN the same N strategies, date range, and unmodified cache files
- WHEN the batch is executed twice consecutively
- THEN per-strategy metrics from run 1 and run 2 are byte-identical for every strategy

### Requirement: Isolation Viability Gate

An isolation micro-benchmark MUST demonstrate viability for N=10 and N=100 over 1 day against a
recorded wall-time bar BEFORE the full multi-day batch evaluator is accepted. The bar MUST be
established from the first real measurement; it MUST NOT be a fabricated constant.

#### Scenario: N=10 viability check passes

- GIVEN 10 YAML strategies and a 1-day date range with warm cache
- WHEN the isolation micro-benchmark runs
- THEN the per-strategy amortized wall-time meets or beats the recorded viability bar
- AND the measured bar is committed as the reference for future regression tests

#### Scenario: N=100 viability check passes and scales sub-linearly

- GIVEN 100 YAML strategies and a 1-day date range with warm cache
- WHEN the isolation micro-benchmark runs
- THEN the per-strategy amortized wall-time meets or beats the recorded viability bar
- AND total batch time scales sub-linearly relative to 100× the single-strategy sequential baseline

### Requirement: Stale Cache Rejection

The batch evaluator MUST reject any DayCache whose `code_hash` or `actor_plan_hash` does not match
the current runtime. It MUST NOT silently fall back to fresh replay or produce a partial result.

#### Scenario: Stale DayCache encountered

- GIVEN a DayCache `pkl.gz` built with an outdated `code_hash`
- WHEN `batch_evaluate_from_nautilus_cache()` attempts to load it
- THEN an explicit error is raised identifying the stale artifact and the hash mismatch
- AND evaluation does not proceed with the stale file

### Requirement: Full Canonical Actor Plan

The batch evaluator MUST use the full canonical actor plan for all evaluations. Partial or minimal
actor plan configurations MUST NOT be permitted in the batch path.

#### Scenario: Batch evaluation uses full actor plan

- GIVEN the batch evaluator is invoked for any N and any date range
- WHEN the active actor plan configuration is inspected
- THEN the full canonical set of actors (matching the single-strategy evaluation path) is active
- AND no partial/minimal actor plan shortcut is applied

### Requirement: Finalists Require Fresh Nautilus Replay (Boundary Invariant)

Cache-backed batch results are SCREENING only. The batch evaluator MUST NOT be used as the final
validation path. Any candidate strategy passing a screening threshold MUST undergo fresh Nautilus
replay (no cache flags) before being treated as a validated strategy.

#### Scenario: Screening output is reviewed

- GIVEN a completed batch screening run
- WHEN output and returned metrics are read
- THEN all results carry `result_class="SCREENING"` with an explicit note that fresh replay is required
- AND no path in the batch evaluator emits validation-grade conclusions
