# Delta for Cache Resilience

## ADDED Requirements

### Requirement: build_nautilus_cache() Reports Honest Day-Level Outcomes

`build_nautilus_cache()` MUST track and report `days_attempted`, `days_cached`, `days_skipped_missing_parquet`, and `days_failed` counts, independent of any downstream coverage-gate caller (e.g. `build_cache_range_driver.py`). A missing aggTrades parquet for a requested day MUST increment `days_skipped_missing_parquet` and be logged, not silently `continue`. An exception during tick/bar conversion or engine replay for a day MUST increment `days_failed`, log the exception with the offending date, and MUST NOT be swallowed by a bare `except: pass`. `engine.end()` cleanup failures MUST be logged at minimum (debug level acceptable) rather than silently passed.

A caller invoking `build_nautilus_cache()` directly (bypassing the range driver) MUST receive the same honest counts — the function itself MUST NOT rely on an external coverage gate to surface partial-build state.

#### Scenario: Missing parquet is counted and logged, not silently skipped

- GIVEN a requested day has no aggTrades parquet file on disk
- WHEN `build_nautilus_cache()` processes that day
- THEN `days_skipped_missing_parquet` increments by 1
- AND a log entry identifies the missing day
- AND the day is NOT silently `continue`-d without any trace

#### Scenario: Per-day exception is counted and logged, not swallowed

- GIVEN a day's aggTrades parquet is malformed and raises during tick/bar conversion or engine replay
- WHEN `build_nautilus_cache()` processes that day
- THEN `days_failed` increments by 1
- AND the exception (or its message/type) is logged with the offending date
- AND the function does NOT use a bare `except: pass` or `except Exception: continue` without recording the failure

#### Scenario: engine.end() cleanup failure is logged, not silently passed

- GIVEN `engine.end()` raises during day-level cleanup
- WHEN `build_nautilus_cache()` handles that cleanup call
- THEN the exception is logged (at minimum debug level)
- AND the function does NOT use a bare `except: pass`

#### Scenario: A partial build is never reported as complete

- GIVEN a build run where at least one day was skipped or failed
- WHEN `build_nautilus_cache()` returns its summary
- THEN `days_attempted` MUST equal `days_cached + days_skipped_missing_parquet + days_failed`
- AND the summary MUST surface `days_skipped_missing_parquet > 0` or `days_failed > 0` to the caller (return value and/or log), not present the build as fully successful

#### Scenario: Clean build with no missing or failing days

- GIVEN every requested day has valid aggTrades parquet and replays without exception
- WHEN `build_nautilus_cache()` completes
- THEN `days_cached == days_attempted` and `days_skipped_missing_parquet == 0` and `days_failed == 0`

### Requirement: Atomic Cache Writes

`CacheStorage.save()` and `save_empty()` MUST write cache artifacts atomically: write to a temporary file in the same directory as the canonical path, then `os.replace()` the temp file onto the canonical path. An interrupted write (process kill, crash, OOM) MUST NOT leave a partial or corrupt file visible at the canonical path. `exists()` MUST report `False` for a canonical path where no complete write has finished, so an incremental rebuild does not skip a day that was never successfully cached.

#### Scenario: Interrupted write leaves no file at the canonical path

- GIVEN a cache write to a canonical path is interrupted before the atomic rename completes
- WHEN `CacheStorage.exists()` is checked for that canonical path afterward
- THEN it returns `False`
- AND no partial or corrupt file is visible at the canonical path

#### Scenario: Successful write is visible only after rename completes

- GIVEN a cache write completes without interruption
- WHEN `CacheStorage.exists()` is checked for that canonical path
- THEN it returns `True`
- AND `load()` successfully deserializes the complete artifact

#### Scenario: A previously corrupted file does not block a clean rebuild

- GIVEN a canonical path previously held a corrupt/truncated file from a pre-fix interrupted write
- WHEN a rebuild targets that same canonical path using the atomic write path
- THEN the temp-file-then-replace sequence overwrites the corrupt file
- AND the resulting canonical path holds a valid, loadable artifact

#### Scenario: save_empty() is also atomic

- GIVEN `save_empty()` is invoked for a day with no qualifying data
- WHEN the write is interrupted before completion
- THEN `exists()` returns `False` for that canonical path, identical to the `save()` behavior

#### Scenario: Atomic rename works cross-platform

- GIVEN the cache write path runs on Windows (`os.replace` semantics, not `os.rename`)
- WHEN a temp file is renamed onto an existing canonical path
- THEN the rename succeeds atomically without raising, because `os.replace()` is used (not `os.rename()`, which fails on Windows when the target exists)
