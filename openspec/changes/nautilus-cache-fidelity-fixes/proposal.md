# Proposal: Nautilus Cache Fidelity Fixes + Legacy Bridge Removal

## Intent

A 6-agent adversarial review ("judgment day") of the canonical Nautilus cache/replay surfaced five confirmed defects: an incomplete `code_hash` that can serve stale cache as fresh, silent error/missing-data swallowing that lets a partial build report as complete, a shallow snapshot copy that lets later mutations retroactively corrupt earlier in-memory snapshots, a non-atomic cache write that can leave an unloadable file blocking incremental rebuilds, and a now-dead legacy indicator-cache bridge (the user migrated fully to `--use-nautilus-cache`).

Each item maps to one of the project's two non-negotiable invariants: **FIDELITY backtest ↔ live/paper/real** (A, C) and **output honesty / determinism** (A, B, C, E). The legacy bridge is removed because it is dead weight AND a documented fidelity-divergence source (it fabricates higher-TF OHLCV). This change is bug fixes + a deletion — not a new feature.

## Scope

### In Scope
- **A (CRITICAL)** — Add `backend_nautilus/data/catalog_helpers.py` to the specific-file list in `_compute_hash_for_backend_nautilus()` (`cache.py:116-149`). It produces the TradeTick/Bar objects actors compute off of; today a change there does NOT invalidate the cache.
- **B (WARNING)** — Make `build_nautilus_cache()` honest: track and report `days_attempted` / `days_cached` / `days_skipped_missing_parquet` / failed days; replace bare `continue` and `except: pass` (`nautilus_cache.py:258-259, 271-274, 321-322`) with logged, counted handling.
- **C (WARNING, real)** — Fix shallow snapshot copy asymmetry: apply the existing one-level defensive copy (already in `nautilus_cache_evaluator.py:239-240`) to `CacheWriter.snapshot()` (`cache.py:264`) and `BarSnapshotActor.on_bar()`. Correct/remove the misleading "S5 WON'T-FIX" docstring.
- **E (WARNING)** — Atomic cache write: temp file + `os.replace` in `save()` and `save_empty()` (`cache.py:299-324`).
- **Bridge removal** — Delete `backend_nautilus/backtest/legacy_cache_bridge.py` entirely; remove the `--use-indicator-cache` argparse option and its ~85-line handling branch in `scripts/run_backtest_nautilus.py:1340+`; drop any mention from `docs/NAUTILUS_BACKTESTER_USAGE.md`.

### Out of Scope (explicit non-goals)
- **D (warmup_days in CacheKey)** — DEFERRED follow-up. Real collision risk only if an operator changes `--warmup-days` for overlapping ranges without `--force`; mitigated today by documented operational discipline (consistent 14d default). Decide separately after this change ships.
- **Legacy `backend/` engine** — UNTOUCHED. Powers live supervisor, FastAPI, AI Engine, LLM Generator. Nothing there imports the bridge; removal is one-way Nautilus→old-cache only.
- **Old indicator cache** (`scripts/build_cache_incremental.py`, `data/indicator_cache/`) and **`scripts/run_backtest.py`** — UNTOUCHED. Separate consumer of the same on-disk format serving the legacy engine.
- **`simulator.py` / `metrics.py`** — Correctly excluded from the stream hash. They consume already-finalized objects at EVALUATION time (fees/PnL/equity), not stream time. No change.
- No indicator math, signal cadence, or execution-truth changes.

## Capabilities

### New Capabilities
None.

### Modified Capabilities
- `fidelity`: Add scenarios — (A) `catalog_helpers.py` byte-mutation changes `code_hash`; (C) a list value mutated after snapshot capture leaves the captured snapshot unchanged; (E) an interrupted write leaves no file visible at the canonical path (`exists()` returns False).
- `cache-honesty`: `build_nautilus_cache()` returns/reports accurate attempted-vs-cached-vs-skipped day counts instead of silently skipping.

## Approach

Bug-fix-by-bug-fix, sliced into a 4-PR auto-chain ordered by file overlap and risk class:

1. **PR1 — Item A.** Add `catalog_helpers.py` to the specific-file list (ADR-4: specific files, not whole `backend_nautilus/data/` dir). New test mirrors `test_code_hash_expansion.py` byte-mutation-and-rehash pattern (`test_catalog_helpers_included_in_code_hash`). Smallest, highest criticality, isolated.
2. **PR2 — Items E + B.** Both touch the `nautilus_cache.py` build loop — grouped to avoid re-touching the same function twice. E adds tmp+`os.replace` in `CacheStorage.save()`/`save_empty()`; B adds honest counting/logging. New atomic-write test (interrupt/helper-level), plus assert `build_nautilus_cache()` reports skipped days.
3. **PR3 — Item C.** Touches `cache.py` (different method from PR2) + `bar_snapshot_actor.py`. Sequenced after PR2 to avoid `cache.py` merge conflicts. New corruption-repro test: publish a list value, capture snapshot, mutate the list, assert the captured copy is unaffected. One-level copy only (`{k: list(v) if isinstance(v,list) else dict(v) if isinstance(v,dict) else v ...}`) — full deepcopy NOT justified (~900+ keys × N snapshots/day; no doubly-nested mutable containers found).
4. **PR4 — Bridge removal.** Deletes `legacy_cache_bridge.py` + the CLI flag/branch. Touches different files than PR1-3 (except `run_backtest_nautilus.py`, which none of PR1-3 touch) — independent; could go first.

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend_nautilus/backtest/cache.py` | Modified | A: add catalog_helpers to hash; C: one-level copy in `CacheWriter.snapshot()` + fix docstring; E: atomic `save()`/`save_empty()` |
| `backend_nautilus/backtest/nautilus_cache.py` | Modified | B: honest day counting + logged handling (lines 258-259, 271-274, 321-322) |
| `backend_nautilus/indicators/bar_snapshot_actor.py` | Modified | C: one-level defensive copy in `on_bar()` |
| `backend_nautilus/backtest/legacy_cache_bridge.py` | Deleted | Dead bridge, fabricated higher-TF OHLCV; bugs mooted by deletion |
| `scripts/run_backtest_nautilus.py` | Modified | Remove `--use-indicator-cache` arg + ~85-line branch |
| `docs/NAUTILUS_BACKTESTER_USAGE.md` | Modified | Drop `--use-indicator-cache` mention if present |
| `backend_nautilus/tests/test_code_hash_expansion.py` | Modified | A: add `test_catalog_helpers_included_in_code_hash` |
| `backend_nautilus/tests/` (new) | New | C: snapshot-mutation-isolation test; E: atomic-write test |

## Test Strategy

- **A**: extend existing `test_code_hash_expansion.py` (WS-B.5) byte-mutation pattern — mutate `catalog_helpers.py`, assert hash changes.
- **B**: assert `build_nautilus_cache()` returns/reports skipped-day counts when a parquet is missing (no existing test).
- **C**: new focused repro — mutate a captured list value, assert isolation (no existing test; reproduces corruption without full CVD wiring).
- **E**: new atomic-write test at helper level — interrupted/partial write leaves no visible canonical file (no existing test).
- **Determinism suite** (`test_backtest_determinism.py`, `test_determinism_nautilus_fill.py`) is heavy/slow per CLAUDE.md — run ONLY as the final merge gate, NOT per-PR.

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| A invalidates all existing caches (hash change) | Expected/intended | Operators rebuild once; this is the point — stale cache was a fidelity bug |
| C one-level copy misses doubly-nested mutable containers | Low | None found in reviewed indicator outputs; matches existing `_feed_snapshot` pattern; deeper nesting would be a separate follow-up |
| E `os.replace` semantics on Windows | Low | `os.replace` is atomic cross-platform when target exists (unlike `os.rename`); test on the dev platform (win32) |
| Bridge removal breaks a hidden consumer | Very low | Repo-wide grep found only the bridge file + `run_backtest_nautilus.py`; no `backend/`, no test imports |
| Determinism regression from snapshot/copy changes | Medium | Final-gate determinism suite is mandatory before the chain merges |

## Rollback Plan

Each PR is an independent revert unit. PR1 (A) and PR4 (bridge) are fully isolated. PR2/PR3 share `cache.py` but touch different methods; revert in reverse order (PR3 then PR2) if needed. A failed determinism final gate blocks the chain merge, not individual PR iteration — revert the offending PR and re-run.

## Dependencies

- `backend_nautilus/tests/test_code_hash_expansion.py` — pattern to mirror for A.
- `backend_nautilus/backtest/nautilus_cache_evaluator.py:239-240` — the one-level copy pattern C mirrors.
- `scripts/build_cache_range_driver.py` Stage-1 coverage gate — downstream net that already catches some silent skips; B makes the builder honest regardless of caller.

## Success Criteria

- [ ] A: mutating `catalog_helpers.py` changes `code_hash`; new test passes.
- [ ] B: `build_nautilus_cache()` reports attempted/cached/skipped/failed day counts; no silent `continue`/`except: pass`.
- [ ] C: captured snapshots are immune to post-capture mutation of list/dict values; misleading docstring corrected; new test passes.
- [ ] E: interrupted write leaves no visible file at the canonical path; `exists()` returns False; new test passes.
- [ ] Bridge: `legacy_cache_bridge.py` deleted; `--use-indicator-cache` gone; repo grep for `legacy_cache_bridge|LegacyCacheBridge|run_cached_backtest|use-indicator-cache` finds only archive/docs.
- [ ] Final gate: determinism suite passes bit-exact before chain merge.
- [ ] Legacy `backend/`, old indicator cache, and `scripts/run_backtest.py` untouched.
