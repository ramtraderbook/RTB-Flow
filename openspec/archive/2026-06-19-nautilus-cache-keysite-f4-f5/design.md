# Design: Nautilus cache — third key site, F5 metrics persistence, F4 warmup-aware spot-check

## Technical Approach
Four isolated, stacked-to-main PRs. Each is read-only w.r.t. existing on-disk caches: Item 1 changes how a byte-identical key is built, Item 2 is additive observability, Item 3 fixes a verify-gate verdict on a comparison-only path. No cached VALUES, key byte layout, or filenames change. Determinism is preserved because no change touches the indicator/replay output path that the cache stores — only key construction, sidecar I/O, and verify comparison.

## Architecture Decisions

### Decision: Item 1 — route `_key_for` through `CacheKey.from_context`
| Option | Tradeoff | Decision |
|---|---|---|
| Direct swap to `CacheKey.from_context(context, date=date)` | engine_order_hash becomes explicit; closes drift | **Chosen** |
| Leave inline (implicit default_factory) | zero risk but keeps 3rd drift site | Rejected |

**Why byte-identical**: `resolve_nautilus_cache_context()` always returns the current canonical `engine_order_hash` (= `_engine_order_hash()`), so the omitted-field default and `from_context` produce identical bytes — proven by `test_cache_key_from_context.py` T4.2. Acceptance = unchanged `file_name()`.

**Regression test (structural, not output-equality)**: patch/spy `CacheKey.from_context` and assert `NautilusCacheStorage()._key_for(date)` invokes it exactly once with `(context, date=date)`. Output-equality alone would pass even if a 4th inline site appeared; the spy fails the moment any site stops delegating. Keep one output-equality assert too (`file_name()` matches `from_context` result) to lock bytes.

### Decision: Item 2 — `cache_build_report.json` sidecar (CLI) + driver aggregation
| Option | Tradeoff | Decision |
|---|---|---|
| CLI sidecar + driver aggregation (split PR2/PR3) | covers manual single-shot AND orchestrated runs | **Chosen** |
| Driver-only | loses metrics on bare CLI runs (the common workflow) | Rejected |
| Facade writes | facade is test-only; FS side effects forbidden | Rejected |

**Location**: `<cache_dir>/cache_build_report.json` (sibling of `cache_status.json`). Written ONLY by `scripts/build_cache_nautilus.py::main()` and the driver — never by the facade `build_nautilus_cache`.

**Schema** (additive, versioned):
```json
{
  "schema_version": 1,
  "generated_at": "<iso8601-utc>",
  "range": {"from": "YYYY-MM-DD", "to": "YYYY-MM-DD"},
  "symbol": "btcusdt",
  "counters": {
    "days_attempted": 0, "days_cached": 0,
    "days_skipped_missing_parquet": 0, "days_failed": 0,
    "total_ticks": 0
  },
  "elapsed_seconds": 0.0,
  "errors": ["..."]
}
```
**Atomic write**: reuse the `tempfile.mkstemp` + `json.dump` + `os.replace` primitive from `_write_status` (build_cache_range_driver.py:213-224). Extract/duplicate the same pattern in CLI main() (no new dependency on the driver module).

**Driver aggregation (PR3)**: after a successful child build, the driver reads each range's `cache_build_report.json` and folds the granular counters (`days_skipped_missing_parquet`, `days_failed`, `total_ticks`, `errors`) into its existing `cache_status.json` payload and done-marker via `_write_status`/`_write_marker_atomic`. The facade is untouched.

**Back-compat**: `CacheBuildReport`/`BuildChunkResult` keep their `__iter__`/`__getitem__`/`__len__` 3-tuple contract — the report is derived FROM those objects, the objects' shape is unchanged. A test asserts the iterable contract still holds.

### Decision: Item 3 — warmup-aware `spot_check_day_against_fresh`
| Option | Tradeoff | Decision |
|---|---|---|
| Make function warmup-aware (replay leading window) AND wire driver | fixes function + primary caller | **Chosen** |
| Only skip warmup days in sample selection | weak: never validates warm chunks | Rejected |

**Mechanism**: add `warmup_days: int = 0`. Read the value from per-day cache metadata (`day_cache.metadata["warmup_days"]`, stored at nautilus_cache.py:455 / build_cache_nautilus.py:375) — the EXACT value used at build time, so no guessing. Replay `[day - warmup_days, day]` via the shared `cache_build_core.replay_one_day` seam iterated over the window (mirroring the build loop), discard all pre-`day` snapshots, compare ONLY same-day snapshots against the cache.

**Cold chunk-0 exemption**: when metadata `warmup_days == 0` (chunk-0 first day per `chunk_with_warmup`'s cold rule), the window collapses to `[day, day]` — existing cold behavior, no warmup replay demanded.

**Driver wiring**: `_run_verify_gate` (build_cache_range_driver.py:294-316) loads the sample day's cache metadata and passes the metadata-derived `warmup_days` instead of relying on the silent `=0` default. `args.warmup_days` (line 435/247) is available as a fallback if metadata is absent.

**Why determinism-safe**: spot-check NEVER writes to the cache — it loads + replays + compares. Fixing it changes only the PASS/FAIL verdict, not cache contents. The bug being fixed IS a false-positive verdict.

**RED-first test (no full Nautilus engine)**: mirror `test_warmup_boundary_fidelity.py` — fake the warm/cold discriminator (e.g. `imbalance_buy_percentile_5m` None-cold vs non-None-warm) by injecting a fast double for the replay/comparison seam. Build a synthetic DayCache WITH warmup metadata; RED = spot-check replaying cold (warmup_days ignored) mismatches; GREEN = after fix it replays the metadata window and same-day snapshots match.

## Data Flow
```
Item 1:  _key_for(date) ──→ resolve_nautilus_cache_context() ──→ CacheKey.from_context(ctx, date)
Item 2:  CLI main()/BuildChunkResult ──→ cache_build_report.json (atomic) ──→ driver folds ──→ cache_status.json + done-marker
Item 3:  spot_check(day) ──→ load DayCache.metadata[warmup_days] ──→ replay_one_day[day-w .. day] ──→ drop pre-day ──→ compare same-day vs cache
```

## File Changes
| File | Action | Description |
|---|---|---|
| `backend_nautilus/backtest/nautilus_cache.py:73-81` | Modify | `_key_for` → `CacheKey.from_context` (PR1) |
| `scripts/build_cache_nautilus.py` (main) | Modify | emit `cache_build_report.json` atomically (PR2) |
| `scripts/build_cache_range_driver.py:213-318` | Modify | aggregate report into status/marker (PR3); pass warmup to verify gate (PR4) |
| `backend_nautilus/backtest/cache_verify.py:47-244` | Modify | warmup-aware replay window (PR4) |
| `backend_nautilus/tests/` | Create | RED-first test per item |

## Testing Strategy & Gate Mapping
| PR | New test | Gates that MUST pass |
|---|---|---|
| PR1 | structural spy on `from_context` + `file_name()` equality | `test_cache_key_from_context`, `test_cache_parity`, `test_backtest_determinism`, `test_determinism_nautilus_fill` |
| PR2 | file-read assert: report exists, counters survive process exit; 3-tuple back-compat assert | `test_cache_parity`, `test_backtest_determinism` |
| PR3 | driver folds counters into status/marker; facade untouched (no FS write) | `test_cache_parity`, `test_backtest_determinism` |
| PR4 | faked warm/cold: cold-replay RED, warmup-window GREEN; cold chunk-0 still validated | `test_cache_warmup_visibility`, `test_warmup_boundary_fidelity`, `test_backtest_determinism`, `test_determinism_nautilus_fill` |

## Migration / Rollout
No migration. All changes read-only w.r.t. on-disk caches — no rebuild required on apply or rollback. Each PR independently revertible. Document `--spot-check` PASS/FAIL behavior change (previously false-failed on non-cold days).

## Open Questions
None blocking. PR3 depends on PR2's report schema (`schema_version: 1`).
