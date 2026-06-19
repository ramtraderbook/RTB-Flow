# Tasks: nautilus-cache-replay-fidelity-fixes

Strict TDD is ACTIVE for this change. Test command:
`C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/`

Every task that touches behavior follows: (1) write/extend a FAILING test reproducing the bug,
(2) implement the minimal fix, (3) confirm the new test is green, (4) confirm the existing
determinism/parity suite is still green. Do not skip step 1 — "implement then test" is not
strict TDD and is not acceptable for this change.

Work units below map 1:1 to commits per `work-unit-commits` skill. Each work unit is a
candidate standalone PR per `chained-pr` skill if the Review Workload Forecast below requires
splitting.

---

## Work Unit 1 — F1: per-chunk `warmup_days` metadata (FIDELITY-CRITICAL)

Spec: `fidelity/spec.md` — "Per-Chunk Warmup Metadata Correctness".
Design: §2, ADR-1.

- [x] 1.1 Write failing test `backend_nautilus/tests/test_cache_warmup_metadata.py::test_facade_chunk0_day_stores_zero_warmup` — build (or directly construct via the facade's chunk loop) a 2-chunk cache and assert a chunk-0 day's `metadata["warmup_days"] == 0`. Confirm it FAILS on current code (stamps raw `warmup_days` param, e.g. `14`).
- [x] 1.2 Write failing test `...::test_facade_chunk1_day_stores_injected_count` — assert a chunk-1+ day's `metadata["warmup_days"] == chunk_warmup_counts[chunk_idx]` (the real injected count).
- [x] 1.3 Write failing test `...::test_cli_chunk0_day_stores_zero_warmup` and `...::test_cli_chunkN_day_stores_injected_count` — same two assertions for `scripts/build_cache_nautilus.py::_build_chunk`.
- [x] 1.4 Implement facade fix: `backend_nautilus/backtest/nautilus_cache.py:449` — replace `"warmup_days": warmup_days` with `"warmup_days": save_start` (already the per-chunk injected count, `chunk_warmup_counts[chunk_idx]`, aliased at line 333).
- [x] 1.5 Implement CLI fix: `scripts/build_cache_nautilus.py` — add `chunk_warmup_count = len(chunk_days) - len(save_dates)` immediately after `save_dates` is built (~line 201), and replace `"warmup_days": args.warmup_days` at line 377 with `"warmup_days": chunk_warmup_count`. Do NOT change `_build_chunk(chunk_days, save_from_day, args)`'s signature (multiprocessing.Pool pickling boundary).
- [x] 1.6 Confirm tests 1.1–1.3 are GREEN.
- [x] 1.7 Write failing test `...::test_spot_check_passes_on_chunk0_day_post_fix` (F1b) — a chunk-0 day cached with the corrected metadata passes `spot_check_day_against_fresh` bit-equal (`tolerance=0.0`), with no spurious `SpotCheckError`. Confirm it FAILS pre-fix (verifier prepends a phantom 14-day warmup window).
- [x] 1.8 Confirm test 1.7 is GREEN after 1.4/1.5.
- [x] 1.9 Write regression test `...::test_spot_check_still_catches_genuine_drift` — a cached day with a real value divergence still raises `SpotCheckError` after the fix (guards against accidentally weakening the verifier).
- [x] 1.10 Manually verify (no code change needed, confirm via reading) both consumers stay correct: `cache_verify.py:195/280` (chunk-0 → no phantom warmup prepended) and `nautilus_cache_evaluator.py:134` (`_warmup_days_seen` now correctly reports `[0, 14]` for mixed-chunk ranges — reporting only, no logic branches).
- [x] 1.11 Run full `backend_nautilus/tests/` suite — confirm no `code_hash`/parity/determinism regression (expected: none, metadata-only change).

**Commit**: `fix(nautilus-cache): stamp per-chunk warmup_days metadata in both builders`

---

## Work Unit 2 — F2: builder engine shutdown parity

Spec: `fidelity/spec.md` — "Builder Engine Shutdown Parity".
Design: §3, ADR-2, ADR-3.

- [x] 2.1 Write failing test `backend_nautilus/tests/test_cache_builder_shutdown.py::test_finalize_engine_routes_failure_to_sink` — a FAKE engine whose `.end()` raises is passed to `finalize_engine(engine, on_error=...)`; assert the exception is routed to `on_error` and NOT swallowed/re-raised when `on_error` is provided. `finalize_engine` does not exist yet — confirm this fails with `ImportError`/`AttributeError`.
- [x] 2.2 Write failing test `...::test_finalize_engine_raises_without_sink` — `finalize_engine(engine)` with no `on_error` re-raises the original exception (preserves a strict caller's ability to not swallow).
- [x] 2.3 Implement `finalize_engine(engine, *, on_error=None)` in `backend_nautilus/backtest/cache_build_core.py` per design §3 (try `engine.end()`, route exception to `on_error` if given, else re-raise).
- [x] 2.4 Confirm tests 2.1–2.2 GREEN.
- [x] 2.5 Write failing test `...::test_facade_records_shutdown_failure_in_report_errors` — build with a FAKE engine whose `.end()` raises; assert `report.errors` contains an `"engine.end(): ..."` entry and `report.is_complete is False`. Confirm FAILS pre-fix (facade swallows via bare `except Exception: log.warning`, line 461-464).
- [ ] 2.6 Write failing test `...::test_cli_records_shutdown_failure_in_result_errors` — same assertion for `_build_chunk`'s `result.errors` / `result.is_complete`. Confirm FAILS pre-fix (CLI never calls `engine.end()` at all).
- [ ] 2.7 Write failing test `...::test_facade_calls_engine_end_even_on_early_replay_error` — an exception raised mid-chunk during day replay (before the loop's natural end) still results in `engine.end()` being invoked exactly once (try/finally semantics). Confirm FAILS pre-fix (the `try/except` around `engine.end()` is OUTSIDE the day loop — an early exception in `replay_one_day`/day loop skips it because it propagates before reaching that block).
- [ ] 2.8 Write failing test `...::test_cli_calls_engine_end_even_on_early_replay_error` — same for the CLI builder.
- [x] 2.9 Extend `CacheBuildReport.is_complete` (`nautilus_cache.py:168`) and `BuildChunkResult.is_complete` (`cache_build_core.py:136`) to also return `False` when `self.errors` is non-empty (currently only checks day counters).
- [x] 2.10 Implement facade wiring: in `nautilus_cache.py`, wrap the per-chunk day loop (`for day_index, (day_str, _) in enumerate(chunk): ...`) in `try:`/`finally:`, replacing the bare `try: engine.end() except Exception: log.warning(...)` at lines 461-464 with a `finally:` block calling `finalize_engine(engine, on_error=lambda exc: report.errors.append(f"engine.end(): {type(exc).__name__}({exc})"))`.
- [x] 2.11 Implement CLI wiring: in `scripts/build_cache_nautilus.py::_build_chunk`, wrap the day loop (`for day_str, _ in chunk_days: ...`) in `try:`/`finally:`, adding (there is currently NO `engine.end()` call) a `finally:` block calling `finalize_engine(engine, on_error=lambda exc: result.errors.append(f"engine.end(): {type(exc).__name__}({exc})"))`.
- [x] 2.12 Confirm tests 2.5–2.8 GREEN.
- [x] 2.13 Run full `backend_nautilus/tests/` suite — confirm the happy path (no `engine.end()` exception) is byte-identical: same `code_hash`, same cached snapshot values, existing parity/determinism tests unaffected.

**Commit**: `fix(nautilus-cache): wrap engine lifecycle in try/finally with shared finalize_engine in both builders`

---

## Work Unit 3 — F3: `_is_corrupt` structural snapshot validation

Spec: `cache-resilience/spec.md` — both requirements.
Design: §4, ADR-4, ADR-5.

- [x] 3.1 Write failing test `backend_nautilus/tests/test_cache_is_corrupt_snapshots.py::test_wrong_arity_is_corrupt` — write a gzip pickle with `snapshots=[(123,)]` (arity 1) directly to a cache path; assert `storage._is_corrupt(path) is True`. Confirm FAILS pre-fix (returns `False`).
- [x] 3.2 Write failing test `...::test_non_int_timestamp_is_corrupt` — `snapshots=[("notint", {}, {})]`; assert `_is_corrupt() is True`.
- [x] 3.3 Write failing test `...::test_non_dict_vals_is_corrupt` — `snapshots=[(123, ["not", "a", "dict"], {})]`; assert `_is_corrupt() is True`.
- [x] 3.4 Write no-regression test `...::test_well_formed_pickle_is_not_corrupt` — a valid 3-tuple pickle (`ts: int`, `vals: dict`, `meta: dict`) → `_is_corrupt() is False`.
- [x] 3.5 Write no-regression test `...::test_empty_snapshots_pickle_is_not_corrupt` — `snapshots=[]` (as written by `save_empty`, `cache.py:429`) → `_is_corrupt() is False`.
- [x] 3.6 Write no-regression test `...::test_legacy_meta_value_not_constrained` — a well-formed 3-tuple where `meta` is `None` (legacy) still passes `_is_corrupt() is False` (per ADR-5, `meta` is unconstrained beyond being present as the 3rd element).
- [x] 3.7 Confirm tests 3.1–3.3 FAIL and 3.4–3.6 PASS on current code (establishes the exact before-state).
- [x] 3.8 Implement the structural validation block inside `_is_corrupt` (`backend_nautilus/backtest/cache.py:440-457`) exactly per design §4's contract: `snapshots` must be `list`/`tuple`; each entry exactly 3 elements; `ts` must be `int`; `vals` must be `dict`; `meta` unconstrained; empty list passes.
- [x] 3.9 Confirm all of 3.1–3.6 GREEN.
- [x] 3.10 Write failing test `...::test_load_returns_miss_not_crash_on_corrupt` — `load()` on a structurally corrupt-but-gzip-readable file returns the same "not present" signal as a genuinely missing day (NOT an unhandled exception). Confirm FAILS pre-fix (raises from `_build_day_cache`'s tuple-unpacking, since `load()`'s try/except at lines 537-548 does not wrap the `_build_day_cache` call at line 554).
- [x] 3.11 Write failing test `...::test_load_strict_fails_explicitly_not_crash_on_corrupt` — `load_strict()` on the same fixture surfaces an explicit, catchable failure consistent with its existing strict-mode error contract (not a raw `ValueError`/`TypeError` from unpacking).
- [x] 3.12 Implement the minimal wiring in `cache.py` so the exact-path branch of `load()`/`load_strict()` routes through the now-authoritative `_is_corrupt` (or guards the `_build_day_cache` call with it) per design §4 "Read contract preserved" — choose whichever wiring requires the smaller diff while keeping `_is_corrupt` as the single source of truth.
- [x] 3.13 Confirm tests 3.10–3.11 GREEN.
- [x] 3.14 Run full `backend_nautilus/tests/` suite — confirm `check_integrity()` and the build skip-guard (`scripts/build_cache_nautilus.py:224`, `storage._is_corrupt(storage._path_for(k))`) are unaffected for valid caches (no false-reject regression).

**Commit**: `fix(nautilus-cache): validate snapshots structure in _is_corrupt, treat corrupt-but-readable as cache miss`

---

## Work Unit 4 — F4: tick accounting excludes failed days

Spec: `fidelity/spec.md` — "Tick Accounting Excludes Failed Days".
Design: §5, ADR-6.

- [x] 4.1 Write failing test `backend_nautilus/tests/test_cache_tick_accounting.py::test_facade_excludes_failed_day_ticks` — a build (reusing the FAKE-engine seam from `replay_one_day` tests) where one day's `replay_one_day` returns `ok=False`; assert that day's `len(df)` is NOT included in `report.total_ticks`, while a succeeding day's ticks ARE counted. Confirm FAILS pre-fix (facade increments `total_ticks`/`report.total_ticks` at lines 403-404, before the `outcome.ok` check at line 416).
- [x] 4.2 Write failing test `...::test_cli_excludes_failed_day_ticks` — same assertion for `_build_chunk`'s `result.total_ticks`. Confirm FAILS pre-fix (CLI increments at line 324, before the check at line 338).
- [ ] 4.3 Write regression test `...::test_warmup_day_success_still_counts_ticks` — a warmup day (`is_warmup_day=True`) whose replay succeeds DOES contribute ticks to the total (per design §5 placement decision: ticks measure replay WORK, not files written; only FAILED days are excluded, warmup days that succeed still count).
- [x] 4.4 Implement facade fix: in `nautilus_cache.py`, move `total_ticks += len(df)` and `report.total_ticks += len(df)` from lines 403-404 to immediately after the `if not outcome.ok: ... continue` block (i.e., after line 422), before the `is_warmup_day` save-skip branch at line 424. Keep `df = pd.read_parquet(...)` where it is.
- [x] 4.5 Implement CLI fix: in `scripts/build_cache_nautilus.py::_build_chunk`, move `result.total_ticks += len(df)` from line 324 to immediately after the `if not outcome.ok: ... continue` block (i.e., after the failure branch ending ~line 355), before the `if day_str in save_dates:` branch at line 357.
- [x] 4.6 Confirm tests 4.1–4.3 GREEN.
- [x] 4.7 Run full `backend_nautilus/tests/` suite — confirm no determinism/parity regression (reporting-only metric change, no snapshot values affected).

**Commit**: `fix(nautilus-cache): exclude failed-day ticks from total_ticks in both builders`

---

## Work Unit 5 — Full regression sweep + spec/design closure

- [ ] 5.1 Run the complete suite once more after all 4 work units land: `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/` — full green, including pre-existing parity_*, determinism_*, and cache_* contract tests.
- [ ] 5.2 Confirm no `code_hash`/`actor_plan_hash`/`CacheKey` change occurred anywhere in the diff (grep the diff for those identifiers) — existing on-disk cache must remain valid without rebuild, per design's stated non-goal.
- [ ] 5.3 Spot-check the `nautilus_cache_contract` spec scenarios manually against `nautilus_cache_evaluator.py:134` (`_warmup_days_seen`) — confirm zero is treated as a genuine value, not a missing-metadata fallback, for both chunk-0 and non-chunk-0 days.
- [ ] 5.4 Update `docs/NAUTILUS_BACKTESTER_USAGE.md` / `docs/NAUTILUS_COMPLETION_PLAN.md` ONLY if either currently documents the pre-fix `warmup_days` semantics or the shutdown/tick-accounting behavior as a known limitation (grep first; skip this task if neither references it).

**Commit**: `test(nautilus-cache): full regression sweep for replay fidelity fixes` (or fold into the WU4 commit if 5.1-5.3 surface nothing new — do not create an empty commit).

---

## Review Workload Forecast

**Estimated changed lines per work unit** (additions + deletions, including new test files):

| Work unit | Source diff (est.) | Test diff (est.) | Total (est.) |
|---|---|---|---|
| WU1 (F1, both builders) | ~10 | ~90 | ~100 |
| WU2 (F2, shared helper + both builders + is_complete) | ~45 | ~130 | ~175 |
| WU3 (F3, `_is_corrupt` + load/load_strict wiring) | ~35 | ~110 | ~145 |
| WU4 (F4, both builders) | ~8 | ~70 | ~78 |
| WU5 (regression sweep, docs) | ~0–15 | 0 | ~0–15 |
| **Total** | **~98** | **~400** | **~498–513** |

- **Estimated total changed lines: ~500** (split across 4-5 commits).
- **400-line budget risk: High** if delivered as a single PR; **Low** per individual work unit (each is 78-175 lines, well under 400).
- **Chained PRs recommended: Yes** — total exceeds 400, but the four fixes are independently
  verifiable (separate spec requirements, separate test files, no shared edit regions between
  WU1/WU2/WU3/WU4 source changes) and each work unit is already a clean, reviewable, revertable
  slice. This is a textbook Stacked-PRs-to-main case: no work unit depends on another's CODE (only
  WU5 depends on all four landing first, as a final sweep).
- **Decision needed before apply: Yes** — orchestrator must resolve `delivery_strategy` before
  invoking `sdd-apply`:
  - `ask-on-risk` (default): stop and ask whether to split into 4 chained/stacked PRs (one per
    work unit, `stacked-to-main` recommended since each fix is independently mergeable and none
    requires the others to be safe in isolation) or proceed as a single PR with `size:exception`.
  - `auto-chain`: proceed directly with 4 stacked PRs to main, in WU1 → WU2 → WU3 → WU4 → WU5 order
    (WU1 first because it is FIDELITY-CRITICAL and the smallest; WU5 last because it depends on all
    others).
  - `single-pr`: require explicit `size:exception` before apply.
  - `exception-ok`: proceed as a single PR, recorded as `size:exception`.
- **Suggested PR order if chained**: WU1 (F1, fidelity-critical, smallest) → WU4 (F4, smallest
  remaining, no shared edit regions with WU1) → WU2 (F2, shared helper) → WU3 (F3, cache.py only,
  fully independent of the other three) → WU5 (sweep). WU1+WU4 may be combined into one PR if the
  reviewer prefers fewer, larger-but-still-under-400 slices (combined ≈178 lines) since the
  prompt's own scope note groups "F1+F4 both builder-parity metadata/reporting" — this is a valid
  alternative grouping, not mandatory.
- Each work unit independently satisfies the work-unit-commits checklist: one clear purpose, repo
  makes sense after applying only that commit, tests included, rollback does not touch unrelated
  findings, commit message states the outcome.
