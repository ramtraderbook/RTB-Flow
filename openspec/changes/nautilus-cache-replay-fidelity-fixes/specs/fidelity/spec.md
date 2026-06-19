# Delta for Fidelity

## ADDED Requirements

### Requirement: Per-Chunk Warmup Metadata Correctness

The Nautilus indicator-cache builder MUST stamp each cached day's `metadata["warmup_days"]`
with the per-chunk injected warmup count (`chunk_warmup_counts[chunk_idx]`), never the raw
configured `warmup_days` parameter. Chunk-0 (cold-start) days MUST always store `0`.

(Previously: `build_nautilus_cache` wrote the raw configured `warmup_days` parameter for
every cached day, including chunk-0 days that received zero injected warmup, feeding the
fidelity verifier and `nautilus_cache_evaluator.py` a wrong window.)

#### Scenario: Chunk-0 day stores zero warmup

- GIVEN a cache build where chunk 0 starts cold with no injected warmup prefix
- WHEN a day from chunk 0 is written to storage
- THEN `metadata["warmup_days"]` for that day equals `0`

#### Scenario: Non-chunk-0 day stores its real injected count

- GIVEN a cache build where chunk N (N > 0) is constructed with `chunk_warmup_counts[N]` days
  of injected warmup
- WHEN a day from chunk N is written to storage
- THEN `metadata["warmup_days"]` for that day equals `chunk_warmup_counts[N]`, not the raw
  configured `warmup_days` parameter

#### Scenario: Spot-check passes on a chunk-0 day after the fix

- GIVEN a chunk-0 day cached with the corrected `metadata["warmup_days"] == 0`
- WHEN `spot_check_day_against_fresh` re-replays that day and compares it to a fresh run
- THEN the verifier does NOT prepend a phantom warmup window before the comparison
- AND the spot-check passes (bit-equal) with no spurious `SpotCheckError`

#### Scenario: Genuine drift is still caught after the fix

- GIVEN a cached day whose snapshot values genuinely diverge from a fresh replay (real bug,
  not a warmup-window artifact)
- WHEN `spot_check_day_against_fresh` runs with the corrected per-chunk warmup metadata
- THEN the verifier raises `SpotCheckError` for the real divergence

### Requirement: Builder Engine Shutdown Parity

Every Nautilus-native cache builder entry point (in-process facade and CLI) MUST apply the
same engine-shutdown discipline: the engine lifecycle (construction, chunk replay loop,
shutdown) MUST be wrapped so `engine.end()` always executes, even on an early error, and a
shutdown failure MUST be recorded in the build report's `errors` list rather than swallowed.

(Previously: the facade wrapped `engine.end()` in a try/except that silently swallowed
failures, leaving `report.is_complete` `True` even when shutdown failed; the CLI builder
never called `engine.end()` at all; neither wrapped the engine lifecycle in try/finally.)

#### Scenario: Facade records a shutdown failure

- GIVEN the in-process facade builder completes chunk replay successfully
- WHEN `engine.end()` raises an exception during shutdown
- THEN the failure is appended to `report.errors`
- AND `report.is_complete` reflects that shutdown did not succeed

#### Scenario: CLI builder calls engine.end() with the same discipline as the facade

- GIVEN the CLI builder (`scripts/build_cache_nautilus.py`) completes chunk replay
- WHEN the build finishes (success or failure)
- THEN `engine.end()` is invoked exactly once, matching the facade's shutdown discipline
- AND a shutdown failure is surfaced the same way the facade surfaces it

#### Scenario: Early replay error still triggers shutdown

- GIVEN an unhandled exception occurs mid-chunk during replay, before normal completion
- WHEN the builder unwinds from that error
- THEN `engine.end()` is still invoked (try/finally), not skipped

### Requirement: Tick Accounting Excludes Failed Days

Per-build tick accounting (`total_ticks`) MUST only count ticks from days whose replay
completed successfully. Days whose `outcome.ok` is `False` MUST NOT contribute to the
reported tick total.

(Previously: tick counters were incremented before the `outcome.ok` check, so a failed
day's ticks were added to `total_ticks` regardless of outcome.)

#### Scenario: Failed day does not inflate total_ticks

- GIVEN a build where one day's replay fails (`outcome.ok == False`)
- WHEN the build report is finalized
- THEN that day's tick count is NOT included in `report.total_ticks`

#### Scenario: Successful day still counts normally

- GIVEN a build where a day's replay succeeds (`outcome.ok == True`)
- WHEN the build report is finalized
- THEN that day's tick count IS included in `report.total_ticks`
