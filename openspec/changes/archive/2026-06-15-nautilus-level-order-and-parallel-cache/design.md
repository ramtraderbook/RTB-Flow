# Design: Nautilus Level-Order Fix + Parallel Cache Build

## Technical Approach

Three independent, separately-verifiable workstreams: (C1) fix actor bar-dispatch order so `LevelRejectionActor.on_bar` reads the CURRENT period's `footprint_vpoc/vah/val_{1h,4h}` instead of the previous period (1h/4h lag); (P) parallelize `build_cache_nautilus.py` chunks via a process pool mirroring the legacy `build_cache_incremental.py`; (H) harden the cache key so future actor-order changes auto-invalidate. S4/S5 are verify-then-decide. FIDELITY is the gate: backtest==live order stays identical; parallel==sequential output stays byte-identical; bit-exact determinism.

## Architecture Decisions

### Decision 1 — C1 reorder (Footprint before LevelRejection)
**Choice**: Move Footprint earlier in all 3 builders. (a) `engine_runner.build_registry_and_actors`: move the full Footprint create+seed block (~622-634) ABOVE the LevelRejection block (~604-611), and reorder `footprint_actor` before `level_rej_actor` in BOTH `actors_with_bar` (663/665) and `actors_tick` (689/691). (b) `build_raw_actors_and_strategy.actor_factories` (867/869): place `FootprintActor` before `LevelRejectionActor`. (c) `run_live_nautilus.py`: instantiate Footprint (1541) before LevelRejection (1531) and order it earlier in `actors_list` (1580/1582). All three must match `FULL_ACTOR_ORDER`.
**Confirmed**: `LevelRejection._seed_all` does NOT cross-read footprint (only sets warmup flags) — seed order is irrelevant; only `on_bar` dispatch order matters. Moving the whole block is still done for coherence/readability.
**Alternatives**: branch `if backtest` reorder (rejected — violates single-code-path / fidelity); only fix engine_runner (rejected — live would diverge → fidelity break).
**Rationale**: Nautilus dispatches `on_bar` in registration order; symmetric reorder preserves backtest↔live fidelity while fixing correctness.

### Decision 2 — Verification gate (pragmatic, not the 5h matrix)
**Choice**: PR gate (fast, ~min): (1) determinism ×N — `test_determinism_nautilus_fill.py` + `test_backtest_determinism.py` bit-exact; (2) NEW structural test asserting `index(Footprint) < index(LevelRejection)` in the bar-dispatch list of all 3 builders; (3) targeted parity dep==full on 1-2 level_rejection strategies × 1 day; (4) before/after value-diff proving `level_rejection_*` actually CHANGED on a known 1h/4h day. Nightly/manual: full `test_actor_planner_parity.py -m slow`.
**Alternatives**: run full 5h matrix in PR gate (rejected — redundant: C1 reorders dep AND full identically, so parity holds by construction; the matrix proves dep==full, not absolute correctness).
**Rationale**: (1)+(2)+(3)+(4) prove fidelity preserved AND the fix has effect at a fraction of the cost; matrix stays as nightly defense-in-depth.

### Decision 3 — Parallel cache builder (`--workers`)
**Choice**: Add `--workers` (default 8). Refactor `main()` chunk loop: when `workers>1 and len(chunks)>1`, use `multiprocessing.Pool(processes=workers).imap_unordered` over a top-level `_build_chunk_worker(args_tuple)` that calls existing `_build_chunk`; else keep the sequential path. Pass picklable args (argparse Namespace + chunk + save_from). Progress: per-chunk completion `[n/total]`; per-chunk `try/except` returns an error string, one failure never aborts siblings.
**Why safe**: chunks are already independent units with their own warmup, and distinct chunks write DISTINCT day files (warmup days are replayed but filtered out of `save_dates`) → no write contention, no cross-chunk state.
**Fidelity test**: build a small range both ways (workers=1 vs workers=4), assert identical file SET and identical decompressed snapshot values/sha256 — compare snapshot CONTENT, not raw `.gz` bytes (gzip mtime differs).
**Alternatives**: thread pool (rejected — CPU-bound replay, GIL); async tasks in one process (rejected — Nautilus engine per chunk is not cooperatively async).

### Decision 4 — Cache-key integrity hardening
**Choice**: Add explicit `engine_order_hash` to `CacheContext` + `CacheKey`, computed from a canonical ordered actor-registration list exposed once and used by both builder and evaluator (`resolve_nautilus_cache_context`). Append it as a 6th segment in `CacheKey.file_name()`; extend `check_integrity`/validation to compare it.
**Alternatives**: fold engine order into `actor_plan_hash` (rejected — that hash is planner-derived from `FULL_ACTOR_ORDER`, decoupled from the engine's actual registration order, so it would NOT capture engine drift); do nothing + rely on manual delete (rejected — that is exactly the silent-stale-cache gap this change closes).
**Rationale**: C1 changes the engine registration order → `engine_order_hash` changes → old keys mismatch. Adding the field also changes `file_name()` for ALL keys, so the existing 26h cache becomes invalid-by-key.
**Migration**: strict loader treats unmatched/old-segment files as cache-MISS (`exists()` false → uncovered → rebuild) and hard-fails on found-vs-expected mismatch — never silently serves stale values.

### Decision 5 — S4 (OITrackerActor implicit context)
**Choice**: WON'T-FIX. No context/exit/market-mode path reads `oi_current/oi_trend_*/oi_percentile_*`; the only implicit OI reader is `market_mode.py` (`oi_squeeze_4h`), and its `OISignalsActor` is ALREADY in `IMPLICIT_CONTEXT_ACTORS`. Adding `OITrackerActor` would bloat every dep-plan with no consumer. Document the finding.

### Decision 6 — S5 (snapshot deepcopy)
**Choice**: Document-only. Verified not corrupting (registry replaces dicts; snapshot values are distinct objects). Add a code comment in `CacheWriter.snapshot` explaining why shallow is safe. No blanket deepcopy (would cost 910 keys × N snapshots unmeasured).

## Data Flow

    on_bar(1h/4h close) dispatched in registration order:
      ...→ FootprintActor.on_bar  (publishes footprint_vpoc/vah/val_{tf})
         → LevelRejectionActor.on_bar (reads CURRENT footprint_* → no lag)

    build_cache_nautilus:
      chunks ──► Pool(workers) ──► _build_chunk (independent, own warmup)
                                      │  writes distinct day .pkl.gz
      CacheKey += engine_order_hash ──┘  old 5-seg files → miss → rebuild

## File Changes

| File | Action | Description |
|------|--------|-------------|
| `backend_nautilus/backtest/engine_runner.py` | Modify | Move Footprint block before LevelRejection; reorder both bar/tick lists; reorder `actor_factories`; expose canonical order helper for hash |
| `scripts/run_live_nautilus.py` | Modify | Instantiate + order Footprint before LevelRejection (live parity) |
| `backend_nautilus/backtest/cache.py` | Modify | Add `engine_order_hash` to `CacheContext`/`CacheKey`/`file_name`/`resolve`/`check_integrity` |
| `scripts/build_cache_nautilus.py` | Modify | Add `--workers`; `_build_chunk_worker`; `multiprocessing.Pool` branch + progress |
| `backend_nautilus/tests/test_actor_order_c1.py` | Create | Assert Footprint idx < LevelRejection idx in all 3 builders |
| `backend_nautilus/tests/test_cache_parallel_fidelity.py` | Create | parallel==sequential snapshot equality |

## Testing Strategy

| Layer | What | Approach |
|-------|------|----------|
| Unit | Actor order in 3 builders | structural index assertion |
| Unit | engine_order_hash changes on reorder | hash before/after fixture |
| Integration | C1 effect | before/after `level_rejection_*` value-diff on known 1h/4h day |
| Integration | dep==full parity | targeted 1-2 strategies × 1 day (fast) |
| Integration | parallel==sequential | snapshot sha256 equality, small range |
| Determinism | bit-exact ×N | existing determinism suites |
| Nightly | full planner-parity | `-m slow` matrix |

## Migration / Rollout

1. Land C1 + ordering test (commit 1). 2. Land parallel workers + fidelity test (commit 2). 3. Land `engine_order_hash` (commit 3). 4. Operator rebuild: delete `data/nautilus_indicator_cache/btcusdt_precise/`, then `build_cache_nautilus.py --from <1-month> --to <...> --workers 8` FIRST (user develops level strategies immediately) while the full 105-day parallel rebuild runs. Commits to master, conventional, no Co-Authored-By.

## Review Workload Forecast

- Estimated changed lines: ~350-450 (mostly block moves + ~120 lines new tests).
- 400-line budget risk: **Medium**.
- Recommended slicing: 3 commits — (1) C1+ordering test, (2) parallel workers+fidelity test, (3) engine_order_hash. Each is independently verifiable and rollback-safe.
- Chained PRs recommended: **No** (solo workflow → commits to master, not PRs; slice via commits).
- Decision needed before apply: **No** (slicing is unambiguous).

## Open Questions

- [ ] None blocking. Confirm exact 1-month range for the fast-first rebuild at apply time.
