# Exploration: Nautilus API/UI Cache Mode Clarity

**Phase:** SDD-EXPLORE  
**Change ID:** complete-nautilus-api-ui-cache-mode-clarity  
**Date:** 2026-06-06  
**Status:** complete

---

## Executive Summary

The Nautilus backtest system has **two distinct cache paths** with different semantics and fidelity implications:

1. **Nautilus-native cache** (`--use-nautilus-cache`): Built from Nautilus actors, SCREENING-only, physically separate directory (`data/nautilus_indicator_cache/`), strict validation
2. **Legacy indicator cache** (`--use-indicator-cache`): Bridge to legacy cache system, mixed semantics, different directory (`data/indicator_cache/`)

**Critical mismatch:** The CLI exposes both cache modes explicitly. The **API only exposes the legacy path**. The **UI has a single unlabeled checkbox** that conflates both modes and cannot access the nautilus-native path.

This creates false confidence risk: operators cannot distinguish cache provenance from the UI, cannot access the canonical nautilus-native cache mode, and may misinterpret result classifications.

---

## Current State Analysis

### 1. Backend CLI Capability (`scripts/run_backtest_nautilus.py`)

**Two cache flags with explicit semantics:**

```python
# Flag 1: Nautilus-native cache (canonical, SCREENING only)
parser.add_argument(
    "--use-nautilus-cache", action="store_true",
    help="Use Nautilus-native indicator cache (SCREENING only; fresh replay required for validation).",
)
parser.add_argument(
    "--cache-dir",
    default="data/nautilus_indicator_cache/btcusdt_precise",
    help="Nautilus-native cache directory for --use-nautilus-cache.",
)

# Flag 2: Legacy cache bridge (mixed semantics)
parser.add_argument(
    "--use-indicator-cache", action="store_true",
    help="Use legacy indicator cache bridge. Prefer --use-nautilus-cache.",
)
```

**Execution path branching:**

```python
if args.use_nautilus_cache:
    # Nautilus-native path → SCREENING only, strict validation
    from backend_nautilus.backtest.nautilus_cache_evaluator import evaluate_from_nautilus_cache
    # Returns: result_class="SCREENING", cache_source="nautilus_native"
    
elif args.use_indicator_cache:
    # Legacy bridge path → mixed semantics
    from backend_nautilus.backtest.legacy_cache_bridge import run_cached_backtest
    # Returns: result_class="SCREENING", cache_source="legacy_indicator_bridge"
```

**Result metadata contract:**

- `result_class`: `"VALIDATED"` | `"SCREENING"` | `"EXPERIMENTAL"` | `"BLOCKED"`
- `cache_source`: `"nautilus_native"` | `"legacy_indicator_bridge"` | `null`
- `cache_stats`: Detailed stats including `cache_mode`, `validated_dates`, `missing_dates`, `elapsed_s`, `fidelity`

**Validation rules:**

- Nautilus-native cache requires `execution_mode="compat_fixed_slippage"` (else error)
- Nautilus-native cache hard-fails on missing dates (strict validation)
- Legacy cache filters to available dates (lenient)

---

### 2. API Shape (`backend_nautilus/api/backtest_routes.py`)

**Single cache flag in `RunBody`:**

```python
class RunBody(BaseModel):
    # ... other fields ...
    use_indicator_cache: bool = False  # Only legacy path exposed
```

**Subprocess command construction:**

```python
if body.use_indicator_cache:
    cmd.append("--use-indicator-cache")  # Legacy flag only
# No --use-nautilus-cache path available
```

**Result endpoint returns full metadata:**

```python
@router.get("/runs/{run_id}/result")
async def get_run_result(run_id: str, response: Response) -> dict:
    # ... load result ...
    out = {
        # ...
        "cache_source": cache_source,  # "nautilus_native" | "legacy_indicator_bridge" | null
        "cache_stats": cache_stats,     # Detailed stats
        "result_class": result_class,   # "VALIDATED" | "SCREENING" | ...
        # ...
    }
```

**Gap:** API can return nautilus-native cache metadata, but cannot request it.

---

### 3. UI Controls (`frontend/src/components/nautilus/NautilusPanel.jsx`)

**Single checkbox in ADVANCED section:**

```jsx
<label style={{ ... }}>
  <input 
    type="checkbox" 
    checked={useIndicatorCache} 
    onChange={(e) => setUseIndicatorCache(e.target.checked)} 
    disabled={isRunning} 
  />
  use indicator cache
</label>
```

**Request body construction:**

```jsx
body = {
  // ... other fields ...
  use_indicator_cache: useIndicatorCache,  // Single flag
}
```

**Cache badge rendering (lines 586-594):**

```jsx
const cacheStats = result?.cache_stats || m.cache_stats
const cacheSource = result?.cache_source || m.cache_source
const cacheBadge = cacheStats
  ? (cacheStats.cache_mode === 'nautilus_native'
    ? `Cache: nautilus_native (${cacheStats.elapsed_s ?? '?'}s)`
    : `Cache: ${cacheStats.days_cached ?? '?'} / ${cacheStats.days_total ?? '?'} days`)
  : cacheSource
    ? `Cache: ${cacheSource}`
    : null
```

**Result class badge (lines 930-940):**

```jsx
{resultClass && (
  <span style={S.tag(
    resultClass === 'VALIDATED' ? 'ok' :
    resultClass === 'SCREENING' ? 'warn' :
    'danger'
  )}>
    {resultClass}
  </span>
)}
```

**SCREENING warning banner (lines 948-952):**

```jsx
{resultClass === 'SCREENING' && (
  <div style={S.banner('warn')}>
    ⚠ Cache screening result — validate candidates with fresh Nautilus replay before claiming edge.
  </div>
)}
```

**Gap:** UI renders "nautilus_native" badge but has no control to request that mode.

---

## Mismatch Analysis

### Capability vs. Exposure Matrix

| Cache Mode | CLI | API | UI | Result Metadata |
|------------|-----|-----|-----|-----------------|
| **No cache** (fresh replay) | ✅ | ✅ | ✅ | ✅ |
| **Nautilus-native** | ✅ `--use-nautilus-cache` | ❌ | ❌ | ✅ (but unreachable) |
| **Legacy bridge** | ✅ `--use-indicator-cache` | ✅ `use_indicator_cache` | ✅ unlabeled checkbox | ✅ |

### Specific Gaps

1. **API cannot request nautilus-native cache**
   - No `use_nautilus_cache` field in `RunBody`
   - No `cache_dir` field in `RunBody`
   - Subprocess command never includes `--use-nautilus-cache`

2. **UI conflates two cache systems**
   - Single checkbox labeled "use indicator cache" (ambiguous)
   - No way to select cache mode (nautilus-native vs legacy)
   - No way to specify cache directory
   - No validation feedback (e.g., nautilus-native requires compat mode)

3. **Cache badge logic assumes nautilus-native is reachable**
   - Badge renders "nautilus_native" when `cache_mode === 'nautilus_native'`
   - But API cannot request that mode → badge path is dead code
   - UI shows "Cache: X / Y days" for legacy but doesn't label it as legacy

4. **No cache mode validation in UI**
   - Nautilus-native requires `execution_mode === 'compat_fixed_slippage'`
   - UI doesn't validate this constraint
   - No error feedback if user somehow requests incompatible combination

---

## Operator Risks

### 1. False Confidence Risk
**Scenario:** Operator sees "use indicator cache" checkbox, enables it, runs backtest, gets result with `result_class: "SCREENING"`.

**Problem:** 
- Operator doesn't know which cache system was used (legacy vs nautilus-native)
- Doesn't understand SCREENING semantics (must validate with fresh replay)
- May claim edge based on screening result without validation

**Impact:** False confidence in strategy edge → potential capital loss in live trading.

### 2. Wrong Cache Path Risk
**Scenario:** Operator wants to use canonical nautilus-native cache for fast screening, but UI only exposes legacy cache.

**Problem:**
- Nautilus-native cache is physically separate, has strict validation, and is the recommended path
- Legacy cache has mixed semantics and may include stale/mismatched data
- Operator unknowingly uses legacy cache with lower fidelity guarantees

**Impact:** Suboptimal screening → missed edge or false positives.

### 3. Mislabeled Result Source Risk
**Scenario:** Operator sees cache badge "Cache: 10 / 10 days" and assumes high fidelity.

**Problem:**
- Badge doesn't distinguish cache provenance (nautilus-native vs legacy)
- Legacy cache may have different validation rules (lenient vs strict)
- Operator assumes canonical cache was used when it was actually legacy

**Impact:** Misinterpretation of result reliability → incorrect strategy promotion decisions.

### 4. Unreachable Feature Risk
**Scenario:** Operator reads CLI docs or code comments mentioning nautilus-native cache, tries to use it from UI.

**Problem:**
- No UI control for nautilus-native cache
- No documentation explaining the gap
- Operator assumes feature is broken or not implemented

**Impact:** Confusion, support burden, workaround attempts (e.g., manual CLI runs).

---

## Existing Tests

### API Tests (`backend_nautilus/tests/test_api_backtest.py`)

**Coverage:**
- ✅ Strategy listing
- ✅ Validation (unknown strategy, bad dates, invalid modes)
- ✅ Status/result 404 handling
- ✅ Subprocess launch with mocked Popen
- ✅ Execution mode handling (compat, native, invalid)
- ✅ Planner mode validation
- ✅ Max ticks validation
- ✅ Progress parsing
- ✅ Result metadata fields (execution_mode, validation_status, result_class, gate_status, cache_source, cache_stats)
- ✅ Native experimental metadata (native_experimental, native_parity_approved, native_parity_status)

**Gaps:**
- ❌ No test for `use_indicator_cache: true` request
- ❌ No test for cache mode selection (nautilus-native vs legacy)
- ❌ No test for cache_dir parameter
- ❌ No test for cache validation errors (e.g., nautilus-native + native execution mode)
- ❌ No test for cache badge rendering in UI

**Line count:** 612 lines

### Cache Contract Tests (`backend_nautilus/tests/test_cache_contract.py`)

**Coverage:**
- ✅ Nautilus-native cache storage roundtrip
- ✅ Strict validation (missing dates, stale keys, invalid snapshots)
- ✅ Cache key components (date, symbol, code_hash, actor_plan_hash, execution_mode)
- ✅ Legacy-shaped file rejection
- ✅ Evaluator determinism
- ✅ SCREENING metadata (result_class, cache_source, cache_stats)

**Gaps:**
- ❌ No test for legacy cache bridge contract
- ❌ No test for cache mode selection logic
- ❌ No test for cache validation errors in API context

**Line count:** 275 lines

### UI Tests

**Coverage:**
- ❌ No tests for NautilusPanel.jsx
- ❌ No tests for cache mode selection
- ❌ No tests for cache badge rendering
- ❌ No tests for result classification display

**Line count:** 0 lines (no UI tests exist)

---

## Recommended Scope for Slice B

### In Scope

#### 1. API: Explicit Cache Mode Selection
**Files:** `backend_nautilus/api/backtest_routes.py`

**Changes:**
- Add `cache_mode` field to `RunBody`:
  ```python
  cache_mode: Literal["none", "nautilus_native", "legacy"] = "none"
  cache_dir: Optional[str] = None  # For nautilus_native
  ```
- Deprecate `use_indicator_cache` (keep for backward compatibility, map to `cache_mode="legacy"`)
- Update subprocess command construction:
  ```python
  if body.cache_mode == "nautilus_native":
      cmd.append("--use-nautilus-cache")
      if body.cache_dir:
          cmd.extend(["--cache-dir", body.cache_dir])
  elif body.cache_mode == "legacy":
      cmd.append("--use-indicator-cache")
  ```
- Add validation: nautilus-native requires `execution_mode == "compat_fixed_slippage"`

**Estimated lines:** ~50 lines

#### 2. API Tests: Cache Mode Coverage
**Files:** `backend_nautilus/tests/test_api_backtest.py`

**Changes:**
- Test `cache_mode="none"` (default, no cache flags)
- Test `cache_mode="nautilus_native"` (sends `--use-nautilus-cache`)
- Test `cache_mode="legacy"` (sends `--use-indicator-cache`)
- Test `cache_dir` parameter (sends `--cache-dir`)
- Test validation: nautilus-native + native execution mode → 400
- Test backward compatibility: `use_indicator_cache: true` → `cache_mode="legacy"`

**Estimated lines:** ~150 lines

#### 3. UI: Cache Mode Selector
**Files:** `frontend/src/components/nautilus/NautilusPanel.jsx`

**Changes:**
- Replace checkbox with dropdown/radio in ADVANCED section:
  ```jsx
  <select value={cacheMode} onChange={...}>
    <option value="none">No cache (fresh replay)</option>
    <option value="nautilus_native">Nautilus-native cache (SCREENING only)</option>
    <option value="legacy">Legacy indicator cache</option>
  </select>
  ```
- Add cache_dir input (shown when cache_mode === "nautilus_native"):
  ```jsx
  {cacheMode === "nautilus_native" && (
    <input 
      type="text" 
      value={cacheDir} 
      onChange={...}
      placeholder="data/nautilus_indicator_cache/btcusdt_precise"
    />
  )}
  ```
- Add validation feedback:
  ```jsx
  {cacheMode === "nautilus_native" && executionMode !== "compat_fixed_slippage" && (
    <div style={S.banner('danger')}>
      ⚠ Nautilus-native cache requires execution_mode = compat_fixed_slippage
    </div>
  )}
  ```
- Update request body:
  ```jsx
  body = {
    // ...
    cache_mode: cacheMode,
    cache_dir: cacheMode === "nautilus_native" ? cacheDir : undefined,
  }
  ```

**Estimated lines:** ~80 lines

#### 4. UI: Improved Cache Badge
**Files:** `frontend/src/components/nautilus/NautilusPanel.jsx`

**Changes:**
- Distinguish cache provenance in badge:
  ```jsx
  const cacheBadge = cacheStats
    ? (cacheSource === "nautilus_native"
      ? `Nautilus-native (${cacheStats.elapsed_s ?? '?'}s)`
      : cacheSource === "legacy_indicator_bridge"
        ? `Legacy cache: ${cacheStats.days_cached ?? '?'} / ${cacheStats.days_total ?? '?'} days`
        : `Cache: ${cacheStats.days_cached ?? '?'} / ${cacheStats.days_total ?? '?'} days`)
    : null
  ```
- Add tooltip or expanded info on hover/click:
  ```jsx
  <span style={S.tag('info')} title={`Cache source: ${cacheSource}\nValidated dates: ${cacheStats?.validated_dates?.join(', ')}`}>
    {cacheBadge}
  </span>
  ```

**Estimated lines:** ~20 lines

#### 5. UI: Enhanced SCREENING Warning
**Files:** `frontend/src/components/nautilus/NautilusPanel.jsx`

**Changes:**
- Distinguish cache source in SCREENING warning:
  ```jsx
  {resultClass === 'SCREENING' && (
    <div style={S.banner('warn')}>
      ⚠ {cacheSource === "nautilus_native" 
        ? "Nautilus-native screening result" 
        : "Legacy cache screening result"} 
      — validate candidates with fresh Nautilus replay before claiming edge.
    </div>
  )}
  ```

**Estimated lines:** ~5 lines

---

### Out of Scope

1. **Legacy cache bridge improvements**
   - No changes to `backend_nautilus/backtest/legacy_cache_bridge.py`
   - No changes to legacy cache validation rules
   - Rationale: Focus on API/UI clarity, not cache system internals

2. **Cache directory management**
   - No UI for browsing/creating cache directories
   - No cache cleanup/invalidation controls
   - Rationale: Cache management is a separate concern (future slice)

3. **UI tests**
   - No new UI tests for cache mode selection
   - Rationale: UI testing infrastructure not established; defer to separate slice

4. **Documentation**
   - No updates to user-facing docs (CLAUDE.md, README.md)
   - Rationale: API/UI changes are self-documenting; docs can follow in separate PR

5. **NautilusLivePanel**
   - No changes to live panel (not affected by cache mode selection)
   - Rationale: Live panel is separate from backtest flow

---

## Files Touched

| File | Lines Changed | Type |
|------|---------------|------|
| `backend_nautilus/api/backtest_routes.py` | ~50 | API (request/response) |
| `backend_nautilus/tests/test_api_backtest.py` | ~150 | Tests (API) |
| `frontend/src/components/nautilus/NautilusPanel.jsx` | ~105 | UI (controls + badges) |
| **Total** | **~305** | |

---

## Review Workload Forecast

### Changed Lines
- **API:** ~50 lines (cache_mode field, validation, subprocess command)
- **API Tests:** ~150 lines (5-6 new test cases)
- **UI:** ~105 lines (cache mode selector, validation, badge improvements)
- **Total:** ~305 lines

### Review Complexity
- **API:** Low-medium (straightforward field addition, validation logic)
- **API Tests:** Low (pattern established, clear coverage goals)
- **UI:** Medium (form state management, conditional rendering, validation feedback)

### Estimated Review Time
- **API + Tests:** 30-45 minutes
- **UI:** 45-60 minutes
- **Total:** 1.25-1.75 hours

### Risk Assessment
- **Fidelity risk:** None (no changes to indicator calculation, replay, or cache systems)
- **Backward compatibility risk:** Low (deprecate but keep `use_indicator_cache` field)
- **Operator confusion risk:** Reduced (explicit cache mode selection, clear provenance labels)

---

## Dependencies

### Upstream (Slice A)
- ✅ Cache contract established (nautilus-native vs legacy)
- ✅ Result classification system (`result_class`, `cache_source`, `cache_stats`)
- ✅ CLI flags (`--use-nautilus-cache`, `--use-indicator-cache`, `--cache-dir`)

### Downstream (Future Slices)
- Cache management UI (browse, clean, invalidate)
- Cache build automation (trigger cache build from UI)
- Multi-strategy cache orchestration
- Cache performance analytics (hit rate, time saved)

---

## Open Questions

1. **Backward compatibility:** Should we keep `use_indicator_cache` field indefinitely, or deprecate with warning and remove in future version?

2. **Cache directory defaults:** Should UI pre-fill default cache directory, or leave blank and let backend use default?

3. **Validation strictness:** Should UI block incompatible combinations (nautilus-native + native execution), or show warning and let backend reject?

4. **Cache mode naming:** Should we use "nautilus_native" / "legacy" / "none" in UI, or more user-friendly labels like "Canonical cache" / "Legacy cache" / "No cache"?

5. **Cache directory input:** Should UI validate cache directory exists, or let backend handle missing directory errors?

---

## Conclusion

Slice B should focus on **explicit cache mode selection** in API and UI to eliminate ambiguity and false confidence risk. The changes are low-risk (no fidelity impact), moderate effort (~305 lines), and directly address the capability-exposure mismatch identified in this exploration.

**Key deliverables:**
1. API: `cache_mode` field with three options (none, nautilus_native, legacy)
2. UI: Cache mode selector with validation feedback
3. UI: Improved cache badges that distinguish provenance
4. Tests: Full coverage of cache mode selection logic

**Success criteria:**
- Operator can explicitly select cache mode from UI
- Operator sees clear cache provenance in result badges
- Operator understands SCREENING semantics for cache results
- No false confidence from ambiguous cache labeling

---

## Appendix: Code References

### CLI Cache Flags
- `scripts/run_backtest_nautilus.py:187-200` (argparse definitions)
- `scripts/run_backtest_nautilus.py:456-520` (execution path branching)

### API Cache Handling
- `backend_nautilus/api/backtest_routes.py:378` (RunBody definition)
- `backend_nautilus/api/backtest_routes.py:596` (subprocess command construction)
- `backend_nautilus/api/backtest_routes.py:673-680` (result metadata)

### UI Cache Controls
- `frontend/src/components/nautilus/NautilusPanel.jsx:373` (useIndicatorCache state)
- `frontend/src/components/nautilus/NautilusPanel.jsx:530` (request body)
- `frontend/src/components/nautilus/NautilusPanel.jsx:586-594` (cache badge)
- `frontend/src/components/nautilus/NautilusPanel.jsx:832` (checkbox)
- `frontend/src/components/nautilus/NautilusPanel.jsx:948-952` (SCREENING warning)

### Cache Contract Tests
- `backend_nautilus/tests/test_cache_contract.py` (275 lines, comprehensive)
- `backend_nautilus/tests/test_api_backtest.py` (612 lines, gaps in cache coverage)
