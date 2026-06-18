# Design: Nautilus Cache Fidelity Fixes

## Technical Approach

Four surgical bug fixes (A, B, C, E) plus a dead-code deletion (legacy bridge), all confined to the canonical `backend_nautilus/` engine. No indicator math, signal, or execution-truth logic changes. Each item maps to a chained PR (per proposal: PR1=A, PR2=E+B, PR3=C, PR4=bridge removal). The full determinism suite is the final merge gate only; each PR runs targeted tests.

## Architecture Decisions

### Decision A — add `catalog_helpers.py` to code-hash specific-file list
**Choice**: Append `backend_nautilus/data/catalog_helpers.py` to the `specific_file` loop in `_compute_hash_for_backend_nautilus()` (cache.py:141-147). Keep `simulator.py`/`metrics.py` excluded.
**Alternatives**: hash whole `backend_nautilus/data/` dir (rejected — ADR-4: specific files, not volatile dirs); deepen to full backtest dir (rejected — churn).
**Rationale**: `catalog_helpers` (`trade_ticks_from_df`, `bars_from_df`, `make_instrument`) produces the TradeTick/Bar objects actors compute off of; changes there alter published values without invalidating cache today. `simulator`/`metrics` consume finalized fills at evaluation-time, after stream values are read — correctly out of scope. **Intended side-effect: all existing caches invalidate once (operators rebuild).** This is correct — the stale cache WAS the bug.

### Decision B — honest build reporting via structured result + warn-and-report
**Choice**: `build_nautilus_cache()` returns a `CacheBuildReport` dataclass (`days_requested`, `days_cached`, `days_skipped_missing_parquet: list[str]`, `days_failed: list[str]`, `total_ticks`, `elapsed_s`). Missing parquet → record in `days_skipped_missing_parquet` + `_log.warning`. Per-day conversion/run exception → record in `days_failed` + `_log.warning` (full traceback at `_log.exception` when verbose). `engine.end()` bare `except: pass` → `except Exception: _log.debug(...)`. Default policy = **warn-and-report, not fail-loud**.
**Alternatives**: raise on first missing/failed day (rejected — driver does a full-range build then a coverage gate; failing mid-build would break incremental chunking and the driver's own gate). Keep the 3-tuple return (rejected — silent skips are the bug).
**Rationale**: The driver (`build_cache_range_driver.py:280`) already enforces completeness via a post-build `check_nautilus_cache_coverage()` filesystem gate, so partial builds via the driver ARE caught. The honest report makes `build_nautilus_cache()` self-describing for direct callers (tests, ad-hoc) without changing the driver contract. Determinism preserved — no new time/rng sources; report counters are deterministic functions of inputs.
**Compat note**: return type changes from `tuple[int,int,float]` to `CacheBuildReport`. Only call sites: the function's `__main__`/tests + driver. Driver does not consume the tuple positionally for its gate, so the change is contained.

### Decision C — shared one-level defensive copy on capture side
**Choice**: Extract a module-level helper `snapshot_registry_values(store: dict) -> dict` into `backend_nautilus/backtest/cache.py` (already imported by both capture sites):
```python
def snapshot_registry_values(store: dict[str, Any]) -> dict[str, Any]:
    """Copia defensiva de un nivel: aísla list/dict top-level por valor."""
    return {
        k: (list(v) if isinstance(v, list)
            else dict(v) if isinstance(v, dict)
            else v)
        for k, v in store.items()
    }
```
Use it in `CacheWriter.snapshot()` (cache.py:260-266) and `BarSnapshotActor.on_bar()` (bar_snapshot_actor.py:31-33). `nautilus_cache_evaluator._feed_snapshot()` (lines 238-242) keeps its inline equivalent (consume side, isolation contract) — optionally refactored to call the same helper for symmetry. Replace the misleading "S5 WON'T-FIX" docstring with the real rationale.
**Alternatives**: full `copy.deepcopy` (rejected — ~900+ keys × N 5m snapshots/day; cost scales with history-list sizes per bar-close); leave as-is (rejected — `CacheWriter._snapshots` accumulates ALL day snapshots in memory before a single `save()`, so a shared nested list ref like `cvd_history_{tf}` retro-mutates earlier entries).
**Rationale**: Root cause is the capture/consume asymmetry — the team already applied one-level copy on consume side only. **No doubly-nested mutable containers (dict-of-lists / list-of-dicts) confirmed in the registry stream**, so one level is sufficient. **Performance**: one extra dict comprehension + shallow list/dict copy per ~900 keys at each 5m bar close (~288 snapshots/day) — microseconds per snapshot, negligible vs replay cost.

### Decision E — atomic write via tempfile + os.replace
**Choice**: In `CacheStorage.save()` (cache.py:299-324), write to a `NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False)`, `f.flush()` + `os.fsync(f.fileno())` inside the gzip stream close, then `os.replace(tmp_path, path)`. Wrap in try/finally to unlink the temp on failure. `save_empty()` delegates to `save()`, so it inherits atomicity for free.
**Alternatives**: write-then-rename with `os.rename` (rejected — not atomic on win32 when target exists); no-op (rejected — interrupted build leaves truncated `.pkl.gz` at final name; `exists()` returns True → incremental skips it → silent corruption).
**Rationale**: `os.replace` is atomic on both POSIX and win32 even when the target exists (this is the documented difference from `os.rename`). Same-dir temp guarantees the rename stays on one filesystem.

### Decision — legacy bridge removal
**Choice**: Delete `backend_nautilus/backtest/legacy_cache_bridge.py` (entire file). Remove the `--use-indicator-cache` argparse arg (run_backtest_nautilus.py:198-201) and its entire handling branch (lines 1340-1462, ~123 lines ending at the `return`). Drop any flag mention from `docs/NAUTILUS_BACKTESTER_USAGE.md`.
**Alternatives**: deprecate-with-warning (rejected — user migrated fully to `--use-nautilus-cache`; it is a fidelity-divergence source). Keep and fix its internal bugs (rejected — moot once deleted).
**Rationale**: Only production reference is run_backtest_nautilus.py. Nothing in legacy `backend/` imports it (one-way Nautilus→old-cache). The OLD indicator cache + `scripts/run_backtest.py` are untouched (separate consumer). After removal, argparse + downstream must still parse and run without the flag — verified the branch ends cleanly with `return`, so deletion leaves the function structurally valid.

## Data Flow

    aggTrades.parquet ──catalog_helpers──→ TradeTick/Bar ──→ BacktestEngine ──→ Actors ──→ Registry._store
                          (A: now hashed)                                                       │
                                                                                    BarSnapshotActor.on_bar()
                                                                                    + CacheWriter.snapshot()
                                                                                    (C: one-level copy via shared helper)
                                                                                                 │
                                                                          CacheStorage.save() (E: tmp+fsync+os.replace)
                                                                                                 │
                                                            build_nautilus_cache() → CacheBuildReport (B: honest counts)

## File Changes

| File | Action | Description |
|------|--------|-------------|
| `backend_nautilus/backtest/cache.py` | Modify | A: add catalog_helpers to hash list. C: add `snapshot_registry_values()` helper + use in `CacheWriter.snapshot()`, fix docstring. E: atomic write in `save()`. |
| `backend_nautilus/backtest/nautilus_cache.py` | Modify | B: `CacheBuildReport` dataclass + honest counters, replace bare `continue`/`except: pass`. |
| `backend_nautilus/backtest/bar_snapshot_actor.py` | Modify | C: use `snapshot_registry_values()` in `on_bar()`. |
| `backend_nautilus/backtest/nautilus_cache_evaluator.py` | Modify (optional) | C: refactor `_feed_snapshot()` to call shared helper for symmetry. |
| `backend_nautilus/backtest/legacy_cache_bridge.py` | Delete | Dead bridge — fidelity-divergence source. |
| `scripts/run_backtest_nautilus.py` | Modify | Remove `--use-indicator-cache` arg + ~123-line branch. |
| `docs/NAUTILUS_BACKTESTER_USAGE.md` | Modify | Drop legacy-flag mention. |
| `backend_nautilus/tests/test_code_hash_expansion.py` | Modify | A: add `test_catalog_helpers_included_in_code_hash`. |
| `backend_nautilus/tests/test_cache_snapshot_isolation.py` | Create | C: list-mutation-after-snapshot repro. |
| `backend_nautilus/tests/test_cache_atomic_write.py` | Create | E: interrupted/temp-write → no partial file at canonical path. |
| `backend_nautilus/tests/test_nautilus_cache_build_report.py` | Create | B: missing-parquet fixture → report counts skipped, no crash. |

## Interfaces / Contracts

```python
@dataclass
class CacheBuildReport:
    days_requested: int
    days_cached: int
    days_skipped_missing_parquet: list[str]
    days_failed: list[str]
    total_ticks: int
    elapsed_s: float
```

## Testing Strategy

| Item | Layer | What to Test | Approach |
|------|-------|-------------|----------|
| A | Unit | catalog_helpers byte-mutation changes hash; simulator.py/metrics.py do NOT | Mirror `test_code_hash_expansion.py`: copy file to tmp, mutate bytes, assert hash differs; assert mutating excluded files leaves hash stable |
| B | Unit | missing-parquet day → report records skip, build continues | Fixture dir with one missing day; assert `days_skipped_missing_parquet`, `days_requested` vs `days_cached` |
| C | Unit | mutate a captured list value post-snapshot → snapshot unaffected | Publish list value, snapshot, mutate source list, assert captured copy unchanged |
| E | Unit | no partial file visible at canonical path on write failure | Test helper directly / simulate interruption; assert `exists()` False, no `.tmp` leftover |
| All | Integration | full determinism suite (`test_backtest_determinism.py`, `test_determinism_nautilus_fill.py`) | FINAL merge gate only — not per-PR |

## Migration / Rollout

Operators must rebuild all Nautilus caches once after PR1 (A) lands — code_hash changes invalidate existing artifacts (intended). No data migration. Bridge removal needs no migration (no callers).

## Open Questions

- [ ] None blocking. Item D (warmup_days in CacheKey) is explicitly deferred to a follow-up change.
