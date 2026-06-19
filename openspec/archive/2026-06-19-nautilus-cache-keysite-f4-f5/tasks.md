# Tasks: nautilus-cache-keysite-f4-f5

4 isolated, stacked-to-main PRs. Each is independently revertible. RED-first
tests per requirement (write the failing test before the implementation
change). All changes are read-only with respect to existing on-disk caches —
no cached value, key byte layout, or filename changes anywhere in this set.

Delivery strategy: `auto-chain` (already decided in proposal). Chain strategy:
`stacked-to-main` — each PR merges to main in order before the next starts.

---

## PR1 — R1: `_key_for` routes through `CacheKey.from_context`

Branch: `refactor/nautilus-cache-keysite-from-context`

**Context**: `CacheKey.from_context()` factory and its dedicated test file
(`backend_nautilus/tests/test_cache_key_from_context.py`) already exist from a
prior merged change. PR1 here is ONLY the remaining call-site swap at
`NautilusCacheStorage._key_for` (`backend_nautilus/backtest/nautilus_cache.py:73-81`),
which still builds `CacheKey(...)` inline instead of delegating — the 3rd
drift site identified in the proposal.

### Task 1.1 — RED: structural spy test proving `_key_for` delegates to `from_context`
- File: `backend_nautilus/tests/test_cache_key_from_context.py` (extend) or new
  `backend_nautilus/tests/test_key_for_delegates_from_context.py`.
- Test: monkeypatch/spy `CacheKey.from_context` (e.g. via `unittest.mock.patch.object`),
  call `NautilusCacheStorage()._key_for(date)`, assert `from_context` was called
  exactly once with `(context, date=date)` where `context` is the result of
  `resolve_nautilus_cache_context(...)`. This must FAIL against current
  `_key_for` (inline `CacheKey(...)` construction never calls `from_context`).
- Why structural, not output-equality: output-equality alone would not catch a
  future 4th inline `CacheKey(...)` construction; the spy enforces the
  delegation pattern itself.
- Run: `pytest backend_nautilus/tests/test_key_for_delegates_from_context.py -v`
  (or extended file) → expect FAIL (RED).

### Task 1.2 — RED: `file_name()` byte-equality lock
- Same file as 1.1.
- Test: build expected `CacheKey` via current inline style (explicit
  `engine_order_hash=context.engine_order_hash`) and via `from_context(context, date=date)`;
  assert `.file_name()` strings are identical. This locks T4.2 from the design
  (canonical `engine_order_hash` default makes both styles byte-identical today).
- Run same file → expect this one PASSES already (it's a property of
  `from_context`, not of `_key_for` yet) — only 1.1 should be RED at this point.

### Task 1.3 — GREEN: implement the swap
- File: `backend_nautilus/backtest/nautilus_cache.py:73-81`.
- Change:
  ```python
  def _key_for(self, date: str, code_hash: str | None = None) -> CacheKey:
      context = resolve_nautilus_cache_context(code_hash=code_hash or _code_hash())
      return CacheKey.from_context(context, date=date)
  ```
  Remove the inline `CacheKey(date=..., symbol=..., code_hash=..., actor_plan_hash=..., execution_mode=...)`
  construction entirely.
- Run task 1.1's test → expect PASS (GREEN).

### Gate 1 (must pass before PR1 merges)
```
.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_cache_key_from_context.py \
  backend_nautilus/tests/test_key_for_delegates_from_context.py \
  backend_nautilus/tests/test_cache_parity.py \
  backend_nautilus/tests/test_backtest_determinism.py \
  backend_nautilus/tests/test_determinism_nautilus_fill.py -v
```
Parallelizable: No — single file, single test addition. Sequential by nature (one PR).

---

## PR2 — R2: CLI `cache_build_report.json` sidecar

Branch: `feat/nautilus-cache-build-report-cli`
Depends on: PR1 merged (stacked).

### Task 2.1 — RED: report survives process exit (file-read assertion)
- File: new `backend_nautilus/tests/test_build_cache_report_persistence.py`.
- Test: invoke `scripts/build_cache_nautilus.py` `main()` (or its internal
  build function) against a tmp cache dir + tiny synthetic data range (reuse
  existing fixture pattern from `test_build_cache_nautilus_cli_honesty.py`).
  After the process/function returns, **read `cache_build_report.json` from
  disk as a fresh file open** (not from an in-memory return value) and assert:
  - `schema_version == 1`
  - `generated_at` is present and ISO-parseable
  - `range == {"from": ..., "to": ...}`
  - `symbol` matches
  - `counters` has `days_attempted`, `days_cached`, `days_skipped_missing_parquet`,
    `days_failed`, `total_ticks`
  - `elapsed_seconds` is a float >= 0
  - `errors` is a list
- Must FAIL initially: no such file is written today.
- Run: `pytest backend_nautilus/tests/test_build_cache_report_persistence.py -v` → RED.

### Task 2.2 — RED: atomic write (no partial file visible mid-write)
- Same file as 2.1.
- Test: patch `os.replace` to capture call args, assert the write path used
  `tempfile.mkstemp(dir=cache_dir, ...)` + `json.dump` + `os.replace(tmp, final)`
  — i.e. assert the final `cache_build_report.json` is never opened directly
  for writing (must go through a tmp file first). Mirror the existing
  `_write_status` pattern in `scripts/build_cache_range_driver.py:213-224`.
- Run same file → RED (no such write path exists yet).

### Task 2.3 — RED: facade has zero new FS side effects
- File: extend `backend_nautilus/tests/test_build_cache_nautilus_cli_honesty.py`
  or new assertion in 2.1's file.
- Test: call `build_nautilus_cache(...)` (the test-only facade in
  `backend_nautilus/backtest/nautilus_cache.py`) against a tmp cache dir,
  assert NO `cache_build_report.json` file is created in that dir afterward.
  This pins the design decision that ONLY the CLI (`build_cache_nautilus.py::main()`)
  and the driver write this sidecar — never the facade.
- Run → should PASS already (facade doesn't write it) — confirms the guard,
  not a RED test per se, but must be added BEFORE 2.4 changes the CLI so a
  future regression (someone adding the write to the facade) is caught.

### Task 2.4 — RED: 3-tuple back-compat preserved
- Same file as 2.1.
- Test: assert `BuildChunkResult` (scripts/build_cache_nautilus.py:105) still
  unpacks as a 3-tuple (`a, b, c = result`) and supports `__getitem__`/`__len__`
  exactly as before — i.e. this PR must not touch `BuildChunkResult`'s public
  contract, only add a NEW sidecar file derived from already-existing data.
  Reuse/extend existing `backend_nautilus/tests/test_build_chunk_result_alias.py`
  if coverage already exists; otherwise add the assertion here.
- Run → should PASS (regression guard against accidental contract break).

### Task 2.5 — GREEN: implement CLI sidecar write
- File: `scripts/build_cache_nautilus.py::main()` (around existing per-range
  build loop, near where `BuildChunkResult`/`CacheBuildReport`-equivalent
  counters are already accumulated, see line ~435 onward).
- Change: after the build loop completes (success or partial failure), construct
  the schema_version:1 dict from accumulated counters (`days_attempted`,
  `days_cached`, `days_skipped_missing_parquet`, `days_failed`, `total_ticks`,
  `elapsed_seconds`, `errors`), and atomically write it to
  `<cache_dir>/cache_build_report.json` using `tempfile.mkstemp(dir=cache_dir, prefix=".tmp_cache_build_report_", suffix=".json")`
  + `json.dump` + `os.replace` — duplicate the primitive locally in
  `build_cache_nautilus.py` (no import dependency on `build_cache_range_driver.py`,
  per design's explicit no-driver-module-dependency note).
- Run tasks 2.1 and 2.2's tests → expect PASS (GREEN).

### Gate 2 (must pass before PR2 merges)
```
.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_build_cache_report_persistence.py \
  backend_nautilus/tests/test_build_cache_nautilus_cli_honesty.py \
  backend_nautilus/tests/test_build_chunk_result_alias.py \
  backend_nautilus/tests/test_cache_parity.py \
  backend_nautilus/tests/test_backtest_determinism.py -v
```
Parallelizable with PR3 tests: No (PR3 depends on PR2's schema). Sequential.

---

## PR3 — R3: driver aggregates per-chunk reports into `cache_status.json`/marker

Branch: `feat/nautilus-cache-build-report-driver`
Depends on: PR2 merged (schema_version:1 contract from PR2 must exist).

### Task 3.1 — RED: multi-chunk aggregation
- File: new `backend_nautilus/tests/test_driver_report_aggregation.py` (or
  extend `backend_nautilus/tests/test_cache_range_driver.py` if it already
  covers `_run_child_build`/`_write_status`).
- Test: simulate 2-3 successful chunk subprocess runs, each producing its own
  `cache_build_report.json` in its chunk's cache dir (use tmp dirs, write
  synthetic schema_version:1 JSON files matching PR2's shape). Invoke the
  driver's aggregation step (new function, e.g. `_aggregate_chunk_reports`)
  and assert the resulting `cache_status.json` (written via existing
  `_write_status`, `scripts/build_cache_range_driver.py:213`) contains the
  SUM of `days_cached`, `days_failed`, `total_ticks`, etc. across all chunks,
  while preserving every existing field already written by `_write_status`
  today (no field removed/renamed).
- Must FAIL initially: no aggregation function exists yet.
- Run: `pytest backend_nautilus/tests/test_driver_report_aggregation.py -v` → RED.

### Task 3.2 — RED: graceful degradation on missing/unreadable chunk report
- Same file as 3.1.
- Test: simulate one chunk whose `cache_build_report.json` is missing (child
  process crashed before writing it) or contains invalid JSON. Assert the
  driver aggregation does NOT raise/crash the whole range build — it logs a
  warning, marks that chunk's counters as "unknown"/excludes them from the sum
  with a flag (e.g. `partial_aggregation: true` or similar additive field),
  and the overall `cache_status.json` write still succeeds for the other chunks.
- Must FAIL initially (no such graceful-degradation code path exists).
- Run same file → RED.

### Task 3.3 — RED (regression guard): facade still has zero FS write
- Reuse/extend Task 2.3's assertion — re-run it as part of this PR's gate to
  confirm PR3's driver changes did not introduce a facade-side write either.
  No new test file needed if 2.3 already lives in a shared honesty test file;
  otherwise duplicate the assertion in this PR's test file for isolation.

### Task 3.4 — GREEN: implement driver aggregation
- File: `scripts/build_cache_range_driver.py` (around `_run_child_build` at
  line 232 and the `_write_status` call sites at lines 386/407/416/etc.).
- Change: after each successful `_run_child_build` subprocess call, read that
  chunk's `<chunk_cache_dir>/cache_build_report.json` (PR2's contract). Fold
  its counters into a running aggregate dict. On missing/corrupt report, catch
  the read/parse exception, log a warning, and mark that chunk's contribution
  as unknown (do not let it abort the whole range). After all chunks process,
  merge the aggregate into the existing `status` dict passed to `_write_status`
  — additive fields only, no existing field renamed or removed.
- Run tasks 3.1 and 3.2's tests → expect PASS (GREEN).

### Gate 3 (must pass before PR3 merges)
```
.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_driver_report_aggregation.py \
  backend_nautilus/tests/test_cache_range_driver.py \
  backend_nautilus/tests/test_cache_parity.py \
  backend_nautilus/tests/test_backtest_determinism.py -v
```
Parallelizable: No — depends on PR2's merged schema. Sequential.

---

## PR4 — R4: warmup-aware `spot_check_day_against_fresh` (highest value)

Branch: `fix/nautilus-spot-check-warmup-aware`
Depends on: PR1-PR3 merged (stacked chain), but logically independent of
PR2/PR3's report schema — could theoretically run in parallel with PR2/PR3 if
branched off PR1 directly, but stacked-to-main chain strategy keeps it last
per the agreed PR order.

### Task 4.1 — RED: warmup-built day no longer false-fails
- File: new `backend_nautilus/tests/test_spot_check_warmup_aware.py`, mirroring
  the fake warm/cold discriminator pattern from
  `backend_nautilus/tests/test_warmup_boundary_fidelity.py`.
- Test: construct a synthetic `DayCache` whose `metadata["warmup_days"]` is a
  positive int (e.g. 14), simulate the "warm" indicator value (e.g.
  `imbalance_buy_percentile_5m` is non-`None`, requiring warmup history) in
  the cached snapshot. Inject a FAKE replay seam (same double-injection
  pattern as `test_warmup_boundary_fidelity.py` — fake `BacktestEngine`/`snapper`
  via `cache_build_core.replay_one_day`) that:
  - When called WITHOUT the warmup window (current buggy behavior: replays
    only `[day, day]`) → produces a "cold" snapshot (`imbalance_buy_percentile_5m is None`)
    that MISMATCHES the cached "warm" value → RED (current code's bug,
    proves the false-failure exists today).
  - When called WITH the correct `[day - warmup_days, day]` window (the fix)
    → produces a "warm" snapshot that MATCHES the cached value → GREEN.
- Must show RED against current `spot_check_day_against_fresh` (no
  `warmup_days` param, no window expansion) before the fix.
- Run: `pytest backend_nautilus/tests/test_spot_check_warmup_aware.py -v` → RED.

### Task 4.2 — RED: cold chunk-0 day stays warmup-free (no regression)
- Same file as 4.1.
- Test: synthetic `DayCache` with `metadata["warmup_days"] == 0` (chunk-0,
  cold-start day). Assert the window collapses to `[day, day]` exactly as
  today — no warmup replay attempted, existing cold-day comparison behavior
  unchanged byte-for-byte.
- Should PASS once 4.1's fix correctly reads `metadata["warmup_days"]` and
  branches on `== 0`; written RED-first alongside 4.1 to lock the boundary.

### Task 4.3 — RED: genuinely corrupt day still fails (no false negative introduced)
- Same file as 4.1.
- Test: synthetic `DayCache` with `metadata["warmup_days"] > 0`, but the fresh
  replay (even WITH the correct warmup window) produces a value that
  genuinely diverges from the cached value (simulate real corruption, not a
  cold-vs-warm artifact). Assert `SpotCheckError` is still raised. This proves
  the fix narrows the false-positive without widening a false-negative blind
  spot.
- Run same file → should PASS once a correct comparison-after-warmup-replay
  is implemented (i.e. failure detection logic untouched, only the window
  changes).

### Task 4.4 — RED: driver passes correct window / metadata-derived warmup_days
- File: extend `backend_nautilus/tests/test_cache_range_driver.py` or add to
  4.1's file.
- Test: call `_run_verify_gate` (scripts/build_cache_range_driver.py:263) with
  `--spot-check`, mock `spot_check_day_against_fresh`, assert it is invoked
  with a `warmup_days` kwarg derived from the SAMPLE DAY's own cache metadata
  (read via `CacheStorage.load(...).metadata["warmup_days"]`), NOT a silent
  `=0` default and NOT necessarily `args.warmup_days` (the CLI flag is only a
  fallback if metadata is absent/missing, per design).
- Must FAIL initially: `_run_verify_gate` today calls
  `spot_check_day_against_fresh(...)` without any `warmup_days` argument at all.
- Run → RED.

### Task 4.5 — GREEN: implement warmup-aware spot-check
- File: `backend_nautilus/backtest/cache_verify.py:47-244`
  (`spot_check_day_against_fresh`).
- Change:
  - Add `warmup_days: int = 0` parameter.
  - Read `day_cache.metadata.get("warmup_days", warmup_days)` to get the
    actual build-time value (metadata wins if present — exact value, no
    guessing) — see design note: "exact build-time value, no guessing."
  - If resolved `warmup_days <= 0` → window is `[day, day]` (unchanged cold
    behavior — Task 4.2's guard).
  - Else → compute the window `[day - warmup_days, day]` (calendar days),
    iterate days ascending, call `cache_build_core.replay_one_day(...)` once
    per day on the SAME engine instance (accumulating actor/indicator state
    across the window exactly like the real builders do), discard all
    snapshots from days strictly before `day`, and compare ONLY the final
    day's `fresh_snaps` against `cached_snaps` (the existing comparison logic
    at lines 198-243 is otherwise untouched).
  - Determinism-safe: this function still never WRITES to the cache — it only
    changes which snapshots are compared. No change to PASS/FAIL detection
    semantics for genuine corruption (Task 4.3's guard).
- File: `scripts/build_cache_range_driver.py:294-316` (`_run_verify_gate`,
  Stage 2 spot-check block).
- Change: before calling `spot_check_day_against_fresh`, load the sample day's
  `DayCache` metadata via `CacheStorage(cache_dir).load(key_for_sample_day)`
  (or equivalent existing helper) and extract `metadata.get("warmup_days")`.
  Pass it explicitly as `warmup_days=<metadata value>`. Fall back to
  `getattr(args, "warmup_days", 0)` only if metadata is absent (e.g. legacy
  cache predating this field).
- Run tasks 4.1, 4.2, 4.3, 4.4's tests → expect PASS (GREEN).

### Task 4.6 — Documentation: `--spot-check` behavior-change note
- File: `docs/NAUTILUS_BACKTESTER_USAGE.md` (Screening Benchmark Playbook
  section, or wherever `--spot-check` is currently documented).
- Change: add a short note that `--spot-check` previously could FALSE-FAIL on
  any day built with warmup history (most days except chunk-0 of each range)
  because the verify replay ignored warmup entirely; this is now fixed —
  `--spot-check` reads the day's own warmup metadata and replays the correct
  window before comparing. No CLI flag changes; behavior-only fix.

### Gate 4 (must pass before PR4 merges)
```
.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_cache_warmup_visibility.py \
  backend_nautilus/tests/test_warmup_boundary_fidelity.py \
  backend_nautilus/tests/test_spot_check_warmup_aware.py \
  backend_nautilus/tests/test_cache_range_driver.py \
  backend_nautilus/tests/test_backtest_determinism.py \
  backend_nautilus/tests/test_determinism_nautilus_fill.py -v
```
Parallelizable: No — stacked last per chain strategy, though logically
independent of PR2/PR3 schema (could be reordered to run right after PR1 if
chain strategy changes).

---

## Review Workload Forecast

| PR | Files touched (non-test) | Estimated changed lines (impl + new tests) | 400-line budget risk |
|----|---------------------------|----------------------------------------------|------------------------|
| PR1 | `nautilus_cache.py` (1 method, ~8 lines removed/replaced) | ~10 impl + ~60 test = **~70 lines** | Low |
| PR2 | `build_cache_nautilus.py` (new write block, ~40-60 lines) | ~60 impl + ~120 test = **~180 lines** | Low-Medium |
| PR3 | `build_cache_range_driver.py` (new aggregation fn + call sites, ~50-80 lines) | ~70 impl + ~150 test = **~220 lines** | Medium |
| PR4 | `cache_verify.py` (window logic, ~40-60 lines) + `build_cache_range_driver.py` (metadata read, ~15-25 lines) | ~80 impl + ~180 test (mirrors `test_warmup_boundary_fidelity.py` scale) + ~10 doc = **~270 lines** | Medium-High |

- **Chained PRs recommended**: Yes — already the agreed `auto-chain` /
  `stacked-to-main` delivery, and the forecast confirms it is warranted: PR3
  and PR4 individually approach but do not clearly exceed 400 lines; bundling
  any two PRs together (e.g. PR2+PR3, or PR3+PR4) would push comfortably past
  400 changed lines and lose the clean revert boundary the proposal explicitly
  wants (each PR independently revertible, PR3 depends only on PR2's schema,
  PR4 logically independent of PR2/PR3).
- **400-line budget risk per PR**: PR1 Low, PR2 Low-Medium, PR3 Medium, PR4
  Medium-High (PR4's test file mirrors the scale of the existing
  `test_warmup_boundary_fidelity.py`, which is the largest fidelity test in
  the suite — if it runs long, consider splitting Task 4.1-4.3 fake-engine
  scaffolding into a shared fixture/conftest to keep the diff lean).
- **Decision needed before apply**: No — delivery strategy (`auto-chain`,
  `stacked-to-main`) and PR boundaries are already fixed by the proposal/design
  and reconfirmed by this forecast; no PR exceeds the budget enough to force a
  mid-PR split decision. Proceed to `sdd-apply` PR1 first.

## Parallel vs Sequential Summary

All 4 PRs are **sequential** (stacked-to-main: PR1 → PR2 → PR3 → PR4) due to:
- PR2 depends on PR1 only for chain ordering (no functional dependency, but
  stacked chain means PR2 branches off PR1's merged commit).
- PR3 has a hard functional dependency on PR2's `schema_version:1` contract
  (reads the very JSON shape PR2 introduces).
- PR4 has no functional dependency on PR2/PR3 but is placed last per the
  agreed chain order; could be re-sequenced directly after PR1 if the team
  wants R4 (highest value per proposal) landed sooner — flag this as a
  scheduling option, not a blocker.

Within each PR, tasks are sequential (RED tests before GREEN implementation),
standard TDD ordering — no intra-PR parallelism recommended given the small
per-PR file counts (1-2 files each).
