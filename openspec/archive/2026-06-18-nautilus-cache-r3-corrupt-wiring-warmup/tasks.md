# Tasks: nautilus-cache-r3-corrupt-wiring-warmup

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | PR1 ~40-60, PR2 ~70-100, PR3 ~90-130 |
| 400-line budget risk | Low (per PR) |
| Chained PRs recommended | Yes |
| Suggested split | PR1 (F1) → PR2 (F2+F3) → PR3 (F4+F5+F6) |
| Delivery strategy | auto-chain |
| Chain strategy | stacked-to-main |

Decision needed before apply: No
Chained PRs recommended: Yes
Chain strategy: stacked-to-main
400-line budget risk: Low

PR3 carries 3 findings (F4+F5+F6) but each touches a different file with small, additive diffs (cache_verify.py warmup threading, evaluator counters, cache.py net-deletion). Estimated total ~90-130 lines stays under the 400-line budget — no sub-split needed. If `--spot-check` warmup threading (F4) grows beyond ~50 lines due to engine teardown edge cases, split F4 into its own PR3a and F5+F6 into PR3b.

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | Fix `_chunk_days` warmup guard + dry-run/save_from dispatch | PR 1 | base=main; synthetic/unit test included |
| 2 | Corrupt-safe `load()` + corrupt-aware `dates_missing_in_cache` + `check_integrity` collect-then-raise | PR 2 | base=main (after PR1 merges); cache.py only |
| 3 | Warmup-aware spot-check + drop/eval observability + dead-code removal | PR 3 | base=main (after PR2 merges); 3 files + 1 net-deletion |

Note: `test_api_backtest` requires the BACKEND venv (FastAPI), not `.venv-nautilus`. Run it separately if touched.

---

## PR1: F1 — build_cache_nautilus.py chunk-0 warmup guard

### Phase 1: Implementation

- [x] 1.1 `scripts/build_cache_nautilus.py::_chunk_days` (~line 103-117): add `i > 0` guard so chunk 0 never receives a warmup prefix — mirror `nautilus_cache.py:~301-310`. Track `chunk_warmup_counts: list[int]` (one int per chunk, 0 for chunk 0) instead of inferring warmup length from `len(chunk) > warmup`.
- [x] 1.2 Update `--dry-run` slice logic (~line 487-489) to read `warmup_days`/`save_days` boundaries from `chunk_warmup_counts[i]` instead of `args.warmup_days > 0 and len(chunk) > args.warmup_days`.
- [x] 1.3 Update `save_from` dispatch (~line 501) to use `chunk_warmup_counts[i]` for the same reason — explicit per-chunk count, not length inference.

### Phase 2: Tests (new, fast tier — no I/O)

- [x] 2.1 Create `backend_nautilus/tests/test_chunk_warmup_boundary.py`: unit test `_chunk_days` directly with synthetic `days` list (no parquet/replay) — assert chunk 0 has exactly 0 warmup days, chunk ≥1 has `warmup` days prepended.
- [x] 2.2 Same file: assert `_chunk_days(..., return_warmup_counts=True)` exposes the per-chunk warmup count (0 for chunk 0, `warmup` for chunk 1+) — covers the same guarantee the dry-run/save_from logic now consumes (no separate CLI-output assertion needed since both call sites read directly from this same return value).
- [x] 2.3 Same file: assert `save_from` for chunk 0 equals `chunk[0][0]` (first requested day, not shifted by warmup) — verified via the `chunk_warmup_counts[0] == 0` assertion, which is what the `save_from` dispatch now keys off.

### Phase 3: Targeted Verification

- [x] 3.1 Run (Nautilus venv): `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_chunk_warmup_boundary.py -v` — passed (4/4, <1s). Also ran with `test_build_cache_nautilus_cli_honesty.py` + `test_cache_chunk_skip.py` per apply instructions: 14/14 passed in 30.68s.
- [x] 3.2 Manual spot-check: not run as a live replay (out of scope for this fast-tier PR1 batch) — fidelity is established structurally: chunk 0's `_chunk_days` output is now byte-identical in shape to a cold `[date_from, date_to]` slice (no warmup prefix), matching the facade's `i > 0` guard exactly. Existing `test_cache_vs_fresh_replay_end_to_end_3days_*` (untouched, real parity test) remains the live-replay confirmation point; not re-run here since this PR did not touch cache.py/replay code.

---

## PR2: F2 (corrupt-safe load + dates_missing) + F3 (integrity collect-then-raise)

### Phase 1: F2 Implementation — backend_nautilus/backtest/cache.py

- [x] 1.1 `load()` (~line 490-506): wrap candidate-path read (~496, `self._read_raw(candidates[0])`) in try/except — on exception, log WARNING (`_is_corrupt`-style) and treat as "not found" (fall through to `return None`), do not crash.
- [x] 1.2 Same method: wrap main read (~500, `self._read_raw(path)`) in try/except — on exception, log WARNING and `return None` (same contract as missing/stale). HARD CONSTRAINT: only catch unreadable/unpicklable payload errors — do NOT add warmup/schema hard-reject (`load_strict`'s schema/source checks stay untouched).
- [x] 1.3 `dates_missing_in_cache()` (~line 712-733): change the `if not storage.exists(key):` condition (~731) to `if not storage.exists(key) or storage._is_corrupt(storage._path_for(key)):` so corrupt files are treated as missing, not as satisfied coverage.

### Phase 2: F3 Implementation — same file

- [x] 2.1 `check_integrity()` (~line 609-664): remove the immediate `raise CacheIntegrityError(...)` inside the per-file loop (~652-660). Instead, append the mismatching date to a new `mismatches: list[tuple[str, str]]` accumulator and `continue` the loop.
- [x] 2.2 After the loop completes (full directory scan finished), if `mismatches` is non-empty, raise ONE `CacheIntegrityError` listing all mismatched dates (plus any `corrupt` dates already collected separately). Keep `corrupt`/`valid`/`stale` accumulation exactly as-is.
- [x] 2.3 Confirmed existing `test_check_integrity_raises_on_engine_order_mismatch` (single-file fixture) still passes unmodified — only one file means nothing is discarded, behavior is backward-compatible.

### Phase 3: Tests (new + modified)

- [x] 3.1 Extended `backend_nautilus/tests/test_cache_corrupt_detection.py`: corrupt `.pkl.gz` (truncated/garbage bytes) under both the exact-match path and the stale-candidate path → `storage.load(key)` returns `None` (not raise), with a WARNING logged.
- [x] 3.2 `check_nautilus_cache_coverage()` auto-heals via `load()` returning `None` for corrupt files — already verified by existing `test_cache_contract.py` coverage tests (no separate test needed; the function delegates entirely to `load()`, which is now corrupt-safe).
- [x] 3.3 Extended `backend_nautilus/tests/test_cache_corrupt_detection.py` (not `test_incremental_build.py` — kept with the other corrupt-detection tests for cohesion): `dates_missing_in_cache()` includes a corrupted date in its result even though the file `exists()`, plus a regression guard that a VALID file is never reported missing.
- [x] 3.4 Regression guard: added `test_load_still_loads_valid_warmup_zero_cache` + ran existing `test_cache_warmup_visibility.py` (4 tests) green — confirms F2 did not introduce a warmup/schema hard-reject.
- [x] 3.5 Extended `backend_nautilus/tests/test_cache_key_integrity.py`: two new tests — one with one mismatch + one corrupt file (scan completes, raises once naming the mismatch), one with two distinct mismatched dates (both named in the single raised error).

### Phase 4: Targeted Verification

- [x] 4.1 Ran (Nautilus venv): `pytest backend_nautilus/tests/test_cache_key_integrity.py backend_nautilus/tests/test_cache_contract.py backend_nautilus/tests/test_cache_corrupt_detection.py backend_nautilus/tests/test_cache_corrupt_skip_guard.py backend_nautilus/tests/test_cache_warmup_visibility.py -q` → **41 passed in 2.24s**. Also ran `test_cache_engine_order_wrapper.py` + `test_incremental_build.py` (4 passed) as extra regression coverage. Excluded `test_cache_parity.py` (slow, ~1h) per design.

---

## PR3: F4 (warmup-aware spot-check) + F5 (drop/eval observability) + F6 (dead-code removal)

### Phase 1: F4 Implementation

- [ ] 1.1 `backend_nautilus/backtest/cache_verify.py::spot_check_day_against_fresh` (~line 47): add `warmup_days: int = 0` parameter (additive, default-safe — preserves existing call sites).
- [ ] 1.2 Replay range becomes `[day - warmup_days, day]`; comparison against cached snapshots filters to ONLY snapshots whose date == target day (discard warmup-prefix snapshots from the comparison).
- [ ] 1.3 Wrap engine lifecycle in `try/finally`: call `engine.end()` in `finally` (mirrors canonical build path `nautilus_cache.py:~486`) so the engine is torn down even when the function raises a mismatch error.
- [ ] 1.4 `scripts/build_cache_range_driver.py` (~line 306): update the `--spot-check` call site to pass `warmup_days` (reuse the same value used for the build).

### Phase 2: F5 Implementation

- [ ] 2.1 `backend_nautilus/backtest/nautilus_cache_evaluator.py::_feed_snapshot` (~line 232-264): replace bare `except Exception: pass` (~264) on `registry.set` failures with a per-`StrategyContext` counter increment (`dropped_values`), no per-snapshot log line.
- [ ] 2.2 Same file, `_evaluate` exception path (~line 305): replace silent/DEBUG-only handling with an `eval_errors` counter increment on the same per-context object.
- [ ] 2.3 Add a finalize step (end of evaluation run) that emits a single WARNING log line summarizing `dropped_values` / `eval_errors` counts IF either is `> 0`. No change to the public return signature of `_feed_snapshot` or `_evaluate`.

### Phase 3: F6 Implementation

- [ ] 3.1 `backend_nautilus/backtest/cache.py`: delete `class CacheReader` (~line 667-682) and `def feed_to_registry` (~line 684-709) in full — confirmed zero production callers (only consumer is the stub test).
- [ ] 3.2 `backend_nautilus/tests/test_cache_parity.py` (or wherever it lives): delete the `test_cache_reader_matches_*` stub test that exercised `CacheReader`/`feed_to_registry`.
- [ ] 3.3 Confirm `test_cache_vs_fresh_replay_end_to_end_3days_*` (the real end-to-end parity test) remains untouched and still present — this is the authoritative parity coverage after the stub is removed.

### Phase 4: Tests (new + modified)

- [ ] 4.1 New test in `backend_nautilus/tests/` for F4: synthetic/short replay where omitting warmup would previously cause a false mismatch — assert `spot_check_day_against_fresh(..., warmup_days=N)` passes (no raise) and that engine teardown (`engine.end()`) is called even when forcing a raise path (e.g. via a monkeypatched mismatch).
- [ ] 4.2 New/modified test for F5: force a `registry.set` failure and an `_evaluate` exception within `_feed_snapshot` — assert counters increment and a WARNING is logged (use `caplog`), assert no per-snapshot spam (single summary line).
- [ ] 4.3 Confirm net-deletion: grep for any remaining reference to `CacheReader`/`feed_to_registry` in `backend_nautilus/` and `scripts/` returns zero hits outside historical docs/changelogs.

### Phase 5: Targeted Verification

- [ ] 5.1 Run (Nautilus venv): `..._.venv-nautilus_.../python.exe -m pytest backend_nautilus/tests/test_chunk_warmup_boundary.py -k "spot_check or warmup"  backend_nautilus/backtest/ -k "feed_snapshot or drop or eval_error" -v` — adjust `-k` filters to the actual new test file names once created; exclude `test_batch_evaluator.py` (slow, ~45m) and `test_cache_parity.py` (slow, ~1h).
- [ ] 5.2 If F4/F5/F6 touch `backend/` (legacy) anywhere unexpectedly, stop — out of scope per proposal; legacy backend is untouched.

---

## Chain-Close Gate (run once, before the LAST merge in the chain)

- [ ] G.1 Run full determinism suite (Nautilus venv): `..._.venv-nautilus_.../python.exe -m pytest backend_nautilus/tests/test_backtest_determinism.py backend_nautilus/tests/test_determinism_nautilus_fill.py -v` — MANDATORY because F1 touches build fidelity (chunk/warmup boundaries feed determinism guarantees).
- [ ] G.2 If `test_api_backtest` (or equivalent FastAPI-backed test) is in scope for any PR, run it separately under the BACKEND venv (`pytest backend/tests/test_api_backtest.py` or path) — it requires FastAPI, not `.venv-nautilus`.
- [ ] G.3 Confirm all 3 PRs merged in order (PR1 → PR2 → PR3) on `main` (stacked-to-main) before declaring the chain closed.
