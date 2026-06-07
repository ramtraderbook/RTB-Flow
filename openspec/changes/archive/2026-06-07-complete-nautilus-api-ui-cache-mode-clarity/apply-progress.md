# Apply Progress: Nautilus API/UI Cache Mode Clarity (Slice B)

**Date:** 2026-06-06
**Phase:** sdd-apply
**PR boundary:** B1 (API + tests) — completed; B2 (UI) — completed

---

## TDD Cycle Evidence

| Cycle | Task | RED | GREEN | Result |
|---|---|---|---|---|
| 1 | P2.1-P2.11 — Write all cache-mode API tests | 10 fail (expected), 34 pass | — | RED state confirmed |
| 2 | P3.1-P3.10 — Implement API model, resolution, command mapping | — | 44 pass (0 fail) | GREEN |
| 3 | P4.1-P4.4 — Response normalization + result persistence | — | 44 pass (0 fail) | TRIANGULATE confirmed |

Final: **44/44 tests pass** (33 original + 11 new). No regressions.

---

## Completed Tasks (B1 — API)

| Task | Description | Status |
|---|---|---|
| P1.1-P1.4 | Preflight & Safety Checks | ✅ |
| P2.1-P2.12 | API Tests (RED) — 11 new test cases written | ✅ |
| P3.1-P3.10 | API Model & Resolution (GREEN) — `cache_mode`, `cache_dir`, `_resolve_cache_request`, command mapping | ✅ |
| P4.1-P4.4 | API Response Normalization (TRIANGULATE) — result endpoint fields, cache_source normalization | ✅ |

## Files Changed

| File | + | - | Net |
|---|---|---|---|
| `backend_nautilus/api/backtest_routes.py` | 90 | 3 | +87 |
| `backend_nautilus/tests/test_api_backtest.py` | 314 | 0 | +314 |
| **Total B1** | **404** | **3** | **+401** |
| `frontend/src/components/nautilus/NautilusPanel.jsx` | 85 | 15 | +70 |
| **Total B2** | **85** | **15** | **+70** |
| **Total B1+B2** | **489** | **18** | **+471** |

## Completed Tasks (B2 — UI)

| Task | Description | Status |
|---|---|---|
| P5.1 | Replace state variables — `useIndicatorCache` → `cacheMode`/`cacheDir`/`DEFAULT_NAUTILUS_CACHE_DIR` | ✅ |
| P5.2 | Add `cacheModeIncompatible` computed state | ✅ |
| P5.3 | Replace checkbox with three-option `<select>` in ADVANCED | ✅ |
| P5.4 | Add conditional `cacheDir` text input (shown only for `nautilus_native`) | ✅ |
| P5.5 | Add danger banner for incompatible cache+execution combo | ✅ |
| P5.6 | Update request body — `cache_mode`/`cache_dir` replace `use_indicator_cache` | ✅ |
| P5.7 | Ensure `isRunning` disables all new controls (`<select>` + `<input>`) | ✅ |
| P6.1 | Replace cache badge — Nautilus-native (SCREENING), Legacy, fallback labels | ✅ |
| P6.2 | Add `title` tooltip on cache badge — `cache_source`, `cache_mode`, `validated_dates`, `missing_dates`, `elapsed_s` | ✅ |
| P6.3 | Update SCREENING warning — distinguish nautilus_native / legacy_bridge / fallback | ✅ |
| P6.4 | Code-review walkthrough confirms all three cases render correctly | ✅ |

## Remaining Tasks (Manual Verification)

These require a running frontend or backend. Not automatable in this slice:

- [ ] **P7.3** — Manual UI verification checklist (11 scenarios)
- [ ] **P7.4** — Backward compatibility curl test (use_indicator_cache shim)
- [ ] **P7.5** — Verify no forbidden files modified
- [ ] **P7.6** — Record final line counts

## PR Boundary Decision (Updated)

- B1 (API + tests): +401 lines. At review budget limit.
- B2 (UI): +85/-15 = +70 net lines. Well within the 400-line budget as a standalone slice.
- **Combined B1+B2**: ~471 net lines. Exceeds 400-line budget → chained PRs confirmed as correct strategy.

**Decision:** B1 and B2 delivered as chained PRs. B2 is the UI-only PR on top of B1.

## Deviations from Design

None. All changes follow the design document exactly.

### B1 (API)
- `cache_mode` enum: `none` | `nautilus_native` | `legacy`
- `cache_dir` only meaningful for `nautilus_native`
- `use_indicator_cache` deprecated shim preserved
- `nautilus_native` + non-compat execution → 400
- Conflicting `use_indicator_cache=true` + `cache_mode=nautilus_native` → 400
- Resolved `cache_mode`/`cache_dir` persisted on run record
- `cache_source` normalized (none/null/empty → null)
- Result endpoint returns `cache_mode` and `cache_dir`

### B2 (UI)
- Three-option `<select>`: `none` ("No cache (fresh replay)"), `nautilus_native` ("Nautilus-native cache (SCREENING only)"), `legacy` ("Legacy indicator cache (bridge, deprecated)")
- `cacheDir` text input shown only for `nautilus_native`, pre-filled with `data/nautilus_indicator_cache/btcusdt_precise`
- Danger banner: "Nautilus-native cache requires execution_mode = compat_fixed_slippage" when incompatible
- Request body: `cache_mode` + optional `cache_dir`; `use_indicator_cache` removed from UI submissions
- Cache badge: `nautilus_native` → "Nautilus-native (SCREENING) · N/N days · Xs"; `legacy_indicator_bridge` → "Legacy cache · N/N days"; `none`/null → no badge
- Cache badge tooltip: `cache_source`, `cache_mode`, `validated_dates`, `missing_dates`, `requested_dates`, `elapsed_s`
- SCREENING banner: provenance-specific text for nautilus_native, legacy_bridge, and fallback
- All controls disabled via `isRunning` during active backtest runs

## Verification

```bash
# All 44 tests pass (33 original + 11 new)
python -m pytest backend_nautilus/tests/test_api_backtest.py -v
# => 44 passed in 0.53s
```

## Action Context Warnings

- Working tree contains unrelated uncommitted Slice A files — not touched.
- No builds were run (per project rules).
- No files under `backend/` or `backend_nautilus/backtest/` were modified.
- `cache_dir` path validation deferred to CLI runtime (no pre-flight path check).
