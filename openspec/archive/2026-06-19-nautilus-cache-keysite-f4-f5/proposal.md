# Proposal: Nautilus cache — third key site, F5 metrics persistence, F4 warmup-aware spot-check

## Intent

Close the three follow-up items deferred from the merged `nautilus-unify-cache-build-implementations` change.
Item 3 (F4) is the priority: `cache_verify.py::spot_check_day_against_fresh` is a **confirmed latent false-positive bug** — it replays a sample day in isolation (cold indicators) and compares against a cached snapshot built WITH cross-day warmup, so any warmup-dependent indicator falsely raises `SpotCheckError` on any non-cold sample day. The driver picks the middle day of the range, almost always triggering this. Items 1 and 2 are DRY/observability debt surfaced during the same refactor.

## Scope

### In Scope
- **Item 1**: route `NautilusCacheStorage._key_for` through `CacheKey.from_context()` (third/last inline key site) — byte-identical output, `engine_order_hash` becomes explicit.
- **Item 2**: persist build metrics to durable `cache_build_report.json` (CLI per-invocation sidecar) and aggregate into the driver's `cache_status.json`/done-marker.
- **Item 3**: make `spot_check_day_against_fresh` warmup-aware (read `warmup_days` from per-day cache metadata, replay the leading window, compare same-day snapshots only); wire the driver caller to pass it.
- RED-first tests for each item; preserve byte-identical keys and bit-exact determinism.

### Out of Scope
- Any change to cached VALUES, key byte layout, or on-disk filenames (must stay invariant).
- Filesystem side effects inside the test-only facade `build_nautilus_cache` (CLI/driver only).
- Multi-symbol / `full`-mode depth cache support.

## Capabilities

### New Capabilities
None.

### Modified Capabilities
None at the spec level — internal refactor + additive observability + verify-gate correctness fix. No documented requirement changes; the `--spot-check` PASS/FAIL behavior change is documented under Risks.

## Approach

- **Item 1**: direct swap to `CacheKey.from_context(context, date=date)`; guaranteed byte-identical for any context from `resolve_nautilus_cache_context()` (proven by `test_cache_key_from_context.py` T4.2). Add a structural test (spy/mock) so a future fourth inline site is caught.
- **Item 2**: reuse the existing atomic tmp-file + `os.replace()` pattern. CLI `main()` writes `cache_build_report.json` per run (honesty counters: attempted/cached/skipped_missing_parquet/failed/errors/total_ticks/elapsed). Driver aggregates into its existing status/marker. Keep the `BuildChunkResult`/`CacheBuildReport` iterable 3-tuple back-compat contract intact.
- **Item 3**: add `warmup_days` param (default 0; first chunk-0 day stays cold by `chunk_with_warmup` rule); replay `[day - warmup_days, day]` reusing the shared `replay_one_day` seam, discard pre-day snapshots, compare same-day only. Driver passes metadata-derived warmup.

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend_nautilus/backtest/nautilus_cache.py:73-81` | Modified | `_key_for` → `from_context` (item 1) |
| `scripts/build_cache_nautilus.py` (main, worker) | Modified | emit `cache_build_report.json` (item 2a) |
| `scripts/build_cache_range_driver.py` | Modified | aggregate report; pass warmup to verify gate (items 2b, 3) |
| `backend_nautilus/backtest/cache_verify.py:47-244` | Modified | warmup-aware spot-check (item 3) |
| `backend_nautilus/tests/` | New | RED-first tests per item |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| Key bytes / filename drift invalidating on-disk cache | Low | Item-1 byte-identity is proven (T4.2); add structural regression test; acceptance = unchanged `file_name()` |
| `--spot-check` PASS/FAIL behavior changes for operators | Med | Document: previously false-failed on non-cold days; now correct. No cache mutation (read-only path) |
| Facade gains filesystem side effects | Low | Writes live in CLI/driver only; facade stays test-only |
| Back-compat 3-tuple contract broken | Low | Tests assert `__iter__`/`__getitem__`/`__len__` survive |

## Rollback Plan

Each item is an isolated, independently revertible commit/PR (stacked-to-main). Revert any one PR without affecting the others. All changes are read-only w.r.t. existing on-disk caches, so no data migration or cache rebuild is needed on rollback.

## Dependencies

- `nautilus_trader` venv for `backend_nautilus/` tests.
- Item 3 reuses `cache_build_core.replay_one_day` (already stable post-merge).
- PR3 depends on PR2's report schema. PR1 and PR4 are independent.

## Success Criteria

- [ ] All three inline key sites build via `CacheKey.from_context()`; `file_name()` byte-identical (regression test green).
- [ ] `cache_build_report.json` written by CLI per run and aggregated by driver; honesty counters survive process exit (asserted by file read).
- [ ] `spot_check_day_against_fresh` passes on a warmup-built day that previously false-failed; cold chunk-0 day still validated.
- [ ] Determinism + parity + fidelity gates green; no cache rebuild required.

## Delivery — 4-PR auto-chain (stacked-to-main)

Confirmed as sliced in exploration:
1. **PR1 — Item 1** `_key_for` → `from_context` + structural regression test (~10-20 lines).
2. **PR2 — Item 2a** CLI `cache_build_report.json` sidecar + presence/content test (~60-100 lines).
3. **PR3 — Item 2b** driver aggregation into `cache_status.json`/marker (depends on PR2 schema; ~40-80 lines).
4. **PR4 — Item 3** warmup-aware spot-check + driver wiring + RED-first test (largest/highest-value, lands last; ~100-150 lines).

Each slice has independent verification and a clean rollback boundary.
