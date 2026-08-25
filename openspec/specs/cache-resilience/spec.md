# Cache Build Resilience Specification

## Purpose

Ensure the Nautilus indicator-cache build is idempotent on resume, observable during
stalls, and honest about failures. No evaluation output or indicator values change.

## Requirements

| ID | Requirement | Level |
|----|-------------|-------|
| CR-1 | Chunk-level skip guard before engine construction, via canonical key resolver | MUST |
| CR-2 | Range-by-range driver with marker and per-artifact provenance validation | MUST |
| CR-3 | Verify gate rejects missing and dead-but-readable days before writing done-marker | MUST |
| CR-4 | `cache_status.json` heartbeat written atomically after each chunk | MUST |
| CR-5 | Sequential path exits 1 on chunk exception; both paths report and exit 1 on day-level failures | MUST |
| CR-6 | Stale chunk reports are rejected before honesty counters are folded | MUST |
| CR-7 | Driver parity verification is opt-in, forwarded to children, and OFF by default | MUST |
| CR-8 | Incremental missing-day detection treats dead-but-readable days as missing | MUST |

---

### Requirement CR-1: Chunk-Level Engine Build Skip

Before constructing the Nautilus engine in `_build_chunk`, the builder MUST verify
whether ALL save-days for that chunk already exist in storage under the current canonical
key, computed via `resolve_nautilus_cache_context()` (not hand-rolled). If all days are
cached, `_build_chunk` MUST return `(0, 0, 0.0)` immediately without calling
`build_raw_actors_and_strategy` or running tick replay.

#### Scenario: All days cached — engine build skipped

- GIVEN all save-days of a chunk exist in storage under the current canonical key
- WHEN `_build_chunk` is invoked
- THEN `build_raw_actors_and_strategy` is NOT called and no tick replay runs
- AND the function returns `(0, 0, 0.0)`

#### Scenario: One day missing — engine build proceeds

- GIVEN at least one save-day is absent from storage
- WHEN `_build_chunk` is invoked
- THEN engine construction and tick replay run normally for the missing day(s)

#### Scenario: Days cached under a different (prior) key — engine build proceeds

- GIVEN all days exist in storage but under a code_hash from a prior build
- WHEN `_build_chunk` is invoked with the current canonical key
- THEN engine construction and replay proceed (key mismatch forces rebuild)

---

### Requirement CR-2: Range-by-Range Build Driver With Provenance Validation

A cross-platform Python driver MUST build one date range at a time. On range completion,
it MUST write an atomic done-marker that records `warmup_days`, `chunk_days`, and the
continuation policy as `warmup_before_from`.

On relaunch, the driver MUST skip a range only when all of the following hold:

- marker hashes and range identity match the current invocation;
- marker schema, warmup, chunk, and continuation values match the current invocation;
- every referenced day artifact exists, is readable, and is not dead; and
- every referenced artifact's stored `warmup_days` and `chunk_start_day` provenance
  matches the range provenance recomputed from the marker configuration.

Any mismatch MUST invalidate the marker and rebuild the range. Worst-case re-work after
an unexpected kill MUST remain bounded to one range.

#### Scenario: Resume after kill mid-range

- GIVEN range R1 is done-marked and R2 was in progress when the process was killed
- WHEN the driver relaunches with the same configuration
- THEN R1 is skipped; R2 is retried from the start; R3+ has not been started

#### Scenario: Clean run marks all ranges

- GIVEN no done-markers exist for any configured range
- WHEN the driver runs to completion without error
- THEN each range is processed exactly once and its done-marker is written atomically

#### Scenario: Different warmup invalidates a marker

- GIVEN a range marker was written with `warmup_days=14`
- WHEN the driver relaunches with `warmup_days=21`
- THEN marker validation returns false and the range is rebuilt

#### Scenario: Marker persists build provenance

- GIVEN a range completes successfully
- WHEN its done-marker is inspected
- THEN it contains `warmup_days`, `chunk_days`, and `warmup_before_from`

#### Scenario: Out-of-band artifact overwrite invalidates a marker

- GIVEN a marker records `warmup_days=60`
- AND one referenced day artifact was overwritten with `warmup_days=0`
- WHEN the driver validates the marker
- THEN validation returns false and the range is rebuilt

#### Scenario: Matching per-artifact provenance remains valid

- GIVEN every referenced day artifact matches the marker's warmup and chunk-start provenance
- WHEN the driver validates the marker
- THEN the provenance checks pass

---

### Requirement CR-3: Verify Gate Rejects Dead-But-Readable Days

Before writing the done-marker for any range, the driver MUST call
`check_nautilus_cache_coverage()` for that range AND perform a cache-vs-fresh spot-check
on at least one day. Coverage MUST treat a readable-but-dead day, as classified by
`is_dead_day()`, as uncovered. A failing gate MUST block the done-marker and record the
failure in `cache_status.json`. Rebuilding a dead day MUST either produce a non-dead
artifact or raise `CacheDeadDayError`; it MUST NOT silently persist another dead day or
loop indefinitely.

#### Scenario: Verify gate passes

- GIVEN all days in the range are cached, non-stale, non-dead, and a spot-check day matches fresh replay
- WHEN the verify gate runs after range completion
- THEN the done-marker is written atomically

#### Scenario: Verify gate fails

- GIVEN one day is absent from storage after replay completes
- WHEN `check_nautilus_cache_coverage()` runs for the range
- THEN the done-marker is NOT written
- AND the failure is recorded in `cache_status.json`

#### Scenario: Dead-but-readable day is uncovered

- GIVEN a requested day can be read but `is_dead_day()` returns true
- WHEN `check_nautilus_cache_coverage()` checks the range
- THEN that day is reported as uncovered
- AND the done-marker is blocked

#### Scenario: Rebuilt dead day converges

- GIVEN a dead-but-readable day is selected for rebuild
- WHEN the builder processes that day
- THEN it either produces a non-dead artifact or raises `CacheDeadDayError`
- AND it does not enter an infinite rebuild loop

---

### Requirement CR-4: Build Status Heartbeat

The builder MUST write `cache_status.json` atomically to the cache directory after each
chunk completes. The file MUST contain at minimum: `last_progress_utc`, `chunks_done`,
`chunks_total`, `days_cached`. A stalled build MUST be externally detectable by
inspecting `last_progress_utc`.

#### Scenario: Heartbeat updated after each chunk

- GIVEN a multi-chunk build where chunk N just completed
- WHEN `cache_status.json` is read by an external process
- THEN `chunks_done == N` and `last_progress_utc` reflects chunk N's finish time

---

### Requirement CR-5: Build Exit-Code Honesty

The sequential build path (`workers == 1`) MUST exit with code 1 when any chunk raises
an exception. Both sequential and parallel paths MUST count per-day failures (missing
aggTrades parquet OR per-day exception) and include the count in the build summary. The
process MUST exit with code 1 if any day-level failures occurred.

#### Scenario: Sequential chunk exception — exit 1

- GIVEN `workers == 1` and `_build_chunk` raises for one chunk
- WHEN the build process ends
- THEN the process exits with return code 1

#### Scenario: Missing parquet — reported and exit 1

- GIVEN one day has no aggTrades parquet file (either workers path)
- WHEN the build process ends
- THEN the summary reports >= 1 day-level failure and the exit code is 1

#### Scenario: Parallel path regression guard

- GIVEN `workers > 1` and one chunk fails
- WHEN the build process ends
- THEN the process exits with return code 1 (behavior unchanged from pre-fix)

---

### Requirement CR-6: Stale Chunk-Report Range Guard

Before folding a child report into honesty or failure counters, the range driver MUST
compare `report["range"]` with the range that was dispatched. A report for a different
range MUST count as missing and MUST NOT contribute its totals.

#### Scenario: Matching range folds normally

- GIVEN a child report names the dispatched range
- WHEN the driver folds the report
- THEN its counters are included normally

#### Scenario: Mismatched range counts as missing

- GIVEN a stale child report names a different range
- WHEN the driver attempts to fold it
- THEN `reports_missing` increases
- AND the stale report's totals are not folded

---

### Requirement CR-7: Driver Parity Pass-Through

The range driver MUST accept `--verify-parity` and repeated
`--verify-parity-strategy` values and MUST forward them to spawned child builds when
enabled. Verification MUST remain opt-in and OFF by default, leaving the child
invocation unchanged when the flag is absent.

#### Scenario: Parity flag is forwarded

- GIVEN the range driver is invoked with `--verify-parity`
- WHEN it creates a child build command
- THEN the child command contains `--verify-parity` and any requested strategy values

#### Scenario: Default child invocation is unchanged

- GIVEN the range driver is invoked without `--verify-parity`
- WHEN it creates a child build command
- THEN no parity-verification argument is added

---

### Requirement CR-8: Dead-Day-Aware Missing-Day Detection

`dates_missing_in_cache()` MUST classify a dead-but-readable day as missing so an
idempotent incremental build rebuilds it. A healthy day and a legitimate day with zero
snapshots MUST NOT be classified as dead.

#### Scenario: Dead-but-readable day counts as missing

- GIVEN a readable cache artifact whose snapshots satisfy `is_dead_day()`
- WHEN `dates_missing_in_cache()` checks the requested dates
- THEN the artifact's date is returned as missing

#### Scenario: Legitimate empty day does not count as missing

- GIVEN a readable cache artifact with zero snapshots
- WHEN `dates_missing_in_cache()` checks the requested dates
- THEN that date is not returned as missing
