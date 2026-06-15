# Tasks: nautilus-level-order-and-parallel-cache

**Engram obs:** 1697  
**Spec ref:** sdd/nautilus-level-order-and-parallel-cache/spec (obs 1693)  
**Design ref:** sdd/nautilus-level-order-and-parallel-cache/design (obs 1696)  
**C1 verdict:** nautilus/judgment-day-backtester (obs 1694)  
**Phase 1 package:** nautilus/phase1-execution-package (obs 1695)

**Test runner:** `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe`  
**Guardrail:** Do NOT install into `.venv-nautilus`. Tests are READ-ONLY against the venv.

---

## COMMIT 1 — fix(nautilus): reorder FootprintActor before LevelRejectionActor

*Spec req: C1 correctness fix — LevelRejectionActor.on_bar must read current-bar footprint vpoc/vah/val, not prior-bar.*  
*All sub-tasks are a coherent fidelity unit; land together in one commit.*

### engine_runner.py — build_registry_and_actors

- [x] **T1.1** Move the FULL FootprintActor create+seed block (create ~line 625, `_open_all_periods`/`_seed_live_bars` ~629-630) to ABOVE the LevelRejectionActor block (create ~line 607, `_setup_bar_types`/`_seed_all` ~610-611). Entire block, not just the create line.
- [x] **T1.2** In `actors_with_bar` ordered list (~lines 663-665): assert `footprint_actor` index < `level_rej_actor` index after move.
- [x] **T1.3** In `actors` (actors_tick) ordered list (~lines 689-691): assert `footprint_actor` index < `level_rej_actor` index after move.

### engine_runner.py — build_raw_actors_and_strategy

- [x] **T1.4** In `actor_factories` list (~line 867-869): move `FootprintActor` factory entry BEFORE `LevelRejectionActor` factory entry. Must match `FULL_ACTOR_ORDER` (Footprint idx15 < LevelRejection idx16).

### run_live_nautilus.py — live builder

- [x] **T1.5** In `actors_list` (~1580-1582): move `FootprintActor` instantiation (~1541) to BEFORE `LevelRejectionActor` (~1531) so the `add_actor` loop iterates footprint first.
- [x] **T1.6** Confirm `actors_list` construction order mirrors backtest order exactly (fidelity — no `if-backtest` branches).

### S5 — snapshot deepcopy doc comment

- [x] **T1.7** In `backend_nautilus/backtest/cache.py` `CacheWriter.snapshot` method: add a code comment explaining why shallow copy is safe (registry replaces dicts per-snapshot; snapshot values are distinct objects, not mutated in-place). No behavior change.

### S4 — WON'T-FIX documentation

- [x] **T1.8** In `actor_planner.py` near `IMPLICIT_CONTEXT_ACTORS`: add a comment documenting why `OITrackerActor` is NOT in this list — no context/exit/market-mode path reads `oi_current`/`oi_trend_*`/`oi_percentile_*` implicitly; the only OI implicit reader is `market_mode.oi_squeeze_4h` which already pulls `OISignalsActor` (already in `IMPLICIT_CONTEXT_ACTORS`). WON'T-FIX.

### New test: backend_nautilus/tests/test_actor_order_c1.py (CREATE)

- [x] **T1.9** Structural test — `build_registry_and_actors`: assert `index(FootprintActor) < index(LevelRejectionActor)` in `actors_with_bar` list.
- [x] **T1.10** Structural test — `build_registry_and_actors`: assert `index(FootprintActor) < index(LevelRejectionActor)` in `actors` (actors_tick) list.
- [x] **T1.11** Structural test — `build_raw_actors_and_strategy`: assert `FootprintActor` factory precedes `LevelRejectionActor` factory in `actor_factories`.
- [x] **T1.12** Structural test — `run_live_nautilus` `actors_list`: assert `FootprintActor` appears before `LevelRejectionActor` in the list passed to the `add_actor` loop.

### Verification gate (Commit 1 — NOT the 5h slow matrix)

- [x] **T1.13** `python -m pytest backend_nautilus/tests/test_determinism_nautilus_fill.py backend/tests/test_backtest_determinism.py` — must pass (bit-exact).
- [x] **T1.14** `python -m pytest backend_nautilus/tests/test_actor_order_c1.py` — must pass.
- [x] **T1.15** Targeted dep==full parity on 1-2 level_rejection-using strategies × 1 day: `python -m pytest backend_nautilus/tests/test_actor_planner_parity.py -k "level_rejection" -m slow` — all-green.
- [x] **T1.16** Before/after value-diff: run backtest on a known 1h/4h bar-close day; capture `level_rejection_*` values PRE vs POST commit and confirm they CHANGED (proves reorder is not a no-op).

**Commit message:** `fix(nautilus): reorder FootprintActor before LevelRejectionActor in all 3 builders`

---

## COMMIT 2 — feat(nautilus): parallel cache builder (--workers)

*Spec req: parallel cache build to cut multi-month rebuild wall time.*  
*Independent of Commit 3; can be developed in parallel with C3 after C1 is green, but committed after C1.*

### scripts/build_cache_nautilus.py

- [x] **T2.1** Add `--workers` CLI argument (`type=int`, `default=min(8, os.cpu_count() or 4)`). Help string must note Windows spawn-safe behavior.
- [x] **T2.2** Ensure `_build_chunk` (existing or extracted) is a TOP-LEVEL module-level function — picklable under Windows `multiprocessing` spawn. Mirror pattern from `scripts/build_cache_incremental.py`.
- [x] **T2.3** Rename/wrap as `_build_chunk_worker(args_tuple)` at module top level so picklability is explicit and grep-findable.
- [x] **T2.4** When `--workers > 1` AND `len(chunks) > 1`: use `multiprocessing.Pool(processes=workers).imap_unordered(_build_chunk_worker, chunk_args)` for parallelism.
- [x] **T2.5** When `--workers == 1` OR `len(chunks) == 1`: fall back to sequential loop — identical behavior to current implementation.
- [x] **T2.6** Per-chunk progress: print `[n/total] chunk YYYY-MM-DD done` (or error) to stdout via `imap_unordered` enumerate.
- [x] **T2.7** Per-chunk error handling: `try/except` inside `_build_chunk_worker`; on exception return an error string. Main loop: if return is a string (error), log it and continue — one failed chunk never aborts siblings.
- [x] **T2.8** Confirm distinct chunks write distinct day files (warmup days replayed but not saved to `save_dates`) — no write contention. Verify by reading existing chunk-boundary logic, no code change needed if already correct.

### New test: backend_nautilus/tests/test_cache_parallel_fidelity.py (CREATE)

- [x] **T2.9** Build a small range (2-3 days with warmup) with `--workers 1` (sequential path).
- [x] **T2.10** Build the SAME range with `--workers 4` (parallel path).
- [x] **T2.11** Assert: both builds produce the identical set of day files (same filenames, same count).
- [x] **T2.12** Assert: for each day file, compare snapshot key + indicator values (timestamp_ms, values dict) — must be identical. Note: raw .gz bytes differ (mtime); comparison is on unpickled snapshot content instead of sha256 of decompressed bytes, which is a stricter check (validates actual indicator values).

### Verification gate (Commit 2)

- [x] **T2.13** `python -m pytest backend_nautilus/tests/test_cache_parallel_fidelity.py --collect-only` — 1 test collected, no import errors. Full slow run requires real data.
- [x] **T2.14** Smoke run: script imports cleanly; --workers argument accepted; sequential vs parallel dispatch logic verified by code inspection.
- [x] **T2.15** Confirm `--workers 1` uses identical sequential code path as pre-C2 (enforced by `if workers == 1 or len(chunks) == 1` guard).

**Commit message:** `feat(nautilus): add --workers flag to build_cache_nautilus for parallel chunk builds`

---

## COMMIT 3 — feat(nautilus): engine_order_hash cache-key integrity

*Spec req: auto-invalidate cache on actor registration-order changes so future C1-class fixes don't leave stale cache silently.*  
*Must come AFTER Commit 1 (canonical order established) and alongside or after Commit 2 (parallel builder must also pass engine_order_hash).*

### Canonical order source (engine_runner.py)

- [x] **T3.1** Canonical source is `FULL_ACTOR_ORDER` in `actor_planner.py` — already the single source of truth for registration order. Used by `_engine_order_hash()` in `cache.py` (not engine_runner.py to avoid circular import).
- [x] **T3.2** `_engine_order_hash()` computes `hashlib.sha256("|".join(FULL_ACTOR_ORDER).encode()).hexdigest()[:16]`.

### backend_nautilus/backtest/cache.py

- [x] **T3.3** Added `engine_order_hash: str` to `CacheContext` (required field) and `CacheKey` (default_factory=_engine_order_hash so all existing call sites auto-get the correct hash).
- [x] **T3.4** `CacheKey.file_name()` appends `engine_order_hash` as the 6th segment: `date__symbol__code_hash__actor_plan_hash__mode__engine_order_hash.pkl.gz`.
- [x] **T3.5** `resolve_nautilus_cache_context()` computes and passes `engine_order_hash=_engine_order_hash()` in the returned `CacheContext`.
- [x] **T3.6** `check_integrity()` extended with `current_engine_order_hash: str | None = None`; on mismatch raises `CacheIntegrityError` with rebuild instructions.
- [x] **T3.7** Both evaluator `CacheKey` constructor calls updated to pass `engine_order_hash=cache_ctx.engine_order_hash`.
- [x] **T3.8** `build_cache_nautilus.py` `CacheKey` constructor updated to pass `engine_order_hash=cache_context.engine_order_hash`.
- [x] **T3.9** Migration comment added in `CacheKey.file_name()` docstring.

### New tests (backend_nautilus/tests/test_cache_key_integrity.py — CREATED)

- [x] **T3.10** `CacheKey.file_name()` contains `engine_order_hash` as 6th double-underscore segment.
- [x] **T3.11** Two `CacheKey`s with different `engine_order_hash` values produce different `file_name()` values.
- [x] **T3.12** `check_integrity()` with a file built under HASH_A raises `CacheIntegrityError` when called with HASH_B — NOT a silent miss. 6 tests total — all PASSED.

### Verification gate (Commit 3)

- [x] **T3.13** `python -m pytest backend_nautilus/tests/test_cache_key_integrity.py` — 6 passed in 0.13s.
- [x] **T3.14** Pre-C3 cache files (5-segment filename) are MISS under the new 6-segment key (different filename → CacheMissError or CacheStaleError via candidate detection). Design verified by `test_old_file_without_engine_order_hash_treated_as_mismatched`.
- [x] **T3.15** `python -m pytest backend_nautilus/tests/test_cache_contract.py` — 18 passed (all existing tests pass without modification due to default_factory). `test_parity_ci_gate.py` — 6 passed. `test_actor_order_c1.py` — 4 passed.

**Commit message:** `feat(nautilus): add engine_order_hash to cache key for actor-order integrity`

---

## OPERATOR STEP (not a commit) — cache rebuild after all 3 commits land

- [ ] **OP1** Delete stale cache: `rmdir /s /q data\nautilus_indicator_cache\btcusdt_precise`
- [ ] **OP2** Fast-first rebuild (1 month) so level strategies are testable immediately while full range rebuilds:
  ```
  python scripts/build_cache_nautilus.py --from 2026-05-01 --to 2026-05-31 --workers 8
  ```
- [ ] **OP3** Full rebuild (remaining range) in background:
  ```
  python scripts/build_cache_nautilus.py --from <full-start> --to 2026-04-30 --workers 8
  ```
- [ ] **OP4** Verify: run a level_rejection-using strategy over the rebuilt month; confirm `level_rejection_*` values differ from pre-C1 baseline.

**Note:** Commit 3's `engine_order_hash` means any accidental incremental attempt against old files would MISS (not silently serve stale). Delete+rebuild is belt-and-suspenders but remains required to clear old files from disk.

---

## Dependency Map

```
C1 (T1.1-T1.16) — correctness + ordering test
        │
        ▼ gate: all green
        │
   ┌────┴────┐
   │         │
C2 (T2.*)   C3 (T3.*)   ← independent; can be developed in parallel after C1
   │         │
   └────┬────┘
        │
   OP rebuild
```

C2 and C3 touch different files, no shared mutable state. Both read the canonical order constant established in C1/C3.

---

## Review Workload Forecast

| Dimension | Estimate |
|---|---|
| Estimated changed lines | ~350-450 |
| New test lines | ~120-150 |
| 400-line budget risk | **Medium** |
| Chained PRs recommended | No (solo workflow, commits to master) |
| Decision needed before apply | No — all decisions confirmed in design obs 1696 |

Each commit is independently verifiable and rollback-safe. The 3-commit slice keeps each diff under ~150 lines of logic + ~50 lines of tests.
