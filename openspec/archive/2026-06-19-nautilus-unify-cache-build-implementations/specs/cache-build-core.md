# Spec Delta: Unified Nautilus Cache-Build Core

**Change:** `nautilus-unify-cache-build-implementations`
**Project:** rtb-flow-v1.0
**Phase:** spec

This is a delta spec: it describes what MUST be true of the cache-build pipeline
AFTER this change is applied. It does not prescribe internal class/function names
beyond what is necessary to make requirements testable and to match the proposal's
named slices (PR1–PR4).

---

## Scope

Affected components:
- `backend_nautilus/backtest/nautilus_cache.py::build_nautilus_cache()` (facade)
- `scripts/build_cache_nautilus.py::_build_chunk()`, `_chunk_days()`, `main()` (CLI)
- `backend_nautilus/backtest/cache.py` (`CacheKey`, `CacheStorage`, `CacheContext`)
- A new shared core module (location decided at design time; proposal suggests
  `backend_nautilus/backtest/cache_build_core.py`)

Out of scope (do not touch, per proposal non-goals):
- NautilusTrader engine internals
- legacy `backend/` engine
- `build_registry_and_actors()` (live-trading actor-build path)
- CLI external argv contract / exit codes
- `snapshot_copy`, SCREENING mode, ADR-0008, pickle format

---

## Requirement: Single shared chunk/warmup math (PR1)

The system MUST provide exactly one module-level implementation of:
- date range enumeration for a `[from, to]` request
- splitting the enumerated dates into chunks (chunk-days boundary logic)
- warmup-day prefix injection per chunk, including the chunk-0 guard
  (no warmup prefix injected before the very first chunk, `i > 0`)
- the `is_warmup_day` gate (a date counts as warmup, not requested-range, when
  it falls in the injected warmup prefix)
- per-chunk warmup-day counts

Both `build_nautilus_cache()` (facade) and `scripts/build_cache_nautilus.py`
(`_build_chunk` and `main()`) MUST call this shared implementation. Neither MAY
contain its own copy of date enumeration, chunk-splitting, or warmup-injection
arithmetic after this change.

`scripts/build_cache_nautilus.py::_chunk_days()` MUST remain importable as a
thin re-export/wrapper so that `test_chunk_warmup_boundary.py` continues to pass
without modification to that test file.

All shared functions used by `_build_chunk_worker` (the spawned Windows
multiprocessing worker) MUST be:
- module-level (no closures, no bound methods on non-picklable objects)
- picklable
- free of circular imports against `scripts.build_cache_nautilus`

### Scenario: Chunk/warmup output is byte-identical to current behavior

- **Given** a date range `[from, to]` and a `chunk_days`/`warmup_days` configuration
  identical to a configuration exercised by an existing test or manual run today
- **When** the shared chunk/warmup function computes chunks and warmup-day sets
- **Then** the resulting chunk boundaries, per-chunk date lists, and per-chunk
  warmup-day sets are identical to what the current (pre-change) facade and CLI
  implementations independently produce for the same input

### Scenario: Chunk-0 has no injected warmup prefix

- **Given** the first chunk (`i == 0`) of a multi-chunk build
- **When** the shared chunk/warmup function builds that chunk's day list
- **Then** no warmup-day prefix is injected before it (the guard `i > 0` holds)

### Scenario: Both builders call the same function, not duplicated logic

- **Given** the shared core module
- **When** inspecting `build_nautilus_cache()` and `_build_chunk()`/`main()`
- **Then** both call the same shared function object (same fully-qualified name)
  for date enumeration, chunking, and warmup injection — neither defines its own
  parallel implementation

### Scenario: CLI multiprocessing workers can still pickle and call shared functions

- **Given** `main()` dispatches chunks to a `multiprocessing.Pool` of workers on
  Windows
- **When** a worker imports and calls the shared chunk/warmup functions
- **Then** the import succeeds with no circular-import error and the function
  pickles/unpickles cleanly across the process boundary

---

## Requirement: Unified report shape (PR2)

The system MUST expose one set of field names, used consistently by both the
facade's report dataclass and the CLI's chunk-result dataclass, for:
- `days_attempted`
- `days_cached`
- `days_skipped_missing_parquet`
- `days_failed`

The two dataclasses MAY remain distinct types (chunk-scoped result vs.
whole-range report is an acknowledged real semantic difference), but the field
names above MUST be identical across both types. A shared base
dataclass/mixin is the preferred mechanism but is not mandated by this spec.

Old/divergent field names (e.g. `days_skipped_missing_data` on the CLI side)
MAY be kept as a back-compat alias (property or `__getattr__`) but MUST NOT be
the canonical name used internally going forward.

The honesty contract MUST be preserved exactly:
- warmup days (days in the injected warmup prefix) MUST be excluded from all
  requested-range counters (`days_attempted`, `days_cached`,
  `days_skipped_missing_parquet`, `days_failed`) — they are accounting-invisible
  to the caller's requested range
- a partial build (any `days_failed > 0` or `days_skipped_missing_parquet > 0`
  within the requested range) MUST still result in a non-zero process/function
  exit signal (CLI exit code, or facade raising/returning a failure indicator) —
  partial success MUST NOT be reported as full success

The existing positional 3-tuple unpacking contract relied on by tests MUST
continue to work unchanged.

### Scenario: Same field names on both report types

- **Given** a successful build via the facade and an equivalent successful
  build via the CLI for the same date range
- **When** inspecting the resulting report objects
- **Then** both expose `days_attempted`, `days_cached`,
  `days_skipped_missing_parquet`, and `days_failed` with the same meaning and
  the same values for the same input

### Scenario: Warmup days never inflate or deflate requested-range counters

- **Given** a build request for range `[from, to]` with a non-zero
  `warmup_days` configuration that injects N warmup days into chunk 0
- **When** the build completes (facade or CLI)
- **Then** `days_attempted` equals the number of days in `[from, to]` only — the
  N warmup days are not counted in `days_attempted`, `days_cached`,
  `days_skipped_missing_parquet`, or `days_failed`

### Scenario: Partial build yields non-zero exit / failure signal

- **Given** a build where at least one requested day is missing source parquet
  data (`days_skipped_missing_parquet > 0`) while other days succeed
- **When** the build completes
- **Then** the CLI process exits with a non-zero exit code, and the facade
  raises or returns an explicit failure/partial indicator — neither path
  reports the run as a full success

### Scenario: Existing positional tuple consumers keep working

- **Given** an existing test that unpacks the build result as a 3-tuple
- **When** that test runs after this change
- **Then** the unpacking still works with the same positional meaning as before

---

## Requirement: Shared per-day replay loop with corrected `clear_data()` lifecycle (PR3)

The per-day replay loop body — `engine.add_data` → `sort_data` →
`snapper.clear` → `engine.run` → `engine.clear_data()` — MUST be implemented
once in the shared core and called by both the facade and the CLI chunk
builder. Neither caller may have its own copy of this sequence.

`engine.clear_data()` MUST execute in a `finally` block on BOTH the facade path
and the CLI path, so it always runs — even when `engine.run()` raises an
exception mid-chunk. This corrects the current CLI divergence (where
`clear_data()` is inside the `try` block and is skipped if `engine.run()`
raises, allowing stale engine state to leak into the next day's replay within
the same chunk).

A regression test capturing the CURRENT (pre-fix) CLI behavior MUST be added
BEFORE the fix is applied, so the divergence and its correction are both
documented in the test suite.

For the non-exception (happy) path, behavior MUST be unchanged: cached values
for a given day MUST remain bit-exact compared to pre-change output.

### Scenario: clear_data() runs even when engine.run() raises (CLI path, post-fix)

- **Given** a multi-day chunk being replayed by the CLI builder
- **And** `engine.run()` raises an exception while replaying day 2 of the chunk
- **When** the per-day replay loop handles that exception
- **Then** `engine.clear_data()` is called for day 2 before the exception
  propagates or before day 3 begins replaying
- **And** day 3's replay does not contain any stale state from day 2's engine

### Scenario: Regression test captures pre-fix CLI behavior

- **Given** the CLI implementation as it exists BEFORE the PR3 fix is applied
- **And** a forced exception during `engine.run()` mid-chunk
- **When** the pre-fix regression test runs against that pre-fix code
- **Then** the test demonstrates `clear_data()` is skipped (the bug is captured),
  establishing the baseline the fix must change

### Scenario: Happy-path cached values remain bit-exact after the fix

- **Given** a chunk build with no exceptions during replay
- **When** the build runs post-fix (shared core, `finally`-based `clear_data()`)
- **Then** the resulting cached values for every day in the chunk are
  bit-exact identical to the same build run pre-fix

### Scenario: Determinism and parity gates pass at chain close

- **Given** the full PR3 change (shared per-day replay loop + `clear_data()`
  fix) applied
- **When** `test_backtest_determinism.py`, `test_determinism_nautilus_fill.py`,
  and the e2e `test_cache_parity.py` (cache-vs-fresh-replay parity) are run
- **Then** all of them pass, with cache-vs-fresh-replay outputs bit-exact for
  the same date range

### Scenario: Facade and CLI share one replay-loop implementation

- **Given** the shared core module
- **When** inspecting the per-day replay call sequence used by
  `build_nautilus_cache()` and `_build_chunk()`
- **Then** both call the same shared function object — neither has an inlined
  copy of the `add_data`/`sort_data`/`snapper.clear`/`run`/`clear_data`
  sequence

---

## Requirement: Explicit CacheKey factory (PR4)

`backend_nautilus/backtest/cache.py` MUST expose an explicit factory (e.g. a
classmethod or module-level function) that constructs a `CacheKey` with
`engine_order_hash` passed explicitly, derived from the resolved
`CacheContext`. Both the facade and the CLI builder MUST use this factory at
their production call sites — neither MAY rely on the dataclass's
`default_factory` for `engine_order_hash` in production code.

The existing `field(default_factory=_engine_order_hash)` default on `CacheKey`
MUST remain unchanged (additive change only) so any test still constructing a
`CacheKey` without explicit `engine_order_hash` continues to work.

The `CacheKey` produced by the new factory for a given context MUST be
identical (all fields, including `engine_order_hash`) to the `CacheKey`
produced by today's CLI explicit-construction call site for the same context.

### Scenario: Both builders use the explicit factory

- **Given** the new `CacheKey` factory in `cache.py`
- **When** inspecting the `CacheKey` construction call sites in
  `build_nautilus_cache()` and `_build_chunk()`/`main()`
- **Then** both call the same factory function, passing `engine_order_hash`
  explicitly from the resolved `CacheContext`

### Scenario: Factory output matches today's CLI-constructed key

- **Given** an identical `CacheContext` and date
- **When** constructing a `CacheKey` via the new factory
- **Then** every field of the resulting `CacheKey`, including
  `engine_order_hash`, is identical to what today's CLI explicit-construction
  call site produces for the same inputs

### Scenario: Default factory still works for existing tests

- **Given** an existing test that constructs `CacheKey` without passing
  `engine_order_hash`
- **When** that test runs after this change
- **Then** `CacheKey.engine_order_hash` is still populated via the unchanged
  `default_factory`, and the test passes unmodified

---

## Requirement: Whole-change behavior preservation

Except for the PR3 `clear_data()` exception-path correction, this change MUST
NOT alter any cached value, determinism property, or external CLI contract
(argv parsing, exit codes consumed by `build_cache_range_driver.py`).

### Scenario: Cache artifacts are byte-identical pre/post change (non-exception paths)

- **Given** a fixed date range with no forced exceptions during replay
- **When** the cache is built before this change and again after this change
- **Then** the resulting cache artifacts (pickle/gzip files) are byte-identical

### Scenario: CLI external contract is unchanged

- **Given** `build_cache_range_driver.py` invoking
  `scripts/build_cache_nautilus.py` as a subprocess
- **When** the driver parses the CLI's argv usage and exit code after this
  change
- **Then** the argv contract and exit-code semantics are unchanged from before
  this change
