# Cache Build Resilience Specification

## Purpose

Ensure the Nautilus indicator-cache build is idempotent on resume, observable during
stalls, and honest about failures. No evaluation output or indicator values change.

## Requirements

| ID | Requirement | Level |
|----|-------------|-------|
| CR-1 | Chunk-level skip guard before engine construction, via canonical key resolver | MUST |
| CR-2 | Range-by-range Python driver with atomic done-markers; skip marked ranges on relaunch | MUST |
| CR-3 | Verify gate (`check_nautilus_cache_coverage` + spot-check) before writing done-marker | MUST |
| CR-4 | `cache_status.json` heartbeat written atomically after each chunk | MUST |
| CR-5 | Sequential path exits 1 on chunk exception; both paths report and exit 1 on day-level failures | MUST |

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

### Requirement CR-2: Range-by-Range Build Driver

A cross-platform Python driver MUST build one date range at a time. On range completion
it MUST write an atomic done-marker (manifest file). On relaunch, the driver MUST skip
any range for which a done-marker already exists. Worst-case re-work on unexpected kill
MUST be bounded to one range.

#### Scenario: Resume after kill mid-range

- GIVEN range R1 is done-marked and R2 was in progress when the process was killed
- WHEN the driver relaunches with the same configuration
- THEN R1 is skipped; R2 is retried from the start; R3+ has not been started

#### Scenario: Clean run marks all ranges

- GIVEN no done-markers exist for any configured range
- WHEN the driver runs to completion without error
- THEN each range is processed exactly once and its done-marker is written atomically

---

### Requirement CR-3: Verify Gate Before Range Done-Marker

Before writing the done-marker for any range, the driver MUST call
`check_nautilus_cache_coverage()` for that range AND perform a cache-vs-fresh spot-check
on at least one day. A failing gate MUST block the done-marker and record the failure in
`cache_status.json`.

#### Scenario: Verify gate passes — done-marker written

- GIVEN all days in the range are cached, non-stale, and a spot-check day matches fresh replay
- WHEN the verify gate runs after range completion
- THEN the done-marker is written atomically

#### Scenario: Verify gate fails — done-marker blocked

- GIVEN one day is absent from storage after replay completes
- WHEN `check_nautilus_cache_coverage()` runs for the range
- THEN the done-marker is NOT written
- AND the failure is recorded in `cache_status.json`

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
