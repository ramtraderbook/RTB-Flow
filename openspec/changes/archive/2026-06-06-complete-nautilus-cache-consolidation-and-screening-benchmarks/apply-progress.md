# Apply Progress — complete-nautilus-cache-consolidation-and-screening-benchmarks

## Status

Partial apply completed for Slice A (backend/CLI/cache contract). Core code and tests were implemented, but apply orchestration timed out before bookkeeping. Parent resumed manually, audited the diff, fixed one provenance blocker (`actor_plan_hash`/metadata lying for strategy-targeted builds), updated task checkboxes for completed implementation work, and recorded the remaining verify/archive gaps here.

## Structured Status Consumed

- `active_change`: `complete-nautilus-cache-consolidation-and-screening-benchmarks`
- `applyState`: `ready`
- `actionContext.mode`: `workspace-edit`
- `allowed_edit_roots`:
  - `backend_nautilus/backtest`
  - `backend_nautilus/tests`
  - `scripts/build_cache_nautilus.py`
  - `scripts/run_backtest_nautilus.py`
  - `openspec/changes/complete-nautilus-cache-consolidation-and-screening-benchmarks`
- `forbidden_edit_roots` respected:
  - `backend/`
  - `backend_nautilus/api/`
  - `frontend/`
  - live/execution/L2-depth areas
- Delivery decision: `size:exception` approved by maintainer/user.

## Completed Tasks / Checkbox Reconciliation

The following task groups are visibly marked `- [x]` in `tasks.md` and correspond to implemented work:

- Phase 0: `0.1`–`0.4`
- Phase 1: `1.1`–`1.6`
- Phase 2:
  - `2.1.1`–`2.1.6`
  - `2.2.1`, `2.2.3`
  - `2.3.1`–`2.3.4`
  - `2.4.1`–`2.4.4`
- Phase 3: `3.1`–`3.6`
- Phase 4: `4.1`–`4.5`
- Phase 5: `5.1`–`5.5`
- Phase 6: `6.1`–`6.7`
- Phase 7: `7.1`–`7.6`
- Phase 8: `8.1`, `8.3`
- Phase 9: `9.1`–`9.5`

## Files Changed

- `backend_nautilus/backtest/cache.py`
- `backend_nautilus/backtest/nautilus_cache.py`
- `backend_nautilus/backtest/nautilus_cache_evaluator.py`
- `backend_nautilus/tests/test_cache_contract.py` *(new)*
- `backend_nautilus/tests/test_run_backtest_nautilus.py`
- `scripts/build_cache_nautilus.py`
- `scripts/run_backtest_nautilus.py`
- `openspec/changes/complete-nautilus-cache-consolidation-and-screening-benchmarks/tasks.md`
- `openspec/changes/complete-nautilus-cache-consolidation-and-screening-benchmarks/apply-progress.md`

## What Was Implemented

### 1. Canonical cache contract activation

- `backend_nautilus/backtest/cache.py` is now the strict active cache contract.
- Default Nautilus-native cache directory is `data/nautilus_indicator_cache/btcusdt_precise`.
- Added/strengthened:
  - `CacheContractError`
  - `CacheMissError`
  - `CacheStaleError`
  - `CacheInvalidSnapshotError`
- Strict validation now covers:
  - `date`
  - `symbol`
  - `code_hash`
  - `actor_plan_hash`
  - `execution_mode`
  - `schema_version`
  - `source`
  - snapshot count/order validity
- Legacy simple filenames (`YYYY-MM-DD.pkl.gz`) are not accepted as Nautilus-native cache artifacts in the native cache dir.

### 2. Full-canonical actor-plan provenance fix

- The fresh audit found a real blocker: builder paths could compute a targeted actor plan while still labeling the cache as if it were full canonical.
- Fixed by making Slice A cache building use the **full canonical actor plan** for cache key + payload provenance.
- `--strategy` now remains metadata/operator hint only for this slice; it no longer weakens the cache contract into a misleading partial-plan artifact.
- `default_actor_plan_hash()` now hashes the same full canonical metadata used by `resolve_nautilus_cache_context()`.

### 3. `nautilus_cache.py` reduced to facade role

- `backend_nautilus/backtest/nautilus_cache.py` now delegates to canonical `CacheStorage` rather than maintaining an active divergent storage policy.
- `build_nautilus_cache()` persists canonical `DayCache` payloads with strict keys and metadata.

### 4. Builder/evaluator alignment

- `scripts/build_cache_nautilus.py` and `evaluate_from_nautilus_cache()` now align on the same native cache contract/path.
- Builder uses `BarSnapshotActor` snapshots at `5m_bar_close` boundaries rather than EOD-only screening artifacts.
- Builder dry-run and summary output now print canonical validation context:
  - symbol
  - execution mode
  - `code_hash`
  - `actor_plan_hash`
- Builder wording was corrected so cache is not described as strategy-specific reusable truth.

### 5. Evaluator hard-fail behavior and metadata

- `backend_nautilus/backtest/nautilus_cache_evaluator.py` loads full requested coverage through strict cache validation before any strategy replay starts.
- Hard-fails now occur for:
  - missing requested dates
  - stale cache key components
  - invalid/EOD-only snapshots
  - unsupported `execution_mode` (`nautilus_trade_fill` with native cache in Slice A)
- Successful cache metrics now expose:
  - `result_class=SCREENING`
  - `cache_source=nautilus_native`
  - `cache_stats.cache_mode=nautilus_native`
  - `requested_dates`
  - `validated_dates`
  - `cache_dir`
  - `code_hash`
  - `actor_plan_hash`
  - `execution_mode`
  - `schema_version`
  - `validation_status`
  - `result_usage=SCREENING_ONLY_FRESH_NAUTILUS_REPLAY_REQUIRED`

### 6. CLI guardrails

- `scripts/run_backtest_nautilus.py` exposes/passes `--cache-dir` for `--use-nautilus-cache`.
- Cache-mode + `nautilus_trade_fill` now fails clearly before output generation in Slice A.
- `--use-indicator-cache` remains separate and keeps `cache_source=legacy_indicator_bridge`.

## TDD Cycle Evidence

| Task group | RED | GREEN | TRIANGULATE | REFACTOR |
|---|---|---|---|---|
| Cache contract tests (`test_cache_contract.py`) | New tests were added to encode missing-day, stale-key, invalid-boundary, native-dir, metadata, mixed-provenance behavior. The original apply run timed out before preserving full RED transcript. | `14 passed` after implementation and actor-plan provenance fix. | Positive path + stale + missing + invalid-boundary + legacy/native coexistence covered. | Follow-up refactor centralized validation in `cache.py` and reduced `nautilus_cache.py` to a facade. |
| CLI cache guard tests (`test_run_backtest_nautilus.py`) | New CLI tests added for `--cache-dir` and native-cache rejection under `nautilus_trade_fill`. | `2 passed`. | Confirms operator input path + forbidden execution-mode combination. | Trailing whitespace cleanup in `scripts/run_backtest_nautilus.py`; no behavior drift. |
| Cache parity / native contract smoke | Existing parity tests reused to verify strict roundtrip, stale rejection, and registry replay parity under canonical path. | `3 passed` for the fast parity subset. | Confirms canonical storage read/write + replay parity subset. | Left heavy 3-day parity gate as manual/on-demand. |
| Wall-clock safety | Existing AST/runtime wall-clock suite reused. | `3 passed`. | Confirms no new cache decision path wall-clock leaks in the fast safety subset. | No allowlist expansion needed. |

## Test Commands Run

Executed by parent after the delegated apply timeout:

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_cache_contract.py -q --tb=short
```
- Result: `14 passed in 0,83s`

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_run_backtest_nautilus.py::test_parse_args_accepts_nautilus_cache_dir_override \
  backend_nautilus/tests/test_run_backtest_nautilus.py::test_cli_rejects_native_execution_with_nautilus_cache_before_writing_outputs \
  -q --tb=short
```
- Result: `2 passed in 1,55s`

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_cache_parity.py::test_cache_roundtrip_preserves_snapshots_with_strict_tolerance \
  backend_nautilus/tests/test_cache_parity.py::test_cache_load_rejects_stale_code_hash_and_warns \
  backend_nautilus/tests/test_cache_parity.py::test_cache_reader_matches_fresh_snapshot_replay_at_1e10 \
  -q --tb=short
```
- Result: `3 passed in 0,66s`

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_incremental_build.py -q --tb=short
```
- Result: `2 passed in 0,04s`

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_no_wall_clock_backtest_paths.py -q --tb=short
```
- Result: `3 passed in 9,22s`

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_determinism_nautilus_fill.py -q --tb=short
```
- Result: `2 passed in 30,82s`

Additional observations:

- `git diff --check` initially failed due to trailing whitespace in `scripts/run_backtest_nautilus.py`; fixed.
- `backend_nautilus/tests/test_backtest_determinism.py -q --tb=short` exceeded the 600s timeout after starting (`.` printed). Left pending for verify/long-run.
- The full combined targeted command from `tasks.md` also exceeded timeout due to heavier existing tests; verification should use scoped/focused commands or a longer timeout budget.

## Fresh Audit / Incident Notes

A fresh no-edit audit was run after the apply timeout. It found one real blocker and one hygiene issue:

1. **Blocker fixed**: targeted builder could lie about `actor_plan_hash`/metadata.
2. **Hygiene fixed**: trailing whitespace in `scripts/run_backtest_nautilus.py`.

No forbidden-scope violations were found. Modified files remain limited to:

- `backend_nautilus/backtest/*`
- Nautilus tests
- Nautilus CLI scripts
- this OpenSpec change artifact directory

## Deviations from Design

- `6.8` remains open: strategy wiring was not extracted into a shared helper yet. Manual evaluator wiring remains, but parity/determinism coverage was expanded.
- The strict TDD RED transcript is incomplete because the delegated apply process timed out before persisting full RED bookkeeping. The resulting tests and post-fix GREEN evidence are preserved here.
- The heavy 3-day parity gate and full fresh replay determinism suite are intentionally deferred to verify because they exceed the current interactive runtime budget.

## Workload / PR Boundary

Scoped code/test diff currently exceeds the original forecast:

```text
6 tracked files changed, 755 insertions, 371 deletions
```

Plus new file:

```text
backend_nautilus/tests/test_cache_contract.py
```

This remains a user-approved **size exception** for one Slice A. No API/UI/docs/trading-semantic sprawl was introduced.

## Remaining Tasks (exact unchecked lines)

- [ ] RED evidence captured: newly added/changed tests fail for the current builder/evaluator mismatch, weak stale handling, missing-day skip behavior, EOD-only snapshot validity, metadata gaps, and legacy/native separation.
- [ ] 2.2.2 Assert the alignment test fails on current mismatch if builder writes canonical storage but evaluator expects `NautilusCacheStorage` simple files.
- [ ] 2.4.5 Run the targeted tests and capture RED failures before implementation.
- [ ] 6.8 If feasible within Slice A, extract or reuse a small strategy wiring helper shared with fresh compat path; otherwise keep manual wiring and add a TODO plus parity/determinism test coverage.
- [ ] 8.2 Run cache determinism x3 test and compare metrics/trades/equity/cache metadata excluding elapsed telemetry.
- [ ] 8.4 Run fresh replay determinism tests `backend_nautilus/tests/test_backtest_determinism.py` and `backend_nautilus/tests/test_determinism_nautilus_fill.py` to confirm no fresh execution semantics changed.
- [ ] 8.5 If any fresh replay metrics/trades change without cache enabled, pause and investigate as a fidelity violation before proceeding.
- [ ] 10.2 Run safety/fidelity regression tests:
- [ ] 10.3 If time/data allow, run the full Nautilus suite:
- [ ] 10.4 Optionally run heavy cache parity only as an on-demand gate, not a build:
- [ ] 11.2 If implementation discovers a design mismatch, update the OpenSpec change artifacts before archive rather than leaving behavior undocumented.
- [ ] 11.4 Archive only after RED/GREEN/TRIANGULATE/REFACTOR evidence and verification command results are recorded.
- [ ] 11.5 If memory tools are available in the applying session, save final tasks/apply/verify discoveries under stable topic keys such as `sdd/complete-nautilus-cache-consolidation-and-screening-benchmarks/tasks` and `sdd/complete-nautilus-cache-consolidation-and-screening-benchmarks/apply-progress`.

## Next Recommended

Proceed to **SDD Verify** rather than more implementation, unless you specifically want to also close `6.8` (shared strategy wiring helper) inside this same slice.
