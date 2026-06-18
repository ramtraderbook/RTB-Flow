# Tasks: Nautilus Cache Fidelity Fixes + Legacy Bridge Removal

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | PR1 ~60-90, PR2 ~150-200, PR3 ~110-150, PR4 ~110-140 (deletion-heavy) |
| 400-line budget risk | Low (per PR); without split: High |
| Chained PRs recommended | Yes |
| Suggested split | PR1 (A) -> PR2 (E+B) -> PR3 (C) -> PR4 (bridge removal) |
| Delivery strategy | auto-chain |
| Chain strategy | stacked-to-main |

Decision needed before apply: No
Chained PRs recommended: Yes
Chain strategy: stacked-to-main
400-line budget risk: Low

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | code_hash covers catalog_helpers.py (item A) | PR 1 | base=main; smallest, highest criticality, ships first |
| 2 | Atomic cache write + honest build report (items E+B) | PR 2 | base=main (after PR1 merges); both touch nautilus_cache.py/cache.py build+save path |
| 3 | One-level snapshot copy fix (item C) | PR 3 | base=main (after PR2 merges); cache.py different method, sequenced to avoid conflicts |
| 4 | Legacy bridge removal | PR 4 | base=main (after PR3 merges); independent files, could reorder earlier if desired |

Test runner: `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/...`

## PR1: Item A — code_hash covers catalog_helpers.py

- [x] 1.1 In `backend_nautilus/backtest/cache.py` `_compute_hash_for_backend_nautilus()` (lines 116-149), add `backend_nautilus/data/catalog_helpers.py` to the specific-file list. Keep `simulator.py`/`metrics.py` excluded.
- [x] 1.2 In `backend_nautilus/tests/test_catalog_helpers_included_in_code_hash.py` (new file), add `test_catalog_helpers_included_in_code_hash` mirroring the existing byte-mutation pattern (WS-B.5): mutate a byte in `catalog_helpers.py`, assert `code_hash` changes; assert mutating `simulator.py`/`metrics.py` does NOT change the hash.
- [x] 1.3 Verify: `... -m pytest backend_nautilus/tests/test_code_hash_expansion.py backend_nautilus/tests/test_catalog_helpers_included_in_code_hash.py -q` — 6 passed.
- [x] 1.4 Committed `fix(nautilus-cache): include catalog_helpers.py in code_hash for fidelity` on branch `fix/nautilus-cache-code-hash-catalog-helpers` (Closes spec item A, fidelity requirement "Code Hash Covers Catalog Helper Stream Inputs"). PR not yet opened — pending fresh-context review.

## PR2: Items E + B — atomic write + honest build report

- [x] 2.1 In `backend_nautilus/backtest/cache.py` `CacheStorage.save()`: write to a tmp file (`tempfile.mkstemp(dir=path.parent, ...)`), `flush()` + `os.fsync(fileno())` inside the gzip context, then `os.replace(tmp, path)`; `try/except` unlinks the tmp file on failure. Implemented as a shared `_atomic_write()` helper.
- [x] 2.2 Confirmed `save_empty()` delegates to `save()` so it inherits atomicity (no separate write path) — no change needed there.
- [x] 2.3 Defined `CacheBuildReport` dataclass in `backend_nautilus/backtest/nautilus_cache.py`: `days_requested:int, days_cached:int, days_skipped_missing_data:int, days_failed:int, errors:list[str]`, plus `is_complete` property. (Deviation from original field shape: used counts + `errors: list[str]` instead of `days_failed: list[str]` of day-strings, since multiple error messages per day were not needed and counts are simpler to assert on.)
- [x] 2.4 In `build_nautilus_cache()`: missing-parquet `continue` now logs `_log.warning(...)` and increments `report.days_skipped_missing_data`; per-day replay `except Exception: continue` now logs `_log.error(...)` (with `exc_info=verbose`) and records into `report.days_failed` + `report.errors`; `engine.end()` `except Exception: pass` now logs `_log.warning(...)` instead of silently swallowing.
- [x] 2.5 **Deviation**: kept `build_nautilus_cache()`'s return type as the legacy `tuple[int, int, float]` (existing callers in `test_batch_evaluator.py` and `test_cache_parity.py` unpack it positionally — changing it would break those call sites without prior task scope to update them). Instead added an **optional** `report: CacheBuildReport | None = None` keyword parameter that the function mutates in place when supplied. `scripts/build_cache_range_driver.py` does not call `build_nautilus_cache()` directly (it shells out to `build_cache_nautilus.py`, which has its own internal `_build_chunk`) and gates coverage via `check_nautilus_cache_coverage()` — confirmed no breakage, no caller update needed for this PR's scope.
- [x] 2.6 Created `backend_nautilus/tests/test_cache_atomic_write.py` (4 tests): successful save produces loadable file with no tmp leftovers; `pickle.dump` patched to raise mid-write leaves no file at the final path and no orphaned tmp; a failed save does not block a clean subsequent rebuild; `save_empty()` goes through the same atomic path.
- [x] 2.7 Created `backend_nautilus/tests/test_nautilus_cache_build_report.py` (5 tests): `CacheBuildReport` shape + `is_complete` semantics; `_scan_chunk_days()` helper correctly partitions found/missing days by parquet presence; missing-parquet days are logged at WARNING via the shared helper. (Exercises the day-scan/reporting logic directly rather than running a full Nautilus engine replay, since no real market-data fixtures were available in this environment — consistent with "no silent workarounds": the helper is the same code path the build loop now uses for its warning log.)
- [x] 2.8 Verify: `... -m pytest backend_nautilus/tests/test_cache_atomic_write.py backend_nautilus/tests/test_nautilus_cache_build_report.py backend_nautilus/tests/test_code_hash_expansion.py -q` → 13 passed. Regression sweep also run: `test_catalog_helpers_included_in_code_hash.py`, `test_cache_contract.py`, `test_cache_key_integrity.py`, `test_cache_chunk_skip.py`, `test_cache_range_driver.py` → 47 passed, 0 failed.
- [x] 2.9 Committed as two separate work-unit commits on branch `fix/nautilus-cache-atomic-write-honest-report` (stacked on PR1's `fix/nautilus-cache-code-hash-catalog-helpers`): `fix(nautilus-cache): atomic save via tmp+os.replace` and `fix(nautilus-cache): honest build reporting for skipped/failed days`. PR not opened yet — pending fresh-context review and PR1 merge (Closes spec items E "Atomic Cache Writes" and B "build_nautilus_cache() Reports Honest Day-Level Outcomes").

## PR2.5: Item B CLI gap — honest exit code for scripts/build_cache_nautilus.py

PR2 fixed `build_nautilus_cache()` (the in-process function used by
`test_batch_evaluator.py`/`test_cache_parity.py` and direct Python callers), but the
operator-facing CLI (`scripts/build_cache_nautilus.py`) is a *separate* implementation
with its own `_build_chunk()` that still silently `continue`d past missing-parquet days
and per-day replay exceptions, exiting 0 on a partial build. This PR2.5 closes that gap.

- [x] 2.5.1 In `scripts/build_cache_nautilus.py`, added `BuildChunkResult` dataclass
      (`days_cached, total_ticks, elapsed_seconds, days_skipped_missing_data, days_failed,
      errors, is_complete`) — subscriptable/iterable as the legacy 3-tuple for backward
      compatibility (`_build_chunk_worker` and any direct unpacking), plus a custom
      `__eq__` so existing `result == (0, 0, 0.0)` assertions in
      `test_cache_chunk_skip.py` keep working unmodified.
- [x] 2.5.2 `_build_chunk()`'s missing-parquet `continue` now logs `_log.warning(...)` and
      increments `result.days_skipped_missing_data`; the per-day replay
      `except Exception: continue` now logs `_log.error(..., exc_info=verbose)`, appends to
      `result.errors`, and increments `result.days_failed`.
- [x] 2.5.3 `_build_chunk_worker()` (multiprocessing path) propagates the two new counters
      back to `main()` alongside the existing `(label, elapsed, err, cached, ticks)` tuple.
- [x] 2.5.4 `main()`: both the sequential and parallel build loops now aggregate
      `total_skipped_missing` / `total_failed_days` across chunks, print a `[PARTIAL ...]`
      annotation per chunk when non-zero, and print an honest end-of-run summary
      (`PARTIAL BUILD.` vs `Done.`, with requested/cached/skipped/failed counts).
- [x] 2.5.5 Added `--allow-partial` CLI flag (existing `--force` was unrelated/kept as-is).
      A partial build (`days_skipped_missing_data > 0 or days_failed > 0`) now calls
      `sys.exit(1)` unless `--allow-partial` is passed; a clean full build still exits 0.
      The existing WS-B.4 chunk-failure exit(1) path is unchanged (it fires before the
      new partial-build check, on hard exceptions).
- [x] 2.5.6 Confirmed `scripts/build_cache_range_driver.py` is unaffected/consistent: it
      already has its own disk-truth safety net via `check_nautilus_cache_coverage()` in
      `_run_verify_gate()`, independent of the child's exit code — so a non-zero exit from
      the child (new behavior) simply triggers the driver's existing
      `Child build failed for {range} (exit code {returncode})` branch and the range is
      retried/reported, which is correct, more honest behavior than before (previously a
      partial child build with missing-parquet skips could exit 0 and only get caught by
      the verify gate's coverage check after the fact — both layers are now aligned).
- [x] 2.5.7 New test file `backend_nautilus/tests/test_build_cache_nautilus_cli_honesty.py`
      (5 tests, written RED-first): missing-parquet days counted; per-day replay exception
      counted; clean all-cached skip-guard result has zero skips/failures; `main()` exits
      non-zero on a partial build; `main()` with `--allow-partial` exits 0 despite skips.
- [x] 2.5.8 Verify: `... -m pytest backend_nautilus/tests/test_build_cache_nautilus_cli_honesty.py backend_nautilus/tests/test_cache_chunk_skip.py backend_nautilus/tests/test_cache_range_driver.py -q` → 13 passed. Regression sweep: `test_cache_atomic_write.py test_nautilus_cache_build_report.py test_cache_contract.py test_cache_key_integrity.py test_code_hash_expansion.py test_catalog_helpers_included_in_code_hash.py` → 39 passed, 0 failed.
- [x] 2.5.9 Committed `fix(nautilus-cache): non-zero exit + honest summary for partial CLI cache build` on branch `fix/nautilus-cache-cli-honest-exit` (stacked on PR2's `fix/nautilus-cache-atomic-write-honest-report`). PR not opened — pending fresh-context review.

## PR2-Remediation: Fresh adversarial review findings on PR2 (Items E + B)

A fresh adversarial review of PR2 (branch `fix/nautilus-cache-cli-honest-exit`)
confirmed 2 CRITICAL + 2 WARNING findings against `build_nautilus_cache()` in
`backend_nautilus/backtest/nautilus_cache.py`. The Item E atomic-write fix and
the CLI (`scripts/build_cache_nautilus.py`) honesty fix were NOT touched — only
findings inside `build_nautilus_cache()` itself.

- [x] R.1 (CRITICAL 1) `build_nautilus_cache()` no longer requires an opt-in
      `report=` kwarg to surface honest counts — it now returns a
      `CacheBuildReport` BY DEFAULT. `CacheBuildReport` is tuple-unpackable
      (`__iter__`/`__getitem__`/`__len__`/`__eq__`) as the legacy
      `(days_cached, total_ticks, elapsed_seconds)` 3-tuple, so every existing
      caller that destructures the return value positionally
      (`test_cache_parity.py:220`, `test_batch_evaluator.py:194,300,361`)
      keeps working unmodified. A direct caller now gets honest counts without
      relying on an external coverage gate (cache-resilience/spec.md line 9).
- [x] R.2 (CRITICAL 2) Fixed warmup-day accounting. Root cause was TWO bugs:
      (a) the day-loop's missing-parquet/failed-day counting did not exclude
      chunk-injected warmup days (indices `< save_start`) from the report
      counters; (b) `save_start = warmup_days if warmup_days and len(chunk) >
      warmup_days else 0` was ALSO wrong on its own — for chunk 1 (`i == 0`,
      no warmup ever injected), if the chunk's own requested slice happened to
      be longer than `warmup_days`, real requested days were misclassified as
      "warmup" and silently excluded from BOTH caching and counting. Fixed by
      tracking `chunk_warmup_counts` explicitly per chunk (0 when no warmup
      was injected, else the real `warmup_days` value) instead of inferring
      it from chunk length. Added
      `test_build_nautilus_cache_excludes_warmup_days_from_report_counters`
      (multi-chunk, warmup-day-missing-parquet + requested-day-missing-parquet)
      which caught bug (b) — initial run reported `days_cached=2` instead of
      the expected `3`, exposing the pre-existing `save_start` bug.
- [x] R.3 (WARNING 3) Build loop now calls `_scan_chunk_days()` for the
      requested-range slice of each chunk (single source of truth for the
      missing-parquet check + WARNING log), instead of reimplementing the
      filesystem check inline. The helper's existing tests
      (`test_scan_chunk_days_reports_missing_parquet`,
      `test_scan_chunk_days_all_present`,
      `test_missing_parquet_logged_at_warning`) now exercise the exact code
      path the production loop uses.
- [x] R.4 (WARNING 4) Renamed `CacheBuildReport` fields to match
      `cache-resilience/spec.md` exactly: `days_requested` -> `days_attempted`,
      `days_skipped_missing_data` -> `days_skipped_missing_parquet`. Updated
      `test_nautilus_cache_build_report.py` references accordingly.
- [x] R.5 (SUGGESTION, fd-leak nit) Reviewed `CacheStorage._atomic_write()` —
      `tmp_fd` is opened via `os.fdopen(tmp_fd, "wb")` as a context manager, so
      it is closed even if `pickle.dump()` raises inside the `with` block.
      Confirmed NO fd leak exists; no change made (the nit was based on a
      misreading of the existing code).
- [x] R.6 Test-first: added
      `test_build_nautilus_cache_excludes_warmup_days_from_report_counters`
      and `test_build_nautilus_cache_returns_honest_report_by_default` to
      `test_nautilus_cache_build_report.py`, plus
      `test_cache_build_report_unpacks_as_legacy_3_tuple`. Confirmed RED
      against pre-fix code (manual review: `report=` kwarg did not exist by
      default, and `_scan_chunk_days`/day-loop did not exclude warmup days),
      then GREEN after the fix.
- [x] R.7 Verify: `... -m pytest backend_nautilus/tests/test_nautilus_cache_build_report.py backend_nautilus/tests/test_cache_atomic_write.py backend_nautilus/tests/test_code_hash_expansion.py backend_nautilus/tests/test_cache_range_driver.py -q` -> 21 passed. `test_cache_parity.py`/`test_batch_evaluator.py` (real Nautilus engine + real data, slow) run separately — see apply-progress for full output.
- [x] R.8 Committed on branch `fix/nautilus-cache-cli-honest-exit` (same branch
      as the consolidated PR2 stack — no new branch). No Co-Authored-By.

## PR3: Item C — one-level snapshot copy fix

- [ ] 3.1 Add module-level helper `snapshot_registry_values(store) -> dict` in `backend_nautilus/backtest/cache.py`: `{k: (list(v) if isinstance(v, list) else dict(v) if isinstance(v, dict) else v) for k, v in store.items()}`.
- [ ] 3.2 Use the helper in `CacheWriter.snapshot()` (cache.py lines 260-266) instead of the current shallow reference copy.
- [ ] 3.3 Use the same helper in `BarSnapshotActor.on_bar()` (`backend_nautilus/indicators/bar_snapshot_actor.py` lines 31-33).
- [ ] 3.4 Optionally refactor `nautilus_cache_evaluator.py` `_feed_snapshot()` (lines 238-242) to call the same shared helper for symmetry (no behavior change there — it already does one-level copy).
- [ ] 3.5 Remove/correct the misleading "S5 WON'T-FIX" docstring referencing the shallow-copy limitation in `cache.py`.
- [ ] 3.6 Create `backend_nautilus/tests/test_cache_snapshot_isolation.py`: publish a list value into the registry, capture a snapshot via `CacheWriter.snapshot()`, mutate the original list afterward, assert the captured snapshot's list is unaffected. Add equivalent case for `BarSnapshotActor.on_bar()`.
- [ ] 3.7 Verify: `... -m pytest backend_nautilus/tests/test_cache_snapshot_isolation.py -v`
- [ ] 3.8 Commit `fix(nautilus-cache): isolate snapshot copies from post-capture mutation`; open PR3 targeting main, base=after PR2 merged (Closes spec item C "Captured Cache Snapshots Are Immune to Post-Capture Mutation").

## PR4: Legacy bridge removal

- [x] 4.1 Deleted `backend_nautilus/backtest/legacy_cache_bridge.py` entirely (`git rm`). Confirmed nothing in legacy `backend/` depended on it before deletion.
- [x] 4.2 In `scripts/run_backtest_nautilus.py`: removed the `--use-indicator-cache` argparse option (was lines ~198-201) and its full handling branch (was lines ~1340-1462, ending at `return`). Verified the block was a fully self-contained top-level `if` (siblings `args.use_nautilus_cache` and the fresh-replay full-path code each have their own independent `if`/`return`), so removal did not disturb surrounding control flow.
- [x] 4.3 Removed all `--use-indicator-cache` / `legacy_indicator_bridge` mentions from `docs/NAUTILUS_BACKTESTER_USAGE.md` (options table, cache-modes table, rules list, example section 5 "Legacy bridge evaluation" deleted entirely + renumbered sections 6-8 -> 5-7, result_class table, API field docs, frontend cache-mode dropdown doc line).
- [x] 4.4 Repo-wide grep (`rg -n "legacy_cache_bridge|LegacyCacheBridge|run_cached_backtest|use.indicator.cache|use_indicator_cache"`) — zero hits for the deleted import/class/function; only remaining hits are (a) the API's intentional 400-rejection code + `RunBody.use_indicator_cache` field (kept so the API returns a clean 400, not a 422) + updated test assertions in `test_api_backtest.py`, and (b) unrelated generic-string-literal usages of `"legacy_indicator_bridge"` in `test_run_backtest_nautilus.py` (`_annotate_result_class`/`_classify_result` test fixtures, not bridge-dependent) and `frontend/NautilusPanel.jsx` (UI label branch for an already-impossible cache_source value) — both out of this PR's exact scope and verified harmless/unaffected by the deletion.
- [x] 4.5 Verified `--help` parses cleanly: `... scripts/run_backtest_nautilus.py --help` exits 0, lists `--use-nautilus-cache`/`--cache-dir`/`--catalog-dir`/`--planner-mode` etc., and does NOT list `--use-indicator-cache`.
- [x] 4.6 Verify: `python -m pytest backend_nautilus/tests/test_api_backtest.py -q` (backend venv, has FastAPI) -> 43 passed. Broader sweep `... -m pytest backend_nautilus/tests/ -k "not determinism and not cache_parity and not batch_evaluator" -q` (Nautilus venv) run to confirm nothing else imports the deleted module — see apply-progress for full output.
- [x] 4.7 Committed `refactor(nautilus-cache): remove legacy indicator-cache bridge (CLI + API)` (code) + `docs(nautilus): remove legacy indicator-cache bridge usage from CLI docs` (docs) on branch `fix/nautilus-cache-remove-legacy-bridge` (stacked on PR3's `fix/nautilus-cache-snapshot-isolation`). Not pushed, no PR yet — pending fresh-context review per stacked-to-main chain.

## Chain-Close Gate (mandatory before final PR merges)

- [ ] 5.1 Run full determinism suite with the Nautilus venv: `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_backtest_determinism.py backend_nautilus/tests/test_determinism_nautilus_fill.py -v`
- [ ] 5.2 Confirm bit-exact metrics match pre-change baseline (same code + same data + same config -> identical output).
- [ ] 5.3 Confirm legacy `backend/` engine, old indicator cache (`scripts/build_cache_incremental.py`, `data/indicator_cache/`), and `scripts/run_backtest.py` remain untouched (git diff scope check).
- [ ] 5.4 Only after this gate passes, merge the final PR in the chain (PR4) to close the chain.
