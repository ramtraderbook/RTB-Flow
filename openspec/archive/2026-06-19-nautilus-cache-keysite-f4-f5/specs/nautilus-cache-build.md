# Spec Delta: Nautilus Cache Build — Key Site Unification, Metrics Persistence, Warmup-Aware Spot-Check

Capability: `nautilus-cache-build` (internal — backtest indicator cache build/verify pipeline under `backend_nautilus/backtest/` and `scripts/`).

This is an internal-correctness change set. No new or removed public capability; the requirements below describe invariants and behaviors that MUST hold after the change, sliced per PR per the proposal's 4-PR auto-chain.

---

## PR1 — Requirement R1: `_key_for` MUST route through `CacheKey.from_context()`

### Requirement: Single source of truth for cache-key construction

`NautilusCacheStorage._key_for` MUST construct its `CacheKey` by calling `CacheKey.from_context(context, date=date)` instead of inline `CacheKey(...)` field-by-field construction. This closes the third (and last known) inline key-construction site, after the facade (`build_nautilus_cache`) and the CLI (`_build_chunk`) were already unified in the prior merged change.

The produced `CacheKey` and its `file_name()` MUST be byte-identical, for any `context` built via `resolve_nautilus_cache_context()`, to the key that the pre-refactor inline construction produced. No on-disk cache filename may change as a result of this PR.

#### Scenario: Byte-identical key for a fixed context and date

- **Given** a `CacheContext` returned by `resolve_nautilus_cache_context(code_hash=...)` with the current canonical `engine_order_hash`
- **And** a fixed `date` string
- **When** `NautilusCacheStorage()._key_for(date)` is called before and after the refactor
- **Then** `file_name()` of the resulting `CacheKey` is identical in both cases
- **And** all fields (`date`, `symbol`, `code_hash`, `actor_plan_hash`, `execution_mode`, `engine_order_hash`) are identical in both cases

#### Scenario: `_key_for` delegates to `from_context` (structural guarantee)

- **Given** `NautilusCacheStorage._key_for` is invoked
- **When** the call is inspected (e.g. via a spy/mock on `CacheKey.from_context`)
- **Then** `CacheKey.from_context` is called exactly once, with the resolved `context` and `date`
- **And** no field of `CacheKey` is constructed by `_key_for` via direct keyword arguments outside of `from_context`'s own implementation

This scenario exists specifically to catch a future fourth inline key-construction site by structural assertion, not just output equality — output equality alone could coincidentally pass even if a new inline site reintroduces drift.

#### Scenario: `engine_order_hash` becomes explicit instead of an implicit default

- **Given** a context whose `engine_order_hash` matches the dataclass field's `default_factory` value (the current canonical hash)
- **When** `_key_for` builds the key via `from_context`
- **Then** the resulting `engine_order_hash` is explicitly taken from `context.engine_order_hash`
- **And** is not silently filled in by `CacheKey`'s own default-factory fallback

---

## PR2 — Requirement R2: CLI build MUST persist a durable `cache_build_report.json`

### Requirement: Durable per-invocation build report

A single-shot CLI invocation of `scripts/build_cache_nautilus.py` (i.e. run directly, not necessarily through the range driver) MUST write a `cache_build_report.json` file to the cache directory upon completion (success, partial failure, or graceful stop), containing the existing honesty counters that are already computed in-memory:

- `days_attempted`
- `days_cached`
- `days_skipped_missing_parquet`
- `days_failed`
- `errors`
- `total_ticks`
- `elapsed_seconds`

The write MUST use the existing atomic tmp-file + `os.replace()` pattern already established in `build_cache_range_driver.py::_write_status` — never a direct non-atomic write — so a killed/crashed process cannot leave a half-written or corrupt report file.

The write MUST happen only in the CLI (`scripts/build_cache_nautilus.py`), not inside the test-only facade `build_nautilus_cache` in `backend_nautilus/backtest/nautilus_cache.py`. The facade keeps zero filesystem side effects beyond what it already has (the cache files themselves), per its existing test-only/compatibility contract.

The existing `BuildChunkResult` / `CacheBuildReport` iterable 3-tuple back-compat contract (`__iter__`, `__getitem__`, `__len__`) MUST remain intact — this PR is additive only.

#### Scenario: Report file survives process exit and is file-read verifiable

- **Given** a CLI build run over a date range containing at least one day with a missing source parquet
- **When** the CLI process completes (normally or with partial failures) and exits
- **Then** a `cache_build_report.json` file exists on disk at the expected cache-directory path
- **And** reading that file directly from disk (not from the in-memory return value) shows `days_skipped_missing_parquet == 1`
- **And** all other honesty counters in the file match the in-memory `CacheBuildReport` values at completion

#### Scenario: Atomic write — no partial/corrupt report file

- **Given** the report-writing code path
- **When** the write is inspected
- **Then** it writes to a temporary file first and calls `os.replace()` to move it into place
- **And** never writes directly to the final `cache_build_report.json` path in a single non-atomic operation

#### Scenario: Facade has no new filesystem side effects

- **Given** `build_nautilus_cache()` (the test-only facade) is called directly, without going through the CLI
- **When** the call completes
- **Then** no `cache_build_report.json` file is written by the facade itself
- **And** existing facade unit tests that assert on the in-memory `CacheBuildReport` without a populated cache directory continue to pass unmodified

#### Scenario: Back-compat 3-tuple contract preserved

- **Given** a `CacheBuildReport` or `BuildChunkResult` instance produced after this change
- **When** it is unpacked via `__iter__`, indexed via `__getitem__`, or measured via `__len__`
- **Then** the behavior is identical to before this change (existing callers relying on tuple-style access are unaffected)

---

## PR3 — Requirement R3: Driver MUST aggregate the CLI report into its own status/marker

### Requirement: Range-driver aggregation without field loss

`scripts/build_cache_range_driver.py` MUST aggregate the per-chunk `cache_build_report.json` honesty counters (as produced by PR2) into its existing `cache_status.json` and done-marker JSON outputs, across all chunks/children it orchestrates for a range.

This aggregation MUST NOT remove, rename, or change the meaning of any field that `cache_status.json` or the done-marker already persist today (e.g. `code_hash`, `actor_plan_hash`, `engine_order_hash`, `days_cached`). New aggregated fields are additive.

If a chunk's `cache_build_report.json` is missing or unreadable (e.g. an older CLI binary that predates PR2, or a chunk that crashed before writing it), the driver MUST degrade gracefully — it MUST NOT crash the overall driver run, and MUST report the gap (e.g. via a null/omitted aggregate or a logged warning) rather than silently fabricating zero counts that could be mistaken for "no errors occurred."

#### Scenario: Driver aggregates counters across multiple chunks

- **Given** a range driver run spanning 3 chunks, each producing a `cache_build_report.json` with its own honesty counters
- **When** the driver run completes
- **Then** `cache_status.json` (or the done-marker) contains aggregated totals (e.g. summed `days_failed`, summed `total_ticks`) across all 3 chunks
- **And** all pre-existing fields (`code_hash`, `actor_plan_hash`, `engine_order_hash`, `days_cached`) remain present and correctly populated as before this change

#### Scenario: Missing per-chunk report degrades gracefully

- **Given** one chunk's `cache_build_report.json` is missing on disk (simulating a crash before write, or an out-of-date CLI)
- **When** the driver aggregates results
- **Then** the driver run does not raise an unhandled exception
- **And** the aggregated output for that chunk's contribution is explicitly marked as unavailable (not silently reported as zero/clean)

---

## PR4 — Requirement R4: `spot_check_day_against_fresh` MUST be warmup-aware

### Requirement: Warmup-correct spot-check replay window

`spot_check_day_against_fresh` (in `backend_nautilus/backtest/cache_verify.py`) MUST replay a leading warmup window before the sample day when comparing against a cached snapshot that was itself built with cross-day warmup, so that warmup-dependent indicators (e.g. `imbalance_buy_percentile_5m`) do not produce false-positive mismatches.

The function MUST read the `warmup_days` value used at build time from the per-day cache metadata (already stored at build time per `nautilus_cache.py`/`build_cache_nautilus.py`), and MUST replay the window `[day - warmup_days, day]`, discarding all pre-day snapshots and comparing only the same-day snapshots against the cached values.

The cold chunk-0 first day (which by `chunk_with_warmup`'s rule has no warmup) MUST remain spot-checkable without requiring any warmup replay — i.e. `warmup_days == 0` for that day is a valid, correctly-handled case, not an error.

`scripts/build_cache_range_driver.py::_run_verify_gate` MUST pass the correct (metadata-derived) `warmup_days` value to `spot_check_day_against_fresh` for whatever sample day it selects, instead of relying on the function's default.

This requirement changes the observable PASS/FAIL behavior of the `--spot-check` CLI flag: days that previously false-failed due to unreplayed warmup context now correctly PASS. A genuinely corrupt cached day MUST still FAIL — the fix corrects the comparison's input (replay window), not its sensitivity to real mismatches.

This is a read-only verification path: it MUST NOT write to, mutate, or rebuild any existing on-disk cache file.

#### Scenario: Warmup-built day no longer false-fails

- **Given** a cached day built as part of a non-first chunk, with cross-day warmup applied at build time (`warmup_days > 0` recorded in its metadata)
- **And** that cached day contains a warmup-dependent indicator value (e.g. a non-None `imbalance_buy_percentile_5m`)
- **When** `spot_check_day_against_fresh` is run against that day using the metadata's recorded `warmup_days`
- **Then** the spot-check reports PASS (no `SpotCheckError` raised) for that indicator

#### Scenario: Cold chunk-0 day remains spot-checkable warmup-free

- **Given** the first day of chunk 0 of a range (no warmup applied at build time, `warmup_days == 0` in its metadata)
- **When** `spot_check_day_against_fresh` is run against that day
- **Then** the function replays with no leading warmup window
- **And** the spot-check reports PASS when the cache content is correct, without requiring any warmup replay

#### Scenario: Genuinely corrupt cached day still fails

- **Given** a cached day whose stored snapshot has been deliberately corrupted/altered (a value injected that does not match a correct rebuild, independent of warmup)
- **When** `spot_check_day_against_fresh` is run against that day with the correct warmup window applied
- **Then** the spot-check reports FAIL (`SpotCheckError` raised), proving the fix does not mask real mismatches — only removes the warmup-induced false positive

#### Scenario: Driver passes the correct warmup window to the spot-check

- **Given** `build_cache_range_driver.py::_run_verify_gate` selects a sample day for verification
- **When** it invokes `spot_check_day_against_fresh`
- **Then** it passes the `warmup_days` value read from that day's cache metadata, not the function's bare default
- **And** the resulting PASS/FAIL verdict reflects the warmup-aware comparison described above

#### Scenario: `--spot-check` behavior change is documented

- **Given** an operator who has run `--spot-check` before this change and observed intermittent false failures near chunk boundaries
- **When** this change ships
- **Then** the documented behavior change states: previously, any non-cold sample day could false-fail due to unreplayed warmup context; after this change, the same days correctly PASS, and the read-only nature of the check (no cache mutation) is unchanged

---

## Acceptance Invariants (apply to all four requirements)

- **Zero change to cached values.** No requirement above alters what gets written to, or read as correct from, an existing on-disk cache file's payload.
- **Zero change to cache-key bytes or on-disk filenames.** R1's `from_context()` routing is byte-identical; R2/R3 are additive observability files alongside (not replacing) existing cache files; R4 is read-only.
- **Determinism preserved (bit-exact).** Backtest replay determinism (`backend/tests/test_backtest_determinism.py` equivalent guarantees in `backend_nautilus/`) is unaffected by any of R1-R4.
- **R2/R3 are additive observability only.** No existing field, return type, or iterable contract is removed or altered.
- **R4 is read-only verification.** No write/mutation path to the cache is introduced or changed.
