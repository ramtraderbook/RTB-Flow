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
