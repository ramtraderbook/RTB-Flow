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
| RH-3 | Warmup-boundary fidelity pytest verifies indicator correctness across a chunk boundary | MUST |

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

A pytest test MUST exercise a 2-chunk cache build with `chunk_days=2, warmup_days=14`
over a date range that spans the chunk boundary. Warmup-dependent indicator values
(at minimum one percentile-based indicator or `vwap_weekly`) MUST be non-None for all
days in chunk 2's target window. Their values MUST match the equivalent single-chunk
reference run over the same dates (bit-exact where deterministic).

#### Scenario: Warmup indicators non-None after boundary

- GIVEN a 2-chunk build with `chunk_days=2, warmup_days=14`
- WHEN chunk 2 processes its target window using warmup data replayed before the boundary
- THEN warmup-dependent indicator values are non-None for all days in the target window

#### Scenario: Cross-boundary values match single-chunk reference

- GIVEN the same date range built as one chunk versus two chunks with warmup
- WHEN indicator values for the first day of chunk 2 are compared between builds
- THEN values are identical (bit-exact where the computation is deterministic)
