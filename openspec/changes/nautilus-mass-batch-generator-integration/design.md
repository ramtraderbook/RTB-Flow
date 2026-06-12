# Design: Nautilus Mass Batch / Generator Integration (B3 PR1)

## Technical Approach

Add a route-level Nautilus cache pre-flight gate before `generator_routes.py` spawns `backend_nautilus.generator.nautilus_batch_worker`. Manual and Auto routes already encode `date_from`, `date_to`, and `use_nautilus`; for Generator PR1, `use_nautilus=true` means cache-backed Nautilus screening through `data/nautilus_indicator_cache/btcusdt_precise`. The route rejects incomplete/stale coverage with HTTP 400 and never falls back to legacy. LLM remains worker-level only because each iteration is sequential feedback.

## Architecture Decisions

| Decision | Choice | Alternatives considered | Rationale |
|---|---|---|---|
| Coverage helper location | Add a small helper in `backend_nautilus/backtest/cache.py`, next to `CacheStorage`, `CacheKey`, and `resolve_nautilus_cache_context`. | Put logic directly in `generator_routes.py`; create a new `cache_context.py`. | `cache.py` already owns strict key/schema/source validation and has no NautilusTrader runtime import. Reusing it avoids duplicating filename/key rules in API code. |
| Route trigger | Run pre-flight only in `/api/generator/run` and `/api/generator/run-manual` when `body.use_nautilus is True`. | Add a `cache_mode` field to Generator request bodies in PR1. | Current Generator contracts expose only `use_nautilus`; in this path Nautilus evaluation is cache-backed by `nautilus_batch_worker`. Adding `cache_mode` is extra API scope and belongs to a later UI/API clarity slice if needed. |
| Failure contract | Raise `HTTPException(status_code=400, detail={...})` before DB write or subprocess spawn. | Let worker fail with `NAUTILUS_CACHE_MISSING`. | Fails faster, keeps DB clean, and preserves the worker hard-fail as defense-in-depth. |
| SCREENING metadata | Add `result_class="SCREENING"`, `cache_mode="nautilus_native"`, `cache_source="nautilus_native"`, and `result_usage=SCREENING_ONLY_FRESH_NAUTILUS_REPLAY_REQUIRED` to stored `config_json` and 200 response. | Rely only on worker rows. | Makes the dispatch boundary explicit while preserving the worker's inviolable row tagging. |

## Data Flow

```text
Generator request ── use_nautilus? ── no ──→ existing legacy path
        │
       yes
        ↓
cache.py coverage helper ── missing/stale? ── yes ──→ HTTP 400, no DB write, no worker
        │ no
        ↓
save config_json with SCREENING metadata ──→ nautilus_batch_worker ──→ SCREENING rows
```

## File Changes

| File | Action | Description |
|---|---|---|
| `backend_nautilus/backtest/cache.py` | Modify | Add `CacheCoverageReport` and `check_nautilus_cache_coverage(...)` using canonical `CacheKey` + `CacheStorage.load_strict()` for each requested day. Missing and stale/invalid days are returned as uncovered. |
| `backend/api/generator_routes.py` | Modify | Add `_ensure_nautilus_cache_coverage_or_400(date_from, date_to)` and call it before Auto/Manual DB writes and `_launch_nautilus_worker`. Enrich success response/config metadata. |
| `backend_nautilus/tests/test_cache_contract.py` | Modify | Unit-test coverage helper for full coverage, partial missing, stale key treated as unavailable, and build command fields. |
| `backend/tests/test_generator_nautilus_preflight.py` | Create | Route-level tests with monkeypatched storage/worker: 400 prevents spawn, covered Auto/Manual dispatch proceeds, `use_nautilus=false` skips helper. |
| `docs/NAUTILUS_COMPLETION_PLAN.md` | Modify | Mark Auto-mode mass batch via `nautilus_batch_worker` as DONE; split deferred PR2/PR3/PR4 work; link `docs/NAUTILUS_BACKTESTER_USAGE.md`. |

## Interfaces / Contracts

HTTP 400 shape:

```json
{
  "detail": {
    "error": "NAUTILUS_CACHE_COVERAGE_INCOMPLETE",
    "message": "Nautilus-native cache is required for Generator SCREENING runs.",
    "result_class": "SCREENING",
    "cache_mode": "nautilus_native",
    "cache_source": "nautilus_native",
    "date_from": "2026-03-01",
    "date_to": "2026-03-10",
    "missing_dates": ["2026-03-08", "2026-03-09", "2026-03-10"],
    "build_command": "python scripts/build_cache_nautilus.py --from 2026-03-08 --to 2026-03-10",
    "no_fallback": true
  }
}
```

## Testing Strategy

| Layer | What to Test | Approach |
|---|---|---|
| Unit | Cache helper date expansion, strict key validation, stale-as-uncovered behavior. | `pytest backend_nautilus/tests/test_cache_contract.py -q` |
| API | Auto/Manual 400 before spawn; full coverage starts worker; legacy path skips pre-flight. | `pytest backend/tests/test_generator_nautilus_preflight.py -q` |
| Docs | Completion plan has no stale `Mass batch PENDING` marker and lists deferred slices. | Assertion in API/doc test or targeted doc test. |

Full command after implementation: `pytest backend_nautilus/tests/test_cache_contract.py backend/tests/test_generator_nautilus_preflight.py -q`.

## Migration / Rollout

No migration required. Rollback is a single PR revert; successful requests keep the existing worker path, and incomplete-cache behavior reverts to worker-level `NAUTILUS_CACHE_MISSING` failure.

## PR Strategy and Line Forecast

Single PR under the 400-line review budget: cache helper/tests ~150, route gate/tests ~170, docs ~30; forecast 300-360 changed lines. Do not split unless tests exceed the budget.

## Open Questions

- [ ] None blocking.
