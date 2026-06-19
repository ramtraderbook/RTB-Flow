# Design: nautilus-cache-r3-corrupt-wiring-warmup

## Technical Approach

Three stacked-to-main PRs, independent file sets, each a clean revert. PR1 restores
build-fidelity (F1) by aligning the CLI chunker with the already-correct facade in
`nautilus_cache.py`. PR2 completes the corrupt-detection contract (F2) and integrity-
report completeness (F3) in `cache.py` only. PR3 fixes the diagnostic spot-check (F4),
adds drop/eval observability (F5), and deletes dead `CacheReader` + its false-confidence
stub (F6). Ground truth for warmup behaviour is the facade; ground truth for engine
teardown is the canonical build path. Targeted unit tests per finding; full determinism
gate runs ONCE at chain close.

## Architecture Decisions

| # | Decision | Choice | Rejected | Rationale |
|---|----------|--------|----------|-----------|
| D1 | F1 chunker | Add `and i > 0` to `_chunk_days`; track explicit `chunk_warmup_counts` list; drive dry-run slice + `save_from` from that list, NOT from `len(chunk) > warmup`. | Keep `len(chunk)>warmup` inference | Facade comment (nautilus_cache.py:301-306) warns the length inference misclassifies real requested days as warmup. Mirror the proven facade. |
| D2 | F1 fixture | SYNTHETIC parquet (2-3 tiny days, a few trade rows each) under a tmp data_dir; OR pure unit test on `_chunk_days` + the slice/dispatch helpers with no I/O. | Real 155M-trade parquet | Keeps warmup-boundary test in the fast tier; the boundary is pure date arithmetic — no replay needed. |
| D3 | F2 corrupt-safe load | Wrap `_read_raw`/`_raw_key` (both the candidate-path branch ~496 AND the main read ~500) in try/except `_is_corrupt`-style → log WARNING + return `None`. Same contract as missing/stale. | Add schema/warmup hard-reject | Hard reject would break `test_cache_warmup_visibility.py`. Corrupt = unreadable payload ONLY. |
| D3b | F2 dates_missing | `if not storage.exists(key) or storage._is_corrupt(storage._path_for(key)):` | exists()-only | Reuses the proven build-skip-guard pattern; corrupt-but-present must rebuild. |
| D4 | F3 integrity report | Collect ALL engine_order mismatches into a list during the full scan; raise `CacheIntegrityError` ONCE at end with the complete mismatch list. Still fail-loud. | Raise on first mismatch | Discards accumulated valid/stale/corrupt and may hide a corrupt file that sorts later. |
| D5 | F4 teardown | `engine.end()` inside `finally` (mirrors canonical build `nautilus_cache.py:486`, wrapped in try/except + WARNING). | `engine.dispose()` (used only in tests) | Spot-check verifies the BUILD path; teardown must match what the build does. Installed nautilus_trader exposes both; build uses `.end()`. |
| D6 | F4 warmup | Thread `warmup_days: int = 0` into `spot_check_day_against_fresh`; replay `[day - warmup_days, day]`, compare ONLY snapshots whose date == day. Update `build_cache_range_driver.py` call site to pass it. | Cold single-day replay | Cold replay diverges on history-dependent indicators → false mismatches. |
| D7 | F5 surface | Per-`ctx` (StrategyContext) WARNING-gated counters `dropped_values` + `eval_errors`; log a single WARNING summary at finalize when >0. No per-snapshot logging, no public return-signature change. | Change `_feed_snapshot`/`evaluate_*` return type | Avoid signature churn across callers; per-snapshot WARNING would spam thousands/day. |
| D8 | F6 removal | Delete `CacheReader` class + `feed_to_registry` from cache.py and the `test_cache_reader_matches_*` stub test. Keep `test_cache_vs_fresh_replay_end_to_end_3days_*` (real parity). | Fix `ts_s`→`ts_ms` and keep | Zero prod callers (only consumer is the stub test); stub gives false parity confidence. Removal kills dead code + false test in one move. |

## Data Flow

    PR1:  days ──_chunk_days(i>0 guard)──→ chunks + chunk_warmup_counts
                                              │
                          dry-run slice ──────┴─────→ save_from (per-chunk)

    PR2:  corrupt file ─→ load() try/except ─→ None ─→ coverage/dates_missing report "uncovered/missing"
          (auto-heals check_nautilus_cache_coverage — already calls load() + checks None)

    PR3:  build(warmup) ══ same prefix ══ spot_check(warmup) ─→ compare day-only ─→ engine.end() in finally
          _feed_snapshot ─→ drop/eval counters on ctx ─→ finalize WARNING summary

## File Changes

| File | Action | Description |
|------|--------|-------------|
| `scripts/build_cache_nautilus.py` | Modify | F1: `_chunk_days` `and i>0` guard; explicit `chunk_warmup_counts`; dry-run slice (~487-489) + `save_from` (~501) driven by per-chunk warmup count. |
| `backend_nautilus/backtest/cache.py` | Modify | F2: `load()` corrupt-safe (both reads) → None+WARNING; `dates_missing_in_cache()` `_is_corrupt` check. F3: `check_integrity()` collect-then-raise-once. F6: delete `CacheReader`/`feed_to_registry`. |
| `backend_nautilus/backtest/cache_verify.py` | Modify | F4: add `warmup_days` param; replay `[day-warmup, day]`, compare day-only; `engine.end()` in `finally`. |
| `scripts/build_cache_range_driver.py` | Modify | F4: pass `warmup_days` to spot-check call (~306). |
| `backend_nautilus/backtest/nautilus_cache_evaluator.py` | Modify | F5: count drops at `_feed_snapshot` (~264) + eval errors (~306→WARNING-gated); summary at finalize. |
| `backend_nautilus/tests/test_chunk_warmup_boundary.py` | Create | F1 synthetic/unit warmup-gap test. |
| `backend_nautilus/tests/test_cache_corrupt_detection.py` | Modify | F2 corrupt-safe `load`+`dates_missing`. |
| `backend_nautilus/tests/test_cache_contract.py` | Modify | F2 coverage reports corrupt as uncovered. |
| `backend_nautilus/tests/test_incremental_build.py` | Modify | F2 corrupt treated as missing. |
| `backend_nautilus/tests/test_cache_key_integrity.py` | Modify | F3 multi-file collect-then-raise-once. |
| `backend_nautilus/tests/test_cache_parity.py` | Modify | F6 delete stub `CacheReader` test; keep e2e parity. |

## Interfaces / Contracts

```python
# F4 — cache_verify.py (additive, default-safe)
def spot_check_day_against_fresh(
    cache_dir, day, context, *, data_dir, symbol="btcusdt",
    strategies_dir=None, tolerance=0.0, warmup_days: int = 0,
) -> None: ...

# F2 — corrupt = unreadable payload ONLY (no warmup/schema reject)
# load() returns None (never raises) for missing | stale | corrupt
```

## Testing Strategy

| PR | New/changed test | Approach |
|----|------------------|----------|
| PR1 | `test_chunk_warmup_boundary` | Synthetic/unit: chunk 0 has 0 warmup prefix; chunk ≥1 has `warmup` prefix; dry-run `save_from`/save-days correct per chunk. |
| PR2 | corrupt-safe load / coverage / dates_missing | Write a deliberately corrupt `.pkl.gz`; assert `load()→None`, coverage lists it uncovered, `dates_missing` includes it. Assert `warmup_days=0` fixtures stay green. |
| PR2 | integrity collect-once | Two mismatching files → single raise listing both. Existing single-file test stays compatible. |
| PR3 | warmup-aware spot-check | Spot-check passes when fed warmup prefix matching build; engine cleaned up on error (finally). |
| PR3 | drop logging | Force a registry.set failure → counter >0 + WARNING summary. |
| PR3 | net-deletion | `CacheReader` import gone; e2e `..._end_to_end_3days_...` still present and passing. |

Targeted asserts only. `test_api_backtest` needs the backend venv. Slow suites
(`test_cache_parity` ~1h, `test_batch_evaluator` ~45m, full-replay ~22m) excluded
from per-PR runs; full determinism suite runs ONCE at chain close (F1 touches build fidelity).

## Migration / Rollout

No data migration. Each PR is an independent clean revert. `--spot-check` is off by
default, so F4's signature change is contained. Existing caches remain valid (no key/
schema change).

## Open Questions

- [ ] None — all three deferred unknowns resolved (D2 synthetic fixture, D5 `engine.end()`, D7 ctx counters + WARNING).
