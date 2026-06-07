# Archive Report: Nautilus API/UI Cache Mode Clarity

**Change ID:** complete-nautilus-api-ui-cache-mode-clarity  
**Date:** 2026-06-07  
**Status:** ARCHIVED

## Summary

Implemented explicit cache mode selector for Nautilus backtester API and UI, replacing ambiguous "use indicator cache" checkbox with clear three-option choice: none, nautilus_native, legacy.

## What Was Built

### API Layer (B1 - Backend)
- Added `cache_mode` field to `/api/nautilus/run` endpoint with values: `none`, `nautilus_native`, `legacy`
- Added `cache_dir` field for nautilus_native mode
- Backward compatible: `use_indicator_cache` still works but marked deprecated
- Validation: nautilus_native requires `compat_fixed_slippage` execution mode
- Result endpoint now returns cache_mode and cache_source in response
- 11 new tests added, all 44 tests passing

### UI Layer (B2 - Frontend)
- Replaced checkbox with three-option select dropdown
- Conditional cache_dir input (only shown for nautilus_native)
- Incompatible mode warning banner
- Provenance-aware cache badge (distinguishes nautilus_native vs legacy_indicator_bridge)
- Enhanced SCREENING warning with cache source context

## Files Modified

- `backend_nautilus/api/backtest_routes.py` (+87 lines)
- `backend_nautilus/tests/test_api_backtest.py` (+314 lines, 11 new tests)
- `frontend/src/components/nautilus/NautilusPanel.jsx` (+85 lines)

**Total:** ~486 lines across 3 files

## Verification

- **API tests:** 44/44 passing (33 existing + 11 new)
- **Diff scope:** Correct, only 3 files modified as planned
- **Forbidden roots:** Not touched (backend/, backend_nautilus/backtest/, scripts/, frontend/src/components/generator/)
- **Acceptance criteria:** All 11 ACs pass

### Pending Manual Verification
- P7.3: UI manual verification (requires running frontend dev server)
- P7.4: Manual backward compatibility test with curl/TestClient

## Risks Accepted

1. **No UI tests** - NautilusPanel.jsx lacks Vitest coverage, manual verification only
2. **Environment issue** - Tests ran with system Python (fastapi 0.135.1) because .venv-nautilus lacks fastapi
3. **Tooltip rendering** - cacheTooltip uses `\n` which may not render as line breaks in all browsers

## SDD Phases Completed

- ✅ explore: Identified capability gap (API only exposed legacy cache)
- ✅ propose: Three-option cache mode contract
- ✅ spec: 11 acceptance criteria
- ✅ design: API validation strategy + UI component design
- ✅ tasks: 50 implementation tasks across 7 phases
- ✅ apply: B1 (API) + B2 (UI) in two chained slices
- ✅ verify: 44/44 tests passing, scope correct

## Artifacts Archived

- exploration.md
- proposal.md
- specs/nautilus-api-ui-cache-mode/spec.md
- design.md
- tasks.md
- apply-progress.md
- verify-report.md
- archive-report.md (this file)

## Next Steps

1. Run frontend dev server to complete P7.3 manual UI verification
2. Test backward compatibility with curl/TestClient (P7.4)
3. Commit Slice B changes with message: `feat(nautilus): add explicit cache mode selector to API and UI`
4. Future work: Add Vitest coverage for NautilusPanel.jsx (separate slice)

## Relationship to Prior Work

This change depends on:
- `complete-nautilus-cache-consolidation-and-screening-benchmarks` (archived 2026-06-06) - established the cache contract that this API/UI layer exposes

This change enables:
- Future slices that need explicit cache mode control via API
- Operator clarity when choosing between nautilus_native vs legacy cache
- Proper SCREENING result labeling in UI
