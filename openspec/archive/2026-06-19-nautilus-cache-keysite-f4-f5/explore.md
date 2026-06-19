# Exploration: nautilus-cache-keysite-f4-f5

> Persisted also in engram: topic `sdd/nautilus-cache-keysite-f4-f5/explore` (obs #1755).

## Scope

Three deferred follow-up items from the just-merged `nautilus-unify-cache-build-implementations` change. Project rule: **fidelity backtest ↔ live/real is INVIOLABLE** and the backtester must be deterministic (bit-exact). Every change must preserve that.

## Current State

### Item 1 — third inline cache-key site (`NautilusCacheStorage._key_for`)
File: `backend_nautilus/backtest/nautilus_cache.py:73-81`. Builds `CacheKey` inline, omitting `engine_order_hash` (relies on dataclass `default_factory=_engine_order_hash`). This is the THIRD construction site alongside the two already unified through `CacheKey.from_context()` (facade `build_nautilus_cache` at `nautilus_cache.py:432`, CLI `_build_chunk` at `scripts/build_cache_nautilus.py:214,365`). Byte-identical to `from_context()` today ONLY while `context.engine_order_hash == _engine_order_hash()` (proven by `test_cache_key_from_context.py::T4.2`). Caller is the test-only compatibility wrapper `NautilusCacheStorage`.

### Item 2 — F5 metrics persistence
Build metrics ARE computed (`CacheBuildReport` `nautilus_cache.py:135-203`; `BuildChunkResult` `scripts/build_cache_nautilus.py:104-156`): `days_attempted/days_cached/days_skipped_missing_parquet/days_failed/errors/total_ticks/elapsed_seconds`. They are only printed/logged, NEVER written to a durable file. The driver `scripts/build_cache_range_driver.py` persists range-level progress (`cache_status.json` via atomic `_write_status`, done-marker via `_write_marker_atomic`) but NOT the granular honesty counters. A crash, or any direct CLI/facade run, loses these metrics on process exit.

### Item 3 — F4 spot-check not warmup-aware  ⚠️ CONFIRMED LATENT BUG
File: `backend_nautilus/backtest/cache_verify.py::spot_check_day_against_fresh` (47-244). Replays the sample day in COMPLETE ISOLATION (`date_from=day, date_to=day`, cold registry) and compares against the CACHED snapshot, which for any non-chunk-0 day was produced WITH cross-day warmup-seeded history. Any warmup-dependent indicator (e.g. `imbalance_buy_percentile_5m`, proven by `test_warmup_boundary_fidelity.py`) MISMATCHES → FALSE POSITIVE `SpotCheckError`. Caller `_run_verify_gate` (268-326) picks "the middle day of the range" — almost never the cold day. The function takes no warmup parameter at all.

## Recommended Approaches

- **Item 1**: route `_key_for` through `CacheKey.from_context(context, date=date)`. Byte-identical output guaranteed for production path (`resolve_nautilus_cache_context()`). No on-disk invalidation. Effort: Low.
- **Item 2**: CLI `main()` writes its own `cache_build_report.json` (atomic tmp + `os.replace()`, reusing the driver's proven pattern) covering manual single-shot runs; driver aggregates it into `cache_status.json`/marker. Additive observability — zero determinism/cache-content risk. Keep facade (test-only) free of FS side effects. Effort: Medium (2 PRs).
- **Item 3**: make `spot_check_day_against_fresh` warmup-aware — read `warmup_days` from per-day cache metadata (already stored at `nautilus_cache.py:455` / `build_cache_nautilus.py:375`), replay `[day - warmup_days, day]` reusing `cache_build_core.replay_one_day`, discard pre-day snapshots, compare only same-day; exempt the cold chunk-0 day. Wire `_run_verify_gate` to pass the correct window. Read-only path → cannot corrupt caches; fixes a real false-positive. Effort: Medium-High.

## Fidelity / Determinism Risk
- Item 1: ZERO key-byte risk (proven by T4.2); filenames unchanged.
- Item 2: ZERO — additive observability; must preserve `CacheBuildReport`/`BuildChunkResult` 3-tuple back-compat contract.
- Item 3: ZERO cache-corruption risk (read-only verify); the bug being fixed is in the PASS/FAIL verdict itself.

## New Tests (RED-first)
- Item 1: structural test that `_key_for` delegates to `from_context` (spy/patch), not just output equality.
- Item 2: build with a synthetic missing-parquet day → assert report file exists on disk with `days_skipped_missing_parquet == 1`, read from file (survives process exit).
- Item 3: fast double showing a warmup-built day spot-checked WITHOUT warmup currently mismatches; green after the fix replays the warmup window.

## Recommended PR Slicing (auto-chain)
1. **PR1** — Item 1 fix + structural regression test (~10-20 lines).
2. **PR2** — Item 2a: CLI `cache_build_report.json` sidecar (~60-100 lines).
3. **PR3** — Item 2b: driver aggregation into `cache_status.json`/marker, depends on PR2 schema (~40-80 lines).
4. **PR4** — Item 3 fix: warmup-aware spot-check + `_run_verify_gate` wiring (~100-150 lines), largest/highest-value, lands last.

Each slice has independent verification and a clean single-commit rollback boundary.

## Risks
- Item 2: facade is documented test-only — keep FS writes in CLI/driver only.
- Item 3: changes `--spot-check` PASS/FAIL behavior for existing operator workflows — proposal must document the behavior change.
- None of the three is a live production incident; low urgency, but correctness-relevant (item 3 especially).

## Ready for Proposal: YES
