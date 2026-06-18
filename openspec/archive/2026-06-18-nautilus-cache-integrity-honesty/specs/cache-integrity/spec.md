# Cache Integrity Specification

## Purpose

Ensure the Nautilus indicator-cache integrity checker and skip-guard surface
corruption and engine-order mismatches loudly instead of swallowing them, and
that hash derivation fails loud on environment faults instead of degrading to
a collidable constant. No change to valid/stale classification for readable
files, and no warmup/schema hard-reject is introduced.

## Requirements

### Requirement: Corrupt Cache File Surfaced by Integrity Check

`CacheStorage.check_integrity()` MUST classify every cache file under one of
three states: valid, stale, or corrupt. A file that raises during read (e.g.
unreadable `.pkl.gz`, decompression failure, unpickling failure) MUST be
placed in a dedicated `corrupt` list and MUST be logged at ERROR level with
the file path and exception. It MUST NOT be silently dropped via a bare
`continue`, and it MUST NOT appear in the `valid` or `stale` lists.

#### Scenario: Readable file is classified valid or stale (unchanged)

- GIVEN a cache file that reads successfully and matches the current key
- WHEN `check_integrity()` runs
- THEN the file appears in the `valid` list
- AND it does not appear in `stale` or `corrupt`

#### Scenario: Corrupt file is surfaced, not dropped

- GIVEN a cache file whose bytes are truncated/corrupted such that reading raises an exception
- WHEN `check_integrity()` runs
- THEN the file appears in the `corrupt` list
- AND an ERROR log entry is emitted containing the file path and the exception
- AND the file does NOT appear in `valid` or `stale`

#### Scenario: Sole caller consumes the corrupt list

- GIVEN `scripts/benchmark_nautilus_cache.py` calls `check_integrity()`
- WHEN a corrupt file is present among the scanned cache files
- THEN the caller's output reflects the corrupt count/list
- AND the caller does not crash or silently ignore it

### Requirement: Engine-Order Hash Propagated Through the Public Wrapper

`NautilusCacheStorage.check_integrity()` MUST pass the current
`engine_order_hash` (derived the same way callers derive it for cache-key
resolution) to the inner integrity check, so the C3 actor-order guard is
active through this public entry point.

#### Scenario: Actor-order mismatch raises through the wrapper

- GIVEN a cache file was written under a prior actor execution order
- AND the current `engine_order_hash` differs from the one recorded in the file's key
- WHEN `NautilusCacheStorage.check_integrity()` is called
- THEN it MUST raise `CacheIntegrityError`

#### Scenario: Matching actor order does not raise

- GIVEN a cache file's recorded `engine_order_hash` matches the current one
- WHEN `NautilusCacheStorage.check_integrity()` is called
- THEN it MUST NOT raise `CacheIntegrityError` for that file
- AND the file is still classified into valid/stale/corrupt per its other key fields

### Requirement: Skip-Guard Detects Corrupt-but-Present Artifacts

The build skip-guard MUST NOT treat an existing filename as sufficient proof
of a usable cache artifact. It MUST perform a lightweight readability check
(reusing the corrupt-detection primitive) before treating a day as already
cached. A corrupt-but-present file MUST be treated as NOT present, causing
the day to be rebuilt. This requirement MUST NOT impose any `warmup_days` or
schema minimum on read — the existing no-hard-reject contract for
`warmup_days=0` reads MUST be preserved unchanged.

#### Scenario: Corrupt-but-present file is rebuilt, not skipped

- GIVEN a cache file exists on disk for a requested day but is corrupt
- WHEN the build skip-guard evaluates that day
- THEN the day is NOT treated as already cached
- AND the engine build/replay proceeds for that day
- AND a log entry records the corrupt file was detected and will be rebuilt

#### Scenario: Valid existing file is still skipped (unchanged)

- GIVEN a cache file exists and reads successfully under the current key
- WHEN the build skip-guard evaluates that day
- THEN the day is treated as already cached and the engine build is skipped

#### Scenario: warmup_days=0 read path is not hard-rejected (regression guard)

- GIVEN a cache built and read with `warmup_days=0`
- AND the artifact is readable (not corrupt)
- WHEN the skip-guard or `check_nautilus_cache_coverage()` evaluates it
- THEN it MUST NOT be rejected for lacking warmup or for any schema-minimum reason
- AND this scenario's outcome MUST match `test_cache_warmup_visibility`'s documented contract

### Requirement: Fail-Loud Engine-Order Hash Derivation

`_engine_order_hash()` MUST raise an exception when it cannot import or
derive `FULL_ACTOR_ORDER` from the actor planner. It MUST NOT catch that
failure and substitute a constant or empty payload as a fallback hash.

#### Scenario: Successful derivation (unchanged)

- GIVEN the actor planner module imports successfully and exposes `FULL_ACTOR_ORDER`
- WHEN `_engine_order_hash()` is called
- THEN it returns the hash derived from the actual actor order payload

#### Scenario: Import/derivation failure raises instead of degrading

- GIVEN the actor planner import raises (e.g. broken install, missing module)
- WHEN `_engine_order_hash()` is called
- THEN it MUST raise (propagate or re-raise) the failure
- AND it MUST NOT return `sha256(b"")[:16]` or any other constant fallback hash
