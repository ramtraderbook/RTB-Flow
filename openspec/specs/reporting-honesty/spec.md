# Reporting Honesty Specification

## Purpose

Ensure `result_class` in Nautilus backtest output reflects actual evidence: day coverage,
execution mode fidelity, and fill confirmation. Runs without sufficient coverage MUST NOT
be labeled VALIDATED. The compat legacy path MUST have its own named result class. Cache
screening runs are unaffected by these changes.

## Requirements

| ID | Requirement | Level |
|----|-------------|-------|
| RH-1 | Coverage shortfall demotes native result from `RESULT_VALIDATED` to `RESULT_EXPERIMENTAL` | MUST |
| RH-2 | `compat_fixed_slippage` returns `RESULT_COMPAT` (new class); no consumer may coerce it to VALIDATED | MUST |
| RH-3 | Warmup-boundary fidelity covers small and production chunk geometry | MUST |
| RH-4 | Parity canary cannot certify an empty-vs-empty comparison | MUST |
| RH-5 | Canary date selection excludes corrupt and dead days | MUST |
| RH-6 | Missing reference tables produce one notice per run | MUST |
| RH-7 | Benchmark discovery excludes dead-but-readable days | MUST |
| RH-8 | Cache status identifies filename estimates versus content verification | MUST |
| RH-9 | Snapshot spot-check cannot pass vacuously by default | MUST |

---

### Requirement RH-1: Coverage Demotion

`_classify_result()` MUST accept coverage metadata parameters (`days_missing`, `max_ticks`).
On the native fill path (`execution_mode == "nautilus_trade_fill"`), if `days_missing` is
non-empty OR `max_ticks > 0`, the function MUST return `RESULT_EXPERIMENTAL` instead of
`RESULT_VALIDATED`. A reproduce-first test that fails on the current code MUST be committed
and confirmed failing BEFORE the fix is written.

#### Scenario: Partial day coverage — demoted to EXPERIMENTAL

- GIVEN `execution_mode == "nautilus_trade_fill"` and `days_missing = ["2026-03-11"]`
- WHEN `_classify_result` is called
- THEN the return value is `RESULT_EXPERIMENTAL`, not `RESULT_VALIDATED`

#### Scenario: max-ticks truncation — demoted to EXPERIMENTAL

- GIVEN a native run with `max_ticks > 0`
- WHEN `_classify_result` is called
- THEN the return value is `RESULT_EXPERIMENTAL`

#### Scenario: Full coverage, no truncation — VALIDATED unchanged

- GIVEN `days_missing == []`, `max_ticks == 0`, native path with fresh gates passed
- WHEN `_classify_result` is called
- THEN the return value is `RESULT_VALIDATED` (no regression)

#### Scenario: Cache run — SCREENING unchanged

- GIVEN a run using `--use-nautilus-cache`
- WHEN `_classify_result` is called
- THEN the return value is `RESULT_SCREENING` (cache runs are unaffected)

---

### Requirement RH-2: Compat Result Class

A new explicit `RESULT_COMPAT` class MUST be introduced. `_classify_result()` MUST return
`RESULT_COMPAT` when `execution_mode == "compat_fixed_slippage"`, regardless of gate or
coverage state. `RESULT_COMPAT` MUST NOT be silently treated as `RESULT_VALIDATED` by any
downstream consumer. All downstream consumers of `result_class == "VALIDATED"` (LLM
Generator, batch evaluator, API/UI, tests) MUST be audited and updated within the same
slice as part of this change.

#### Scenario: Compat mode returns RESULT_COMPAT

- GIVEN `execution_mode == "compat_fixed_slippage"` with any gate and coverage state
- WHEN `_classify_result` is called
- THEN the return value is `RESULT_COMPAT`

#### Scenario: RESULT_COMPAT not treated as VALIDATED by consumers

- GIVEN a batch evaluator or generator filtering on `result_class == "VALIDATED"`
- WHEN a compat run result passes through
- THEN the compat run is NOT included in the VALIDATED set

#### Scenario: Native mode unaffected

- GIVEN `execution_mode == "nautilus_trade_fill"` with full coverage and fresh gates
- WHEN `_classify_result` is called
- THEN the return value is `RESULT_VALIDATED` (no regression)

---

### Requirement RH-3: Warmup-Boundary Fidelity Test

Automated tests MUST exercise both the small two-chunk geometry
(`chunk_days=2`, `warmup_days=14`) and a separate slow, Nautilus-venv-gated
production geometry (`chunk_days=30`, `warmup_days=60`). Warmup-dependent indicator
values MUST be non-None in the second chunk's target window and MUST match the equivalent
single-chunk reference run, bit-exact where deterministic.

#### Scenario: Warmup indicators are available after the boundary

- GIVEN a two-chunk build with `chunk_days=2` and `warmup_days=14`
- WHEN the second chunk processes its target window using replayed warmup data
- THEN warmup-dependent indicator values are non-None for every target day

#### Scenario: Cross-boundary values match a single-chunk reference

- GIVEN the same range is built as one chunk and as two chunks with warmup
- WHEN values for the first target day of chunk two are compared
- THEN values are identical where the computation is deterministic

#### Scenario: Production geometry preserves parallel fidelity

- GIVEN a slow Nautilus-venv test with `chunk_days=30` and `warmup_days=60`
- WHEN parallel output is compared with the contiguous reference
- THEN cross-boundary values match

---

### Requirement RH-4: Parity Canary Non-Vacuity Guard

`_run_parity_canary()` MUST observe at least one comparison entry before reporting a
successful certification. When every canary produces zero entries in both lanes, it MUST
fail loudly as vacuous unless the caller explicitly acknowledges the empty result.

#### Scenario: Canary with entries passes normally

- GIVEN at least one canary produces comparison entries
- WHEN cache and fresh lanes match
- THEN the parity canary may report success

#### Scenario: Zero-signal canary does not silently pass

- GIVEN every canary produces zero entries in both lanes
- WHEN parity verification runs without explicit acknowledgement
- THEN it raises a vacuous-comparison error instead of reporting success

---

### Requirement RH-5: Canary Date Selection Skips Corrupt or Dead Days

`_select_canary_date()` MUST exclude corrupt and dead cached days and MUST select the next
viable day when one exists.

#### Scenario: Corrupt or dead day is excluded

- GIVEN the most recent cached day is corrupt or satisfies `is_dead_day()`
- WHEN a parity canary date is selected
- THEN that day is skipped in favor of the next viable cached day

---

### Requirement RH-6: One-Shot Missing-Reference-Table Notice

`FundingActor`, `NetPositionsActor`, and `LiquidationActor` MUST each emit exactly one
`logger.info` notice per run when their reference table is absent. They MUST NOT remain
silent or emit a notice for every bar.

#### Scenario: Missing table logs exactly once

- GIVEN an actor starts without its reference table
- WHEN it starts and processes multiple subsequent events
- THEN exactly one absent-table INFO record is emitted for that actor

---

### Requirement RH-7: Benchmark Discovery Excludes Dead-But-Readable Days

`benchmark_nautilus_cache._discover_cache_dates()` MUST exclude a cache day that is
hash-valid and readable but satisfies `is_dead_day()`. Healthy days MUST remain eligible
for benchmarking.

#### Scenario: Dead day is not benchmarkable

- GIVEN a hash-valid readable cache artifact is dead
- WHEN benchmark dates are discovered
- THEN that date is excluded

#### Scenario: Healthy day remains benchmarkable

- GIVEN a hash-valid readable cache artifact is healthy
- WHEN benchmark dates are discovered
- THEN that date is included

---

### Requirement RH-8: Cache Status Endpoint Coverage Honesty

`GET /api/cache/nautilus-status` MUST expose a machine-readable `coverage_method` that
identifies whether its answer is a filename estimate or content-verified coverage. A
filename-only scan MUST report `filename_estimate`; it MUST NOT be presented as the
content-verified truth provided by `check_nautilus_cache_coverage()`.

#### Scenario: Filename-only estimate is labeled

- GIVEN the status endpoint classifies cache files without loading their content
- WHEN it returns coverage fields
- THEN `coverage_method` is `filename_estimate`

#### Scenario: Content verification is identified when used

- GIVEN a consumer consults content-verified cache coverage
- WHEN it presents that result
- THEN it distinguishes the result from a filename-only estimate

---

### Requirement RH-9: Spot-Check Non-Vacuity Guard

`spot_check_day_against_fresh()` MUST fail loudly when both cached and fresh lanes produce
zero snapshots. An `allow_vacuous` escape MAY permit a legitimate data-gap day, but it
MUST default to false.

#### Scenario: Empty snapshot comparison fails by default

- GIVEN both cached and fresh lanes produce zero snapshots
- WHEN the spot-check runs with the default configuration
- THEN it raises a vacuous-comparison error

#### Scenario: Explicit acknowledgement permits an empty day

- GIVEN both lanes produce zero snapshots for a legitimate data gap
- WHEN the spot-check runs with `allow_vacuous=True`
- THEN the empty comparison is permitted

## ADDED Requirements

### Requirement: L2 Sensitivity-Only Reporting

L2 output MUST be `EXPERIMENTAL` and sensitivity-only. `metrics.json` MUST preserve existing API/UI summary fields and contain the exact normalized object under `l2_experimental_audit`; top-level execution/classification fields MUST agree. Its atomically persisted bytes are authoritative for API and verifier. Audit MUST enumerate producer authority/receipt, both source classes/hashes, strategy/config, durations, gaps/reseeds, exclusions, fills, contained trades, and censorship; state the 1 Hz `$100` archive is not fill input; and reject promotion/paper/testnet/live use.

#### Scenario: Complete audit report
- GIVEN an eligible L2 replay
- WHEN metrics are persisted
- THEN all provenance, segment, gap, reseed, fill, exclusion, and censor counts are present in deterministic bytes or persistence fails without a partial result.

#### Scenario: Nested envelope remains UI-compatible
- GIVEN an L2 replay completes
- WHEN canonical metrics are loaded by API/UI
- THEN existing summaries remain and `l2_experimental_audit` equals the normalized audit; a naked-audit file is rejected.

#### Scenario: Cross-segment exposure is censored
- GIVEN an order or position crosses a gap/boundary
- WHEN reporting completes
- THEN it is counted as censored and no synthetic close or cross-segment PnL is reported.

#### Scenario: Short segment is excluded honestly
- GIVEN a segment fails declared warmup plus bounded margin
- WHEN eligibility is evaluated
- THEN it is excluded with its measured duration and reason.

#### Scenario: Promotion is refused
- GIVEN any L2 result, even with passing gates
- WHEN a promotion/paper/live request is attempted
- THEN it is rejected with the experimental no-promotion reason.

### Requirement: Existing Reporting Compatibility

Compat and native trade-fill reporting MUST retain their existing result classes, metrics, and no-fallback semantics.

#### Scenario: Compat regression
- GIVEN a compat run
- WHEN metrics are written
- THEN its established compatibility class and label remain unchanged.
