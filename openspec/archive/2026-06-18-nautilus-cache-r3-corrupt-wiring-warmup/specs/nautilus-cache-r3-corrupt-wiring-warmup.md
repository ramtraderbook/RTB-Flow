# Spec: nautilus-cache-r3-corrupt-wiring-warmup

**Change:** `nautilus-cache-r3-corrupt-wiring-warmup`
**Project:** rtb-flow-v1.0
**Status:** delta spec (post-change MUST-be-true requirements)

This is a delta spec: it describes the behavior that MUST hold once F1-F6 are applied. It does not prescribe implementation; design/tasks own the HOW.

---

## F1 — CLI chunk-0 warmup boundary (fidelity)

### Requirements

- **R1.1** `scripts/build_cache_nautilus.py::_chunk_days` MUST NOT prepend warmup days to chunk index `0`. Warmup days MUST only be prepended to chunks with index `i > 0`.
- **R1.2** For chunk `0`, the set of dates fed to indicator warmup/replay MUST be exactly `[date_from, date_to]` for that chunk — identical to a fresh, unwarmed `[date_from, date_to]` replay over the same window, and identical to `backend_nautilus/backtest/nautilus_cache.py::build_nautilus_cache`'s chunk-0 behavior (the existing correct reference implementation).
- **R1.3** `--dry-run` output MUST report the correct warmup-day count per chunk (`0` for chunk 0, `warmup_days` for chunk `i > 0`) rather than inferring it from `len(chunk) > warmup_days`.
- **R1.4** The `save_from` dispatch logic MUST select the first non-warmup date of each chunk using the same explicit per-chunk warmup-count tracking as R1.3 — not a length-based inference — so chunk 0's `save_from` is always its first requested date.

### Acceptance Scenarios

**Scenario 1.1 — chunk 0 gets no warmup prefix**
- Given `warmup_days=14` and a chunked date range where chunk 0 covers `[2026-01-01, 2026-01-30]`
- When `_chunk_days` builds chunk 0
- Then chunk 0 contains exactly the dates `[2026-01-01, 2026-01-30]` with zero warmup days prepended

**Scenario 1.2 — chunk i>0 still gets warmup prefix**
- Given the same configuration, chunk 1 covers `[2026-01-31, 2026-03-01]`
- When `_chunk_days` builds chunk 1
- Then chunk 1 contains `warmup_days` (14) leading days prepended before `2026-01-31`, matching the pre-existing behavior of `nautilus_cache.py`

**Scenario 1.3 — chunk-0 cache matches fresh replay**
- Given chunk 0 is built and cached as in Scenario 1.1
- When a fresh replay is run directly over `[2026-01-01, 2026-01-30]` with no warmup
- Then the cached indicator values for every date in chunk 0 are bit-exact/identical to the fresh replay's values for the same dates

**Scenario 1.4 — `--dry-run` reports correct per-chunk warmup**
- Given the same chunked range
- When `--dry-run` is invoked
- Then the printed plan shows `0` warmup days for chunk 0 and `warmup_days` for chunk `i > 0`, matching the actual dates passed to `_chunk_days`

**Scenario 1.5 — `save_from` dispatch is correct for chunk 0**
- Given chunk 0 has zero warmup days
- When the dispatcher computes `save_from` for chunk 0
- Then `save_from` equals chunk 0's first requested date (`2026-01-01`), not an index computed via `len(chunk) > warmup_days` inference

---

## F2 — Corrupt cache files never crash, never count as cached (integrity/honesty)

### Requirements

- **R2.1** `CacheStorage.load()` MUST NOT raise an unhandled exception when the underlying artifact is corrupt/unreadable (per the existing `_is_corrupt` readability contract). It MUST return `None` in that case, using the same contract already used for missing/stale files.
- **R2.2** `check_nautilus_cache_coverage()` MUST report a date backed by a corrupt artifact as **uncovered**, not raise/crash, when scanning a date range that includes one.
- **R2.3** `dates_missing_in_cache()` MUST treat a corrupt-but-present artifact as **missing** (eligible for rebuild), not as cached.
- **R2.4** "Corrupt" for the purposes of R2.1-R2.3 MUST mean unreadable/unpicklable payload ONLY (the existing `_is_corrupt` contract). These requirements MUST NOT introduce any new hard-reject based on `warmup_days` value or schema version — a valid-but-low-warmup or valid-but-old-schema file MUST continue to load successfully and MUST NOT be classified as corrupt.
- **R2.5** Existing `warmup_days=0` fixture suites and `test_cache_warmup_visibility.py`'s no-hard-reject contract MUST remain green and unmodified in behavior.

### Acceptance Scenarios

**Scenario 2.1 — `load()` returns `None` for a corrupt file**
- Given a cache artifact at a known key whose payload is truncated/unpicklable
- When `CacheStorage.load(key)` is called
- Then it returns `None` (no exception propagates) and an ERROR-level log entry is emitted noting the corrupt path

**Scenario 2.2 — coverage check reports corrupt date as uncovered**
- Given a date range where one date's cache artifact is corrupt and the rest are valid
- When `check_nautilus_cache_coverage(date_from, date_to)` is called
- Then it completes without raising, and the corrupt date appears in the "uncovered"/missing set of the result while the other valid dates appear as covered

**Scenario 2.3 — incremental build rebuilds a corrupt day**
- Given a corrupt-but-present artifact exists for a date already "in" the cache directory
- When `dates_missing_in_cache(...)` is called for a range including that date
- Then that date is included in the returned missing-dates list (eligible for rebuild), not silently skipped

**Scenario 2.4 — valid-but-low-warmup file is NOT misclassified as corrupt**
- Given a syntactically valid, fully readable cache artifact built with `warmup_days=0`
- When `load()`, `check_nautilus_cache_coverage()`, and `dates_missing_in_cache()` process that file
- Then none of them classify it as corrupt; it loads/counts as a normal cached/valid entry, and `test_cache_warmup_visibility.py` continues to pass unmodified

**Scenario 2.5 — downstream callers stop crashing**
- Given a corrupt artifact is present in the range scanned by the `/api/cache/nautilus-status` route, the Generator preflight check, or `build_cache_range_driver.py` Stage 1
- When any of those call paths execute (directly or transitively via `check_nautilus_cache_coverage`/`load`)
- Then none of them raise an unhandled exception; the corrupt date is surfaced as uncovered/missing in their respective outputs

---

## F3 — `check_integrity` reports the complete picture (debuggability)

### Requirements

- **R3.1** `check_integrity()` MUST scan every file in the target directory/range before raising any exception — it MUST NOT stop scanning at the first detected mismatch.
- **R3.2** If one or more `engine_order_hash` mismatches are found during the scan, `check_integrity()` MUST raise exactly once, after the full scan, with an error that lists ALL mismatching dates/hashes found (not just the first).
- **R3.3** Files found to be corrupt during the same scan MUST also be included in the available reporting (alongside valid/stale/mismatch classification) rather than being discarded if a mismatch raise happens to occur first.
- **R3.4** `check_integrity()` MUST remain fail-loud: if any mismatch exists, it still raises `CacheIntegrityError` (this requirement is about completeness of the report, not suppressing the failure).

### Acceptance Scenarios

**Scenario 3.1 — single mismatch still raises (regression check)**
- Given a directory with exactly one file whose `engine_order_hash` does not match the expected hash
- When `check_integrity()` is called
- Then it raises `CacheIntegrityError` mentioning that file's hashes (existing behavior preserved)

**Scenario 3.2 — multiple mismatches raise once with full list**
- Given a directory with three files, two of which have mismatching `engine_order_hash` values and one corrupt file
- When `check_integrity()` is called
- Then it scans all three files, raises `CacheIntegrityError` exactly once, and the exception/report includes both mismatching dates (not only the first one encountered) plus a note of the corrupt file found in the same pass

**Scenario 3.3 — no mismatches, no raise**
- Given a directory where all files are valid (or some valid, some stale, none corrupt or mismatching)
- When `check_integrity()` is called
- Then it completes without raising and reports the valid/stale classification as before

---

## F4 — Spot-check replays with matching warmup and cleans up its engine (debuggability)

### Requirements

- **R4.1** `spot_check_day_against_fresh` MUST replay the comparison day using the SAME warmup prefix (number of leading days) that the cached day under test was originally built with — it MUST NOT replay cold (zero warmup) when the cache was built with `warmup_days > 0`.
- **R4.2** Only the snapshots for the target day MUST be compared between cached and fresh values; warmup-prefix days are for indicator state priming only and MUST NOT be included in the comparison.
- **R4.3** The Nautilus engine instance created for the spot-check MUST be torn down (disposed/reset, per the engine's correct teardown API) in a `finally` block, so that an engine is released even when the comparison raises a `SpotCheckError` or any other exception.
- **R4.4** Callers of `spot_check_day_against_fresh` (including `scripts/build_cache_range_driver.py`) MUST be updated to pass the warmup configuration through; `--spot-check` MUST remain opt-in/off-by-default (no change to default CLI behavior).

### Acceptance Scenarios

**Scenario 4.1 — warmup-dependent indicator does not false-mismatch**
- Given a cached day built with `warmup_days=14` and an indicator that depends on accumulated history (e.g. a weekly VWAP or rolling percentile)
- When `spot_check_day_against_fresh` is invoked for that day with the correct warmup configuration
- Then the fresh replay's value for that indicator on the target day matches the cached value (no false mismatch caused by missing warmup)

**Scenario 4.2 — engine is cleaned up on success**
- Given a spot-check that completes with no mismatch
- When `spot_check_day_against_fresh` returns
- Then the engine created for the replay has been disposed/reset (no resource leak)

**Scenario 4.3 — engine is cleaned up on failure**
- Given a spot-check where the cached and fresh values genuinely differ (real mismatch)
- When `spot_check_day_against_fresh` raises `SpotCheckError`
- Then the engine created for the replay was still disposed/reset before the exception propagated (verified via the `finally` path executing)

---

## F5 — Cache evaluator surfaces drops and eval failures (debuggability)

### Requirements

- **R5.1** `_feed_snapshot` MUST NOT silently discard a `registry.set(...)` failure with a bare `except Exception: pass`. Each failed `registry.set` call MUST be counted and logged at a visible level (at least once per run/summary, not necessarily once per occurrence, to avoid log spam).
- **R5.2** The count of dropped `registry.set` failures MUST be surfaced via the function's return value or an equivalent metrics/summary channel — not only buried in logs.
- **R5.3** `strategy._evaluate(ts_ms)` failures MUST be logged at a level visible without enabling `--verbose`/DEBUG (at minimum WARNING), while still not producing unbounded per-snapshot log spam across a multi-day/multi-thousand-snapshot run.
- **R5.4** These changes MUST NOT alter any indicator value, signal output, or evaluation result — they are observability-only.

### Acceptance Scenarios

**Scenario 5.1 — forced `registry.set` failure is counted and visible**
- Given a snapshot whose payload causes one `registry.set(key, value)` call to raise
- When `_feed_snapshot` processes that snapshot
- Then the drop is counted (visible in the function's return/metrics) and a log entry at WARNING or higher is emitted, gated to avoid one log line per occurrence in bulk runs

**Scenario 5.2 — `_evaluate` failure is visible without `--verbose`**
- Given `strategy._evaluate(ts_ms)` raises during processing of a snapshot
- When that failure occurs with default (non-DEBUG) logging configured
- Then a log entry describing the failure appears at WARNING level or higher (not silently swallowed at DEBUG only)

**Scenario 5.3 — no change to indicator/signal output**
- Given a normal run with no forced failures
- When `_feed_snapshot`/`_evaluate` execute as before
- Then indicator values and signal outputs are bit-identical to pre-change behavior (regression check via existing fidelity/parity tests)

---

## F6 — Dead `CacheReader`/`feed_to_registry` removed (trust)

### Requirements

- **R6.1** `CacheReader` and `feed_to_registry` in `backend_nautilus/backtest/cache.py` MUST be removed, UNLESS a production caller is discovered during implementation, in which case the unit bug (passing seconds instead of milliseconds to `_evaluate`) MUST be fixed instead of removing the code.
- **R6.2** The stub test `test_cache_parity.py::test_cache_reader_matches_fresh_snapshot_replay_at_1e10` MUST be removed (or retargeted to validate the real production path) since it validates only stub-internal consistency, not real parity.
- **R6.3** The sibling test `test_cache_vs_fresh_replay_end_to_end_3days_at_1e10`, which validates real parity via the production path (`evaluate_from_nautilus_cache`), MUST remain and continue to pass — it is the authoritative parity test after this change.

### Acceptance Scenarios

**Scenario 6.1 — dead code removed, no production caller broken**
- Given a repo-wide search confirms zero production callers of `CacheReader`/`feed_to_registry`
- When the class and function are removed from `cache.py`
- Then no production code path fails to import or run, and the test suite (excluding the removed stub test) passes

**Scenario 6.2 — real parity test remains authoritative**
- Given the stub test is removed
- When the test suite runs `test_cache_vs_fresh_replay_end_to_end_3days_at_1e10`
- Then it passes and remains the sole parity-validating test for cache-vs-fresh replay equivalence

**Scenario 6.3 — escape hatch if a caller is found**
- Given implementation discovers an undocumented production caller of `feed_to_registry`
- When that caller is found
- Then `feed_to_registry`'s timestamp unit bug (seconds vs. milliseconds) MUST be fixed to pass milliseconds to `_evaluate`, matching the production contract in `yaml_signal_strategy.py`, instead of removing the function

---

## Cross-cutting requirements

- **R-X1 (fidelity gate)** The project's full determinism/fidelity test suite (`backend/tests/test_backtest_determinism.py` plus the Nautilus determinism suite) MUST pass at least once before this change is considered complete, since F1 touches cache-build fidelity.
- **R-X2 (no scope creep)** None of F1-F6 MUST alter `snapshot_copy` depth, SCREENING-metadata semantics, pickle/security posture, ADR-0008, or any legacy `backend/` code — all changes are confined to `backend_nautilus/` and `scripts/`.
- **R-X3 (no unification)** This change MUST NOT attempt to unify the two parallel chunk/warmup implementations (`scripts/build_cache_nautilus.py` vs `backend_nautilus/backtest/nautilus_cache.py`) — it patches the confirmed divergence (F1) only.

---

## Assumptions (spec-level, forced by proposal ambiguity)

- **A1 (F4 engine teardown API):** the exact Nautilus `BacktestEngine` teardown call (`dispose()` vs `reset()` vs both) is left to design/implementation to confirm against the installed `nautilus_trader` version; R4.3 is worded as "torn down, per the correct teardown API" rather than naming a specific method.
- **A2 (F5 surface channel):** R5.2 allows either a return-value field or an equivalent metrics/summary channel for the drop count; design/tasks should pick one concrete mechanism.
- **A3 (F1 test fixture):** R1.1-R1.5 do not mandate synthetic vs. real-parquet fixtures; a synthetic, fast fixture is preferred per the proposal's stated risk concern but is a design/tasks decision, not a spec constraint.
