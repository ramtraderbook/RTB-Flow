# Delta for Cache Build Resilience

## MODIFIED Requirements

### Requirement: Build Exit-Code Honesty

The sequential build path (`workers == 1`) MUST exit with code 1 when any chunk raises
an exception. Both sequential and parallel paths MUST count per-day failures (missing
aggTrades parquet OR per-day exception) and include the count in the build summary. The
process MUST exit with code 1 if any day-level failures occurred. **Day-level failure
and skip counters (`days_skipped_missing_data`, `days_failed`) in the parallel CLI path
(`_build_chunk`) MUST be incremented ONLY for days in the requested `save_dates` set.
Injected warmup days MUST NOT increment these counters, mirroring the already-correct
`is_warmup_day` gating used by the sequential path in `nautilus_cache.py`.** A warmup-day
failure or missing parquet MUST instead be logged distinctly (e.g. "warmup day skipped,
not counted") without affecting `is_partial` or the process exit code.
(Previously: counters were incremented unconditionally for every day in the chunk,
including injected warmup days, with no `save_dates` gate in the parallel CLI path.)

#### Scenario: Sequential chunk exception — exit 1

- GIVEN `workers == 1` and `_build_chunk` raises for one chunk
- WHEN the build process ends
- THEN the process exits with return code 1

#### Scenario: Missing parquet for a requested day — reported and exit 1

- GIVEN one REQUESTED (save_dates) day has no aggTrades parquet file (either workers path)
- WHEN the build process ends
- THEN the summary reports >= 1 day-level failure and the exit code is 1

#### Scenario: Parallel path regression guard

- GIVEN `workers > 1` and one chunk fails for a requested day
- WHEN the build process ends
- THEN the process exits with return code 1 (behavior unchanged from pre-fix)

#### Scenario: Missing parquet for an injected warmup day — not counted, exit 0

- GIVEN `warmup_days > 0` and a warmup-only day (not in `save_dates`) has no aggTrades parquet file
- AND every REQUESTED day in the chunk succeeds
- WHEN `_build_chunk` runs and the build process ends
- THEN `days_skipped_missing_data` and `days_failed` are NOT incremented for that warmup day
- AND `is_partial` is `False`
- AND the process exits with return code 0
- AND a log entry distinctly notes the warmup day was skipped/failed without being counted
