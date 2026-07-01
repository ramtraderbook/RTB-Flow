# Nautilus Cache Contract Specification

## Purpose

Define the Slice A backend/CLI contract for Nautilus-native indicator cache screening so cache builds and evaluations are aligned, deterministic, fail-safe, physically distinct from legacy cache, and never confused with final Nautilus validation.

## Requirements

### Requirement: Active Nautilus Cache Builder and Evaluator Alignment

The system MUST ensure the documented Nautilus-native cache builder produces cache artifacts that the `--use-nautilus-cache` evaluator consumes under the same cache contract and default path.

#### Scenario: Builder output feeds cache evaluation by default

- GIVEN a Nautilus-native cache is built for a requested BTCUSDT precise date range using the documented builder defaults
- WHEN the same date range is evaluated with `run_backtest_nautilus.py --use-nautilus-cache` and no custom cache directory
- THEN the evaluator MUST read the cache artifacts produced by that builder
- AND the evaluator MUST NOT look for a different default directory, filename schema, or cache source

#### Scenario: Builder and evaluator disagree on cache contract

- GIVEN the builder and evaluator are configured with incompatible cache contracts or default locations
- WHEN a cache-mode evaluation is requested
- THEN the run MUST fail clearly before producing successful screening metrics

### Requirement: Nautilus-Native Cache Source Identity

The system MUST identify Nautilus-native cache as a source distinct from the legacy indicator cache and MUST use `data/nautilus_indicator_cache/btcusdt_precise` as the default Nautilus-native cache directory.

#### Scenario: Default Nautilus-native cache directory is explicit

- GIVEN no cache directory override is provided
- WHEN Nautilus-native cache is built or evaluated
- THEN the default cache directory MUST be `data/nautilus_indicator_cache/btcusdt_precise`
- AND the cache source identity MUST be `nautilus_native`

#### Scenario: Legacy cache directory remains separate

- GIVEN legacy indicator cache files exist under `data/indicator_cache/btcusdt_precise`
- WHEN a Nautilus-native cache evaluation is requested
- THEN those legacy files MUST NOT be treated as Nautilus-native cache artifacts

### Requirement: Strict Nautilus Cache Key Validation

The system MUST validate every Nautilus-native cache artifact against the requested `date`, `symbol`, `code_hash`, `actor_plan_hash`, and `execution_mode` before using it for evaluation.

#### Scenario: All key components match

- GIVEN cache artifacts exist for every requested day
- AND each artifact matches the requested date, symbol, code hash, actor plan hash, and execution mode
- WHEN a Nautilus-native cache evaluation runs
- THEN the evaluator MAY use those artifacts for screening

#### Scenario: Any key component mismatches

- GIVEN a cache artifact has a mismatched date, symbol, code hash, actor plan hash, or execution mode
- WHEN a Nautilus-native cache evaluation requests that artifact
- THEN the evaluator MUST reject the artifact
- AND the run MUST fail clearly before producing successful screening metrics

### Requirement: Stale Cache Hard Failure

The system MUST hard-fail Nautilus-native cache-mode runs when requested cache artifacts are stale.

#### Scenario: Stale code or actor-plan cache is detected

- GIVEN cache artifacts exist for the requested date range
- AND at least one artifact has a stale code hash or actor plan hash
- WHEN the run is evaluated with `--use-nautilus-cache`
- THEN the run MUST fail with a clear stale-cache error
- AND the system MUST NOT silently warn-and-continue
- AND the system MUST NOT produce successful screening metrics from stale artifacts

### Requirement: Missing Cache Days Hard Failure

The system MUST hard-fail Nautilus-native cache-mode runs when any requested cache day is missing.

#### Scenario: One requested day is absent

- GIVEN a requested date range spans multiple days
- AND at least one requested day has no valid Nautilus-native cache artifact
- WHEN the run is evaluated with `--use-nautilus-cache`
- THEN the run MUST fail with a clear missing-cache-day error listing the missing coverage
- AND the system MUST NOT silently skip the missing day
- AND the system MUST NOT produce metrics over only the cached subset

### Requirement: No Partial or Mixed Provenance Metrics

The system MUST NOT produce successful cache-mode metrics from a mixture of Nautilus-native cache, legacy bridge cache, and fresh replay data.

#### Scenario: Cache coverage is incomplete and fresh replay is available

- GIVEN Nautilus-native cache artifacts cover only part of the requested range
- AND fresh replay data is available for the missing range
- WHEN a Nautilus-native cache evaluation is requested
- THEN the evaluator MUST fail instead of combining cache and fresh replay results

#### Scenario: Legacy and Nautilus cache artifacts coexist

- GIVEN both legacy indicator cache and Nautilus-native cache artifacts exist for a requested range
- WHEN `--use-nautilus-cache` is selected
- THEN successful metrics MUST have only Nautilus-native provenance
- AND they MUST NOT include legacy bridge provenance

### Requirement: Evaluation-Boundary Snapshots

The system MUST store and evaluate Nautilus-native cache snapshots at the configured strategy evaluation boundaries, not only as final end-of-day snapshots.

#### Scenario: Cached snapshots are sufficient for strategy evaluation

- GIVEN a strategy evaluates signals at configured boundaries during fresh Nautilus replay
- WHEN Nautilus-native cache is built for the same range
- THEN cache artifacts MUST contain registry snapshots for those evaluation boundaries
- AND cache evaluation MUST process those boundary snapshots in deterministic event-time order

#### Scenario: Only an end-of-day snapshot exists

- GIVEN a cache artifact contains only a final end-of-day registry snapshot for a day that has multiple strategy evaluation boundaries
- WHEN a Nautilus-native cache evaluation requests that day
- THEN the artifact MUST be considered invalid for cache-mode strategy evaluation
- AND the run MUST fail before producing successful screening metrics

### Requirement: Screening Result Metadata

Successful Nautilus-native cache-mode results MUST be labeled as screening output and MUST include auditable cache metadata.

#### Scenario: Successful Nautilus-native cache result is emitted

- GIVEN a Nautilus-native cache evaluation succeeds
- WHEN metrics are written or returned
- THEN `result_class` MUST be `SCREENING`
- AND `cache_source` MUST be `nautilus_native`
- AND metadata MUST include requested coverage, validated cache coverage, cache directory or source identity, symbol, code hash, actor plan hash, execution mode, and cache key validation status

#### Scenario: Cache screening result is reviewed for final validation

- GIVEN a strategy candidate was selected from Nautilus-native cache screening
- WHEN the result is used to decide whether the strategy has validation-grade edge
- THEN the system and docs MUST require a fresh Nautilus replay before treating the candidate as validated

### Requirement: Deterministic Cache-Mode Output

The system MUST produce deterministic cache-mode trading outputs for identical cache artifacts, strategy configuration, requested range, symbol, actor plan, and execution mode.

#### Scenario: Identical cache-mode runs are repeated

- GIVEN identical Nautilus-native cache artifacts and identical evaluation inputs
- WHEN the same cache-mode run is executed multiple times
- THEN reported trading metrics, trades, equity outputs, result classification, cache source, and cache key metadata MUST be identical

#### Scenario: Non-decision telemetry is recorded

- GIVEN telemetry such as elapsed wall-clock duration is recorded for operator diagnostics
- WHEN cache-mode output is compared for determinism
- THEN telemetry MUST NOT affect indicator values, signal decisions, order decisions, fills, trading metrics, cache keys, or result classification

### Requirement: Legacy Indicator Bridge Remains Distinct and Available

The system MUST keep the legacy indicator bridge available as a separate compatibility cache path and MUST NOT conflate it with Nautilus-native cache.

#### Scenario: Legacy bridge cache is selected

- GIVEN legacy indicator cache artifacts exist
- WHEN the compatibility cache option is selected
- THEN the system MAY evaluate through the legacy indicator bridge
- AND successful cache metadata MUST identify `cache_source` as `legacy_indicator_bridge`
- AND the result MUST remain `SCREENING`

#### Scenario: Nautilus-native cache is selected instead

- GIVEN both legacy and Nautilus-native cache artifacts exist
- WHEN Nautilus-native cache mode is selected
- THEN the legacy bridge MUST remain unused for that run
- AND result metadata MUST identify `cache_source` as `nautilus_native`

### Requirement: Trading Semantics Remain Unchanged

This change MUST NOT alter indicator math, strategy condition logic, fill model behavior, order semantics, paper/live execution behavior, L2/depth behavior, or legacy backend trading behavior.

#### Scenario: Cache contract is changed

- GIVEN implementation work changes cache storage, cache reading, cache metadata, or cache CLI wiring
- WHEN fresh Nautilus replay is run without cache
- THEN fresh replay trading decisions and metrics MUST remain governed by the existing Nautilus strategy and execution semantics
- AND no legacy `backend/` trading behavior MUST be changed for this slice

#### Scenario: Cache screening differs from final validation

- GIVEN a cache-mode screening run succeeds
- WHEN the same strategy is considered for live, paper, or final validation workflows
- THEN cache-mode results MUST NOT change order semantics, fill semantics, or validation requirements

### Requirement: Strict TDD Contract Verification

The system MUST include automated verification for the Nautilus-native cache contract before implementation is considered complete.

#### Scenario: Builder and evaluator contract test

- GIVEN strict TDD is used for Slice A
- WHEN contract tests are run
- THEN tests MUST verify that documented builder output is consumable by `--use-nautilus-cache` under the default Nautilus-native cache path

#### Scenario: Failure-mode tests

- GIVEN strict TDD is used for Slice A
- WHEN contract tests are run
- THEN tests MUST verify stale key rejection, missing day rejection, invalid end-of-day-only snapshots, and absence of mixed-provenance metrics

#### Scenario: Metadata and determinism tests

- GIVEN strict TDD is used for Slice A
- WHEN contract tests are run
- THEN tests MUST verify `result_class=SCREENING`, `cache_source=nautilus_native`, required coverage/key metadata, deterministic repeated cache-mode output, and distinct legacy bridge metadata

### Requirement: Code Hash Must Cover All Indicator Dependencies

**Specification**: The `_compute_hash_for_backend_nautilus()` function in `backend_nautilus/backtest/cache.py` must compute a deterministic hash that covers:

1. **Indicator module rglob** (existing): All Python files in `indicators/{general,orderflow,technical}/`
2. **Named files** (existing and new):
   - Existing (5): bar_snapshot_actor, engine_runner, registry/adapter, data/catalog_helpers, actor_planner
   - **NEW (5)**: 
      - `indicators/base_accumulator_actor.py` — shared base for accumulator actors in the 22-actor Nautilus plan; changes break all dependent actors
     - `data/klines.py` — warmup seed data feed
     - `data/klines_1d.py` — daily aggregation seed
     - `data/oi_lookup.py` — open-interest lookups
     - `backtest/cache_build_core.py` — replay_one_day and chunk_with_warmup orchestration

**Rationale**: 
- `base_accumulator_actor.py` is a top-level sibling of the rglob'd `indicators/{general,orderflow,technical}/` subdirectories. Changes to its interface or behavior affect all derived actors.
- The data/*.py modules directly feed warmup initialization. Changes here affect historical state seeding.
- `cache_build_core.py` contains the core replay logic (replay_one_day, chunk_with_warmup). Changes to warmup policy, boundary handling, or replay orchestration invalidate prior cache artifacts.

**Verification**: Hash computation remains deterministic (rglob sorted + named files appended in fixed order, no set iteration). New file list must be documented in code comments.

#### Scenario: Code Hash Extended Coverage

- GIVEN code changes to `indicators/base_accumulator_actor.py`, `data/{klines.py, klines_1d.py, oi_lookup.py}`, or `backtest/cache_build_core.py`
- WHEN `_compute_hash_for_backend_nautilus()` is invoked
- THEN the computed hash MUST change to reflect those file modifications
- AND any cache artifact built with the prior hash MUST NOT load without explicit rebuild

#### Scenario: Code Hash Mismatch Blocks Cache Load

- GIVEN a cache artifact built with code hash H1
- WHEN the code is modified (changing the hash to H2)
- AND a cache-mode evaluation is requested with the new code
- THEN the cache MUST NOT load; the evaluator MUST emit a clear error message and require explicit rebuild

### Requirement: Hash Determinism (Clarified)

Explicitly document that hash order is deterministic:
1. `indicators/` rglob results are sorted alphabetically
2. Named files are appended in a fixed list order, never using set iteration
3. No random seeds or environmental variables influence hash computation

Ensures reproducible caches across different machines and time periods.
