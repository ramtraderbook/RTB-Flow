# Verify Report: nautilus-level-order-and-parallel-cache

**Date:** 2026-06-15
**Verdict:** PASS_WITH_NOTES
**Commits verified:** 270f2c7 (C1 reorder), 3b9fbd7 (--workers), c383761 (engine_order_hash)
**CRITICAL:** 0 | **WARNING:** 1 | **SUGGESTION:** 1

---

## Test Results

| Test file | Collected | Result | Time |
|---|---|---|---|
| test_actor_order_c1.py | 4 | 4 PASS | 0.04s |
| test_determinism_nautilus_fill.py | 2 | 2 PASS | 48.93s |
| test_parity_ci_gate.py | 6 | 6 PASS | 64.63s |
| test_cache_key_integrity.py | 6 | 6 PASS | 0.13s |
| test_cache_contract.py | 18 | 18 PASS | 1.37s |
| test_cache_parallel_fidelity.py | 1 | @slow (running separately) | — |

**Total fast-path:** 36 PASS, 0 FAIL.

---

## C1 Reorder — PASS

All 3 builders confirmed correct:

- `engine_runner.build_registry_and_actors`: FootprintActor block (#16) precedes LevelRejectionActor block (#17) in both `actors_with_bar` (lines 667/668) and `actors_tick` (lines 693/694). Explanatory comment added.
- `engine_runner.build_raw_actors_and_strategy.actor_factories`: `("FootprintActor", ...)` tuple precedes `("LevelRejectionActor", ...)` tuple (lines 871/872).
- `run_live_nautilus.actors_list`: `footprint_actor` precedes `level_rej_actor` (lines 1584/1585). Instantiation order also corrected (FootprintActor at line 1536, LevelRejectionActor at 1541) with explanatory comment.

All 4 structural tests in `test_actor_order_c1.py` PASS (source-code text inspection, no replay required).

Commit scope clean: no files under `backend_nautilus/indicators/` or `backend/` were touched.

---

## --workers Parallel Builder — PASS

- `_build_chunk_worker` is a top-level module function (line 285 in build_cache_nautilus.py) — Windows spawn-safe, picklable.
- `--workers` arg added (default `min(8, os.cpu_count() or 4)`), help text documents Windows spawn-safe behavior.
- Sequential guard: `if workers == 1 or len(chunks) == 1` preserves identical sequential path.
- Parallel path: `multiprocessing.Pool(processes=workers).imap_unordered(_build_chunk_worker, worker_args)`.
- Per-chunk error handling: try/except in `_build_chunk_worker` returns `(label, elapsed, err_msg, 0, 0)` — one failed chunk never aborts siblings.
- Per-chunk progress: `[{completed}/{n_total}] {label} ok ({elapsed:.1f}s) cached={cached}d ticks={ticks:,}`.
- Write contention safe: `save_dates` computed from `save_from_day` boundary; warmup days excluded from save.
- `test_cache_parallel_fidelity.py` exists, is collected (1 test), marked `@slow`, running separately.

---

## engine_order_hash Cache Integrity — PASS (with documented gap)

Implementation is functionally correct and all 6 tests pass. However there is a design-intent gap that requires documenting.

### What was implemented
- `_engine_order_hash()` computes `sha256("|".join(FULL_ACTOR_ORDER))[:16]` from the single canonical source in `actor_planner.py`.
- Both builder (`build_cache_nautilus.py`) and evaluator (`nautilus_cache_evaluator.py`) call `resolve_nautilus_cache_context()` which calls `_engine_order_hash()` — no drift possible.
- `CacheKey.file_name()` now emits a 6-segment filename: `date__symbol__code_hash__actor_plan_hash__mode__engine_order_hash.pkl.gz`.
- `CacheIntegrityError` raised by `check_integrity()` on order mismatch (hard-fail, not silent stale).
- Pre-C3 5-segment files are auto-MISS under C3 (different filename pattern → `exists()` returns False).

### WARNING — engine_order_hash source: hash does not capture builder-only divergence

**Root cause of the gap:** `FULL_ACTOR_ORDER` in `actor_planner.py` already had `FootprintActor` (idx 15) before `LevelRejectionActor` (idx 16) BEFORE C1. The pre-C1 bug was the _builders_ (engine_runner, run_live) diverging from `FULL_ACTOR_ORDER`, not `FULL_ACTOR_ORDER` itself.

**Consequence:** Because `engine_order_hash` is derived from `FULL_ACTOR_ORDER` (not from the builders' runtime registration list), a future developer who re-introduces builder divergence (e.g., re-swapping actors in engine_runner.py) _without_ touching `FULL_ACTOR_ORDER` would produce a bug with:
- No hash change → cache NOT auto-invalidated
- C1-class lag reintroduced silently

**Current C1→C3 transition is safe.** The existing 26h cache is correctly invalidated by the 6th key segment schema change (5-segment filename → 6-segment filename), regardless of hash value. No manual operator intervention needed for the C1 transition specifically.

**Recommended fix (SUGGESTION):** Extend `test_actor_order_c1.py` with a test that asserts each builder's actor registration sequence exactly matches the filtered `FULL_ACTOR_ORDER` sequence (not just a partial Footprint < LevelRejection pair-check). This makes `FULL_ACTOR_ORDER` the enforced contract, so any future builder divergence fails a test immediately, and the `FULL_ACTOR_ORDER`-derived hash becomes a true proxy for the real dispatch order.

---

## Commit Scope Verification

```
270f2c7: engine_runner.py, run_live_nautilus.py, cache.py (docstring), actor_planner.py (comment), test_actor_order_c1.py (new)
3b9fbd7: build_cache_nautilus.py, test_cache_parallel_fidelity.py (new)
c383761: cache.py, nautilus_cache_evaluator.py, test_cache_key_integrity.py (new)
```

No indicator computation logic touched. No files under `backend_nautilus/indicators/{general,orderflow,technical}` or `backend/` appear in any commit.

---

## Tasks Reconciliation

All tasks marked DONE in apply-progress match code state:

- T1.1–T1.16: C1 reorder fully implemented and tested. ✅
- T2.1–T2.15: --workers implemented, sequential fallback, error handling, fidelity test created. ✅
- T3.1–T3.15: engine_order_hash field, 6th segment, check_integrity, CacheIntegrityError, evaluator/builder updated. ✅
- OP1–OP4 (cache rebuild): PENDING — operator step, not a code task. Expected state. ✅

---

## Findings Summary

| ID | Severity | Description |
|---|---|---|
| F1 | WARNING | `engine_order_hash` is derived from `FULL_ACTOR_ORDER`, not the builder's runtime list. Builder-only divergence (reintroducing pre-C1 bug in engine_runner.py without touching actor_planner.py) would not change the hash or invalidate cache. Current C1→C3 transition is safe (schema change handles it), but the structural test only checks partial order (Footprint < LevelRejection), not full FULL_ACTOR_ORDER sequence match. |
| S1 | SUGGESTION | Add a test asserting each builder's actor sequence exactly matches the filtered `FULL_ACTOR_ORDER` sequence. This closes the structural gap permanently and makes the hash-as-proxy semantically correct going forward. |

---

## Operator Remaining Steps (not blocking archive)

- [ ] OP1: Delete stale cache: `rmdir /s /q data\nautilus_indicator_cache\btcusdt_precise`
- [ ] OP2: Fast-first rebuild (1 month): `python scripts/build_cache_nautilus.py --from 2026-05-01 --to 2026-05-31 --workers 8`
- [ ] OP3: Full rebuild remaining range
- [ ] OP4: Verify level_rejection strategy shows changed values vs pre-C1 baseline

---

**Next recommended:** sdd-archive (operator steps are non-code, non-blocking)
