# Tasks: Unify Nautilus Cache-Build Implementations

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | PR4 ~70 / PR1 ~140 / PR2 ~120 / PR3 ~220 (incl. regression test) |
| 400-line budget risk | Low per PR / Medium for PR3 alone |
| Chained PRs recommended | Yes |
| Suggested split | PR4 -> PR1 -> PR2 -> PR3 (design D7 order, safest-first) |
| Delivery strategy | auto-chain |
| Chain strategy | stacked-to-main |

Decision needed before apply: No
Chained PRs recommended: Yes
Chain strategy: stacked-to-main
400-line budget risk: Medium

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | `CacheKey.from_context()` explicit factory | PR 4 | Base: main. Smallest, isolated to cache.py + 2 call sites. Independently revertible. |
| 2 | Shared date/chunk/warmup math in `cache_build_core.py` | PR 1 | Base: PR4 branch (stacked). Pure functions, picklable, no nautilus import. |
| 3 | Unified report field names + back-compat alias | PR 2 | Base: PR1 branch (stacked). No engine/replay touch. |
| 4 | Shared `replay_one_day()` + clear_data finally fix | PR 3 | Base: PR2 branch (stacked). Highest risk — only behavior change. Slow gates at chain close. |

PR order rationale (design D7): PR4 first (smallest, unifies key BEFORE loops so PR3's byte-diff isn't confounded by key changes). PR3 last (only intentional behavior change; isolates attribution of any diff solely to the clear_data fix; easiest to roll back independently of the others).

## PR4: CacheKey.from_context() factory

- [x] 4.1 Add `CacheKey.from_context(cls, context: CacheContext, date: str) -> CacheKey` classmethod in `backend_nautilus/backtest/cache.py`, passing `engine_order_hash` explicitly from `context`. Existing `field(default_factory=_engine_order_hash)` stays unchanged (additive only).
- [x] 4.2 Update facade call site in `backend_nautilus/backtest/nautilus_cache.py` (current inline `CacheKey(...)` construction, ~lines 444-450) to use `CacheKey.from_context(...)`.
- [x] 4.3 Update CLI call sites in `scripts/build_cache_nautilus.py` (current explicit `CacheKey(...)` construction, ~lines 252-259 and 410-417) to use `CacheKey.from_context(...)`.
- [x] 4.4 Write `backend_nautilus/tests/test_cache_key_from_context.py`: assert `from_context(...)` filename equals explicit-construction filename equals implicit-default-construction filename for the same inputs (PR4 acceptance — design D2).
- [x] 4.5 Run targeted fast verify: `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_cache_key_from_context.py backend_nautilus/tests/test_cache_key_integrity.py backend_nautilus/tests/test_cache_contract.py -v`

## PR1: shared date/chunk/warmup math (CORE module)

- [x] 1.1 Create `backend_nautilus/backtest/cache_build_core.py` (NEW). Module-level, picklable, no heavy imports (pandas/nautilus stay lazy inside fn bodies per design D1).
- [x] 1.2 Implement `enumerate_days(date_from: str, date_to: str) -> list[tuple[str, int]]` — byte-identical to current CLI `_parse_dates` and facade's inline date enumeration.
- [x] 1.3 Implement `chunk_with_warmup(days, chunk_size, warmup, *, return_warmup_counts: bool = False)` — byte-identical to current CLI `_chunk_days`, preserving the `i>0` warmup guard and the `chunk_size<=0` branch, and preserving facade's inline chunk/warmup loop (lines ~299-321).
- [x] 1.4 In `scripts/build_cache_nautilus.py`, replace `_parse_dates`/`_chunk_days` bodies with thin re-exports: `_parse_dates = enumerate_days`, `_chunk_days = chunk_with_warmup` (MANDATORY — `test_chunk_warmup_boundary.py` imports these names directly from `scripts.build_cache_nautilus`).
- [x] 1.5 In `backend_nautilus/backtest/nautilus_cache.py`, replace the inline `_dates()` helper + chunk/warmup loop with calls to `cache_build_core.enumerate_days` / `chunk_with_warmup`.
- [x] 1.6 Confirm `backend_nautilus/tests/test_chunk_warmup_boundary.py` (4 existing tests) passes unchanged against the re-exported names.
- [x] 1.7 Add facade-side warmup-boundary coverage in `backend_nautilus/tests/test_nautilus_cache_build_report.py` (new case exercising `chunk_with_warmup` via the facade path) confirming byte-identical chunk/warmup output to pre-refactor behavior.
- [x] 1.8 Run targeted fast verify: `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_chunk_warmup_boundary.py backend_nautilus/tests/test_nautilus_cache_build_report.py -v`

## PR2: unified report field names

- [x] 2.1 ~~Shared `_BuildCountersBase` in CORE~~ — SKIPPED per design D3/D4 final decision: "KEEP TWO types over ONE shared `_BuildCountersBase` — real semantic diff (`days_attempted` is whole-range only)". No shared base class added; field NAMES are aligned directly on both existing dataclasses instead.
- [x] 2.2 Kept `CacheBuildReport` (facade, in `nautilus_cache.py`) and `BuildChunkResult` (CLI, in `scripts/build_cache_nautilus.py`) as TWO distinct dataclasses (real semantic diff: `days_attempted` is whole-range-only, CLI has none) — both now use the canonical field name `days_skipped_missing_parquet`.
- [x] 2.3 Renamed CLI's `BuildChunkResult.days_skipped_missing_data` to `days_skipped_missing_parquet`; added a read-only `@property days_skipped_missing_data` alias for back-compat with any external consumer reading the old name.
- [x] 2.4 Preserved the positional 3-tuple unpacking contract on both dataclasses (no signature break for existing callers) — `__iter__`/`__getitem__`/`__len__` unchanged.
- [x] 2.5 Preserved the honesty contract: warmup days excluded from requested-range counters (untouched — gate logic not modified); a partial build still surfaces non-zero exit/failure signal on both paths (verified via existing CLI honesty + facade report tests, unchanged pass).
- [x] 2.6 Wrote `backend_nautilus/tests/test_build_chunk_result_alias.py` (5 tests): asserts canonical field name works for construction/mutation, old-name property reads the same value as the new canonical field and stays in sync after mutation, default construction unaffected, `is_complete` uses canonical field, equality semantics unaffected.
- [x] 2.7 Confirmed `backend_nautilus/tests/test_nautilus_cache_build_report.py` passes unchanged (no breaking field rename on the facade side — file untouched).
- [x] 2.8 Confirmed `backend_nautilus/tests/test_build_cache_nautilus_cli_honesty.py` passes unchanged (honesty contract intact on the CLI side, exercising the back-compat alias since this test file still reads `days_skipped_missing_data` directly — file untouched, proving the alias is load-bearing not just decorative).
- [x] 2.9 Ran targeted fast verify: `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_build_chunk_result_alias.py backend_nautilus/tests/test_nautilus_cache_build_report.py backend_nautilus/tests/test_build_cache_nautilus_cli_honesty.py backend_nautilus/tests/test_cache_range_driver.py backend_nautilus/tests/test_cache_contract.py -q` -> 44 passed.

## PR3: shared replay loop + clear_data finally fix (HIGHEST RISK)

- [ ] 3.0 RED FIRST: write `backend_nautilus/tests/test_replay_clear_data_contamination.py` with a `FakeEngine(fail_on_call=...)` test double mirroring the OLD CLI try-based body (clear_data inside try, not finally). Assert that on a mid-chunk exception, day 2's fake engine state shows contaminated data from day 1 (`current == contaminated`) — this captures the CURRENT buggy CLI behavior BEFORE the fix. Confirm this test passes against today's unfixed CLI logic (proves the bug exists).
- [ ] 3.1 In `backend_nautilus/backtest/cache_build_core.py`, implement `replay_one_day(*, engine, snapper, instrument, df, trade_ticks_from_df, bars_from_df) -> ReplayDayOutcome` (fields: `ok`, `ticks`, `error`). `*_from_df` passed as params to preserve the existing `catalog_helpers` patch seam used by tests.
- [ ] 3.2 Inside `replay_one_day`, run `add_data -> sort_data -> snapper.clear -> run` in `try`, with `engine.clear_data()` in `finally` — this is THE FIX (CLI currently has `clear_data()` inside `try`, so a mid-chunk `run()` exception skips it, leaking stale state into the next day; facade already does this correctly).
- [ ] 3.3 Update `backend_nautilus/tests/test_replay_clear_data_contamination.py` to add the post-fix assertion: calling `replay_one_day` (with the same `FakeEngine(fail_on_call=...)`) leaves day 2 seeing only 1 day of data (`finally == clean`), proving the fix closes the contamination.
- [ ] 3.4 In `scripts/build_cache_nautilus.py`, replace the per-day replay body (parquet read/warmup gating/counters/save stay in the caller) with a call to `cache_build_core.replay_one_day`, branching on `outcome.ok`.
- [ ] 3.5 In `backend_nautilus/backtest/nautilus_cache.py`, replace the facade's per-day replay body with the same `replay_one_day` call (facade's existing `finally`-based `clear_data()` at line ~440 becomes redundant with the shared fn — confirm no double-clear regression).
- [ ] 3.6 Confirm happy-path output values remain bit-exact (no behavior change on the non-exception path) via existing `backend_nautilus/tests/test_cache_contract.py`, `test_cache_chunk_skip.py`, `test_cache_snapshot_isolation.py`.
- [ ] 3.7 Run targeted fast verify (excludes slow gates): `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_replay_clear_data_contamination.py backend_nautilus/tests/test_cache_contract.py backend_nautilus/tests/test_cache_chunk_skip.py backend_nautilus/tests/test_cache_snapshot_isolation.py backend_nautilus/tests/test_cache_corrupt_skip_guard.py -v`

## CHAIN-CLOSE GATE (run ONCE before the last merge — PR3's merge)

- [ ] G.1 Full determinism suite: `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_backtest_determinism.py backend_nautilus/tests/test_determinism_nautilus_fill.py -v` (~22 min). Must be bit-exact pre/post unification.
- [ ] G.2 E2E cache-vs-fresh parity: `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_cache_parity.py -v` (~1h). This is the unification's ultimate bit-exact proof since it exercises the unified build/replay path end-to-end — MUST run for this change.
- [ ] G.3 Snapshot byte-diff of cache artifacts pre/post (per design D7): build a small date range with old code, rebuild same range with unified code, diff `.pkl.gz` files byte-for-byte on non-exception paths.
- [ ] G.4 Note: `test_api_backtest` (if touched by any future regression check) needs the backend venv, not `.venv-nautilus` — do not run it under the Nautilus venv.
- [ ] G.5 Confirm CLI external argv/exit-code contract unchanged (driver compatibility) — manual smoke run of `scripts/build_cache_nautilus.py --help` and a 1-day dry-run.

## Implementation Order

PR4 -> PR1 -> PR2 -> PR3, each stacked on the previous (stacked-to-main). PR4 first because it is smallest and isolated to `cache.py` + 2 call sites, and unifying the cache key BEFORE touching the chunk/replay loops keeps PR3's eventual byte-diff attributable solely to the `clear_data` fix. PR3 last because it is the only PR with an intentional behavior change; its slow gates (G.1/G.2) run once at chain close, not per-commit, and its regression-test-first task (3.0) must prove the bug exists before task 3.2 fixes it.
