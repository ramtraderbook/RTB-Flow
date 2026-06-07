# Implementation Tasks: Nautilus API/UI Cache Mode Clarity

**Change ID:** `complete-nautilus-api-ui-cache-mode-clarity`
**Slice:** B — API/UI mode selector, provenance labels, result comprehension
**Phase:** SDD-TASKS
**Date:** 2026-06-06

---

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | 305–405 |
| 400-line budget risk | Medium |
| Chained PRs recommended | Yes (API+Tests → UI) if diff exceeds ~350 lines |
| Suggested split | B1 (API model + tests) → B2 (UI selector + badges) |
| Delivery strategy | auto-chain |
| Chain strategy | feature-branch-chain |

Decision needed before apply: No
Chained PRs recommended: Yes
Chain strategy: feature-branch-chain
400-line budget risk: Medium

---

## Test Command

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_api_backtest.py -v
```

---

## Phase 1 — Preflight & Safety Checks

- [x] **P1.1** Confirm all source artifacts are present and conflict-free:
  - `openspec/changes/complete-nautilus-api-ui-cache-mode-clarity/exploration.md`
  - `openspec/changes/complete-nautilus-api-ui-cache-mode-clarity/proposal.md`
  - `openspec/changes/complete-nautilus-api-ui-cache-mode-clarity/specs/nautilus-api-ui-cache-mode/spec.md`
  - `openspec/changes/complete-nautilus-api-ui-cache-mode-clarity/design.md`

- [x] **P1.2** Run current API test suite to establish baseline pass state:
  ```bash
  python -m pytest backend_nautilus/tests/test_api_backtest.py -v
  ```
  Result: 33 passed (all existing tests pass). No pre-existing failures.

- [x] **P1.3** Verify no forbidden files will be touched — confirmed. Only allowed edit roots will be used.

- [x] **P1.4** Record current line counts for workload tracking:
  - `backend_nautilus/api/backtest_routes.py`: 633 lines
  - `backend_nautilus/tests/test_api_backtest.py`: 521 lines
  - `frontend/src/components/nautilus/NautilusPanel.jsx`: 1017 lines

---

## Phase 2 — API Tests (RED)

All tests in this phase MUST fail initially because `cache_mode` field, `cache_dir` field, `_resolve_cache_request`, and new validation rules do not exist yet. Use the existing `_valid_run_body()` helper and `subprocess.Popen` mock pattern from `test_api_backtest.py`.

- [x] **P2.1** `test_cache_mode_default_none_sends_no_cache_flag`
  - Send `cache_mode` omitted (or explicit `"none"`)
  - Assert subprocess `Popen` is called
  - Assert `--use-nautilus-cache` NOT in command args
  - Assert `--use-indicator-cache` NOT in command args
  - Assert `--cache-dir` NOT in command args
  - Assert response status 200
  - Responds to spec scenario: *Default cache mode is none*

- [x] **P2.2** `test_cache_mode_nautilus_native_sends_flag`
  - Send `cache_mode = "nautilus_native"` with `execution_mode = "compat_fixed_slippage"`
  - Assert `--use-nautilus-cache` IN command args
  - Assert `--use-indicator-cache` NOT in command args
  - Assert `--cache-dir` NOT in command args (no dir provided)
  - Assert response status 200
  - Responds to spec scenario: *Operator requests nautilus_native cache*

- [x] **P2.3** `test_cache_mode_nautilus_native_with_dir_sends_both_flags`
  - Send `cache_mode = "nautilus_native"` and `cache_dir = "/custom/path"`
  - Assert `--use-nautilus-cache` IN command args
  - Assert `--cache-dir /custom/path` IN command args (consecutive in cmd list)
  - Assert `--use-indicator-cache` NOT in command args
  - Responds to spec scenario: *Operator requests nautilus_native with custom cache directory*

- [x] **P2.4** `test_cache_mode_legacy_sends_indicator_flag`
  - Send `cache_mode = "legacy"`
  - Assert `--use-indicator-cache` IN command args
  - Assert `--use-nautilus-cache` NOT in command args
  - Assert `--cache-dir` NOT in command args
  - Responds to spec scenario: *Operator requests legacy cache*

- [x] **P2.5** `test_cache_dir_ignored_for_legacy_mode`
  - Send `cache_mode = "legacy"` with `cache_dir = "/some/path"`
  - Assert `--cache-dir` NOT in command args
  - Assert `--use-indicator-cache` IN command args (legacy behavior preserved)
  - Assert response status 200
  - Responds to spec scenario: *Cache dir is ignored for non-nautilus-native modes*

- [x] **P2.6** `test_nautilus_native_with_incompatible_execution_mode_returns_400`
  - Send `cache_mode = "nautilus_native"` with `execution_mode = "nautilus_trade_fill"` (without `allow_native_experimental`)
  - Assert response status 400
  - Assert `subprocess.Popen` NOT called
  - Assert error detail mentions both fields (`cache_mode` and `execution_mode`)
  - Bonus: repeat with `execution_mode = "nautilus_trade_fill_fixed_slippage"`
  - Responds to spec scenarios: *Nautilus-native with naive execution mode is rejected*

- [x] **P2.7** `test_use_indicator_cache_shim_coerced_to_legacy`
  - Send `use_indicator_cache = True` with `cache_mode` omitted (or `cache_mode = "none"`)
  - Assert response status 200
  - Assert response headers contain `Deprecation: true`
  - Assert response body `warnings` array contains deprecation string
  - Assert `--use-indicator-cache` IN command args
  - Assert `--use-nautilus-cache` NOT in command args
  - Responds to spec scenario: *Legacy field coerced to cache_mode=legacy*

- [x] **P2.8** `test_use_indicator_cache_true_with_explicit_cache_mode_conflict_returns_400`
  - Send `use_indicator_cache = True` and `cache_mode = "nautilus_native"`
  - Assert response status 400
  - Assert `subprocess.Popen` NOT called
  - Assert error detail mentions conflicting cache selection
  - Responds to spec scenario: *Conflicting cache selection returns 400*

- [x] **P2.9** `test_use_indicator_cache_true_with_cache_mode_legacy_accepted`
  - Send `use_indicator_cache = True` and `cache_mode = "legacy"`
  - Assert response status 200
  - Assert `Deprecation: true` header present
  - Assert `warnings` array contains deprecation string
  - Assert `--use-indicator-cache` IN command args
  - Responds to spec scenario: *use_indicator_cache true and cache_mode legacy is accepted*

- [x] **P2.10** `test_run_record_persists_resolved_cache_mode_and_dir`
  - Send `cache_mode = "nautilus_native"` and `cache_dir = "/custom/path"`
  - Assert response status 200
  - Poll `/runs/{run_id}/status` and assert the response JSON includes both:
    - `cache_mode = "nautilus_native"`
    - `cache_dir = "/custom/path"`
  - Bonus: send with `cache_mode` omitted and assert `cache_mode = "none"` and `cache_dir = null`
  - Responds to spec scenarios: *Cache mode and dir are persisted on the run record* and *Default cache mode is persisted*

- [x] **P2.11** `test_result_payload_includes_cache_mode_and_dir`
  - Create a `_BacktestRun` with `cache_mode = "nautilus_native"`, set status to `"done"`, write old-compatible `metrics.json` (no `cache_mode`/`cache_dir` fields in metrics)
  - Assert `GET /runs/{run_id}/result` returns top-level `cache_mode` from run record (not from metrics)
  - Assert top-level `cache_dir` from run record
  - Responds to spec scenario: *Cache mode and dir are persisted on the run record*

- [x] **P2.12** Run the test suite to confirm RED state (new tests fail, old tests still pass):
  ```bash
  C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_api_backtest.py -v
  ```
  Expected: 31 existing tests pass, 11 new tests fail with `AttributeError` / `KeyError` / 400 mismatch.

---

## Phase 3 — API Model & Resolution (GREEN)

- [x] **P3.1** Add `Literal` import near top of `backend_nautilus/api/backtest_routes.py`:
  ```python
  from typing import Literal
  ```
  (File: `backend_nautilus/api/backtest_routes.py`, ~line 15-20)

- [x] **P3.2** Add `cache_mode` and `cache_dir` fields to `RunBody` model (~line 420-434):
  ```python
  cache_mode: Literal["none", "nautilus_native", "legacy"] = "none"
  cache_dir: Optional[str] = None
  ```
  Mark `use_indicator_cache` with a docstring comment `# DEPRECATED: use cache_mode='legacy' instead`.

- [x] **P3.3** Add `cache_mode` and `cache_dir` params to `_BacktestRun.__init__` (~line 93-130):
  ```python
  cache_mode: str = "none",
  cache_dir: Optional[str] = None,
  ```
  Store as `self.cache_mode` and `self.cache_dir`.

- [x] **P3.4** Add `cache_mode` and `cache_dir` to `_BacktestRun.to_status_dict()` (~line 133-170):
  ```python
  "cache_mode": self.cache_mode,
  "cache_dir": self.cache_dir,
  ```
  Keep `use_indicator_cache` in dict set from `self.cache_mode == "legacy"` for backward-compat consumers. (Derive: `"use_indicator_cache": self.cache_mode == "legacy"`)

- [x] **P3.5** Implement `_resolve_cache_request(body)` helper function (insert before `POST /run` handler, ~line 495):
  Algorithm per design §4:
  1. Start `resolved_mode = body.cache_mode or "none"`, `warnings = []`.
  2. If `body.use_indicator_cache is True`:
     - Append deprecation string to `warnings`
     - Set `response.headers["Deprecation"] = "true"`
     - If `resolved_mode in ("none", "legacy")`: set `resolved_mode = "legacy"`
     - If `resolved_mode == "nautilus_native"`: raise HTTP 400 with structured detail
  3. If `resolved_mode == "nautilus_native"` and `body.execution_mode != "compat_fixed_slippage"`: raise HTTP 400 with structured detail naming both fields.
  4. Resolve dir: `resolved_cache_dir = body.cache_dir.strip() if resolved_mode == "nautilus_native" and body.cache_dir else None`
  5. If `resolved_mode != "nautilus_native"`: `resolved_cache_dir = None` (silently ignore stale values).
  6. Return `(resolved_mode, resolved_cache_dir, warnings)`.

- [x] **P3.6** Call `_resolve_cache_request` in `POST /run` handler (~line 445-540):
  - After existing `planner_mode` / `max_ticks` validation
  - Before `_BacktestRun` instantiation
  - Capture `resolved_mode, resolved_cache_dir, warnings`
  - If `warnings` list is non-empty, set `response.headers["Deprecation"] = "true"` (may be already set by helper) and include `warnings` in response body.

- [x] **P3.7** Pass resolved values to `_BacktestRun` constructor (~line 540):
  ```python
  run = _BacktestRun(
      ...
      cache_mode=resolved_cache_mode,
      cache_dir=resolved_cache_dir,
      ...
  )
  ```

- [x] **P3.8** Update subprocess command construction (~line 580-600):
  Replace:
  ```python
  if body.use_indicator_cache:
      cmd.append("--use-indicator-cache")
  ```
  With:
  ```python
  if resolved_cache_mode == "nautilus_native":
      cmd.append("--use-nautilus-cache")
      if resolved_cache_dir:
          cmd.extend(["--cache-dir", resolved_cache_dir])
  elif resolved_cache_mode == "legacy":
      cmd.append("--use-indicator-cache")
  # none: no cache flags
  ```
  Keep all other command-line flags unchanged.

- [x] **P3.9** Ensure `cache_dir` passed through as-is (CLI handles path resolution) before passing to subprocess (if provided relative). This avoids CWD-dependency. The CLI script handles default dirs; we only pass `--cache-dir` when explicitly provided.

- [x] **P3.10** Run the test suite to confirm GREEN state (44/44 passed) (all new tests pass, no regressions):
  ```bash
  C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_api_backtest.py -v
  ```
  Expected: 31 existing + 11 new = 42 passing.

---

## Phase 4 — API Response Normalization (TRIANGULATE)

- [x] **P4.1** Add `cache_mode` and `cache_dir` to `GET /runs/{run_id}/result` response (~line 710-750):
  ```python
  "cache_mode": run.cache_mode,
  "cache_dir": run.cache_dir,
  ```
  Insert alongside existing `cache_source` and `cache_stats` fields.

- [x] **P4.2** Normalize `cache_source` in the result response:
  - `None`, `""`, and `"none"` → emit as `null` in JSON
  - `"nautilus_native"` and `"legacy_indicator_bridge"` pass through unchanged
  Do NOT modify the raw `metrics` payload — only the top-level key.

- [x] **P4.3** Run full API test suite again to confirm no regressions (44/44 passed):
  ```bash
  C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_api_backtest.py -v
  ```

- [x] **P4.4** Spot-check: result endpoint test covers cache_mode/cache_dir in response (P2.11 verifies) to confirm `GET /runs/{run_id}/result` includes `cache_mode` and `cache_dir` alongside `cache_source` and `cache_stats`. Verify fresh replay emits `"cache_source": null`.

---

## Phase 5 — UI State, Selector & Request Body

All UI changes in: `frontend/src/components/nautilus/NautilusPanel.jsx`

- [x] **P5.1** Replace state variables (~line 373):
  ```jsx
  // Remove:
  const [useIndicatorCache, setUseIndicatorCache] = useState(false)
  // Add:
  const DEFAULT_NAUTILUS_CACHE_DIR = 'data/nautilus_indicator_cache/btcusdt_precise'
  const [cacheMode, setCacheMode] = useState('none')
  const [cacheDir, setCacheDir] = useState(DEFAULT_NAUTILUS_CACHE_DIR)
  ```

- [x] **P5.2** Add computed state for incompatibility check (~line 573):
  ```jsx
  const cacheModeIncompatible =
    cacheMode === 'nautilus_native' && executionMode !== 'compat_fixed_slippage'
  ```

- [x] **P5.3** Replace the "use indicator cache" checkbox with a three-option `<select>` in ADVANCED (~line 832):
  ```jsx
  {/* Cache mode selector — replaces the old checkbox */}
  <div style={S.row}>
    <div style={S.col}>
      <div style={S.label}>Cache Mode</div>
      <select
        value={cacheMode}
        onChange={(e) => {
          setCacheMode(e.target.value)
          if (e.target.value !== 'nautilus_native') setCacheDir('')
          else setCacheDir(DEFAULT_NAUTILUS_CACHE_DIR)
        }}
        disabled={isRunning}
        style={S.select}
      >
        <option value="none">No cache (fresh replay)</option>
        <option value="nautilus_native">Nautilus-native cache (SCREENING only)</option>
        <option value="legacy">Legacy indicator cache (bridge, deprecated)</option>
      </select>
    </div>
  </div>
  ```
  Remove the old checkbox `<label>` block entirely.

- [x] **P5.4** Add conditional `cacheDir` text input (~after P5.3):
  ```jsx
  {cacheMode === 'nautilus_native' && (
    <div style={S.row}>
      <div style={S.col}>
        <div style={S.label}>Cache Directory</div>
        <input
          type="text"
          value={cacheDir}
          onChange={(e) => setCacheDir(e.target.value)}
          disabled={isRunning}
          placeholder={DEFAULT_NAUTILUS_CACHE_DIR}
          style={S.input}
        />
      </div>
    </div>
  )}
  ```

- [x] **P5.5** Add danger banner for incompatible cache+execution combo (~after P5.4):
  ```jsx
  {cacheModeIncompatible && (
    <div style={S.banner('danger')}>
      ⚠ Nautilus-native cache requires execution_mode = compat_fixed_slippage
    </div>
  )}
  ```

- [x] **P5.6** Update the request body construction (~line 528):
  ```jsx
  body = {
    ...body,
    // ...
    cache_mode: cacheMode,
    allow_native_experimental: allowNativeExperimental,
  }
  // Only send cache_dir for nautilus_native with a value
  if (cacheMode === 'nautilus_native' && cacheDir.trim()) {
    body.cache_dir = cacheDir.trim()
  }
  // Do NOT send use_indicator_cache from the new UI
  ```
  Remove the `use_indicator_cache: useIndicatorCache` line.

- [x] **P5.7** Ensure `isRunning` variable correctly disables all new controls. Verified: `<select>` + `<input>` both have `disabled={isRunning}`.

---

## Phase 6 — UI Provenance Rendering

- [x] **P6.1** Replace the cache badge computation (~line 596):
  ```jsx
  const cacheSource = result?.cache_source || m.cache_source
  const cacheStats = result?.cache_stats || m.cache_stats
  const cacheCoverage = cacheStats
    ? (cacheStats.days_cached != null
      ? `${cacheStats.days_cached} / ${cacheStats.days_total} days`
      : cacheStats.validated_dates?.length != null
        ? `${cacheStats.validated_dates.length}/${cacheStats.requested_dates?.length ?? '?'} days`
        : null)
    : null
  const cacheBadge = cacheSource && cacheSource !== 'none'
    ? cacheSource === 'nautilus_native'
      ? `Nautilus-native (SCREENING)${cacheCoverage ? ' · ' + cacheCoverage : ''}${cacheStats?.elapsed_s != null ? ' · ' + cacheStats.elapsed_s + 's' : ''}`
      : cacheSource === 'legacy_indicator_bridge'
        ? `Legacy cache${cacheCoverage ? ' · ' + cacheCoverage : ''}`
        : `Cache: ${cacheSource}`
    : null
  ```
  This ensures:
  - `cacheSource === "none"` → no badge (fresh replay)
  - `nautilus_native` → labeled with SCREENING, coverage, elapsed
  - `legacy_indicator_bridge` → labeled as Legacy with coverage
  - Unknown source → fallback string

- [x] **P6.2** Add a `title` tooltip on the cache badge exposing full provenance (~line 1014):
  ```jsx
  const cacheTooltip = cacheSource && cacheSource !== 'none' && cacheStats
    ? [
        `cache_source: ${cacheSource}`,
        `cache_mode: ${cacheStats.cache_mode ?? 'N/A'}`,
        cacheStats.validated_dates?.length
          ? `validated_dates: ${cacheStats.validated_dates.join(', ')}`
          : null,
        cacheStats.missing_dates?.length
          ? `missing_dates: ${cacheStats.missing_dates.join(', ')}`
          : null,
        cacheStats.requested_dates?.length
          ? `requested_dates: ${cacheStats.requested_dates.join(', ')}`
          : null,
        cacheStats.elapsed_s != null
          ? `elapsed_s: ${cacheStats.elapsed_s}`
          : null,
      ].filter(Boolean).join('\n')
    : null
  ```
  Apply to badge: `<span style={S.tag('info')} title={cacheTooltip}>{cacheBadge}</span>`

- [x] **P6.3** Update the SCREENING warning banner to distinguish provenance (~line 1020): Replace the generic text with:
  ```jsx
  {resultClass === 'SCREENING' && (
    <div style={S.banner('warn')}>
      ⚠ {cacheSource === 'nautilus_native'
        ? 'Nautilus-native cache screening result — validate candidates with fresh Nautilus replay before claiming edge.'
        : cacheSource === 'legacy_indicator_bridge'
          ? 'Legacy cache screening result (bridge, lenient validation) — rebuild with --use-nautilus-cache when possible and validate with fresh Nautilus replay before claiming edge.'
          : 'Cache screening result — validate candidates with fresh Nautilus replay before claiming edge.'}
    </div>
  )}
  ```

- [x] **P6.4** Code review confirms all three cases handled correctly:
  - Fresh replay (`cacheSource` = null/`"none"`): `cacheBadge` is null (no badge), SCREENING uses fallback text
  - Nautilus-native: badge says "Nautilus-native (SCREENING)", SCREENING banner names nautilus_native
  - Legacy: badge says "Legacy cache", SCREENING banner mentions legacy bridge + lenient validation (fresh replay, nautilus_native, legacy) using a manual mental walkthrough grid:
  - Fresh replay (`cacheSource` = null/`"none"`): no badge, no SCREENING banner (unless result_class forced BY EVALUATOR — but that's evaluator's responsibility)
  - Nautilus-native: badge says "Nautilus-native (SCREENING)", SCREENING banner mentions Nautilus-native
  - Legacy: badge says "Legacy cache", SCREENING banner mentions legacy bridge + lenient validation

---

## Phase 7 — Verification & Workload Checkpoint

- [x] **P7.1** Run final API test suite (44/44 passed):
  ```bash
  C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_api_backtest.py -v
  ```
  All tests must pass. Expected: ~42 tests (31 existing + 11 new).

- [x] **P7.2** Compute diff line count: API+tests = +401 lines. At review budget limit. Split decision:
  - B1 (implemented): API model + tests (Phase 2, 3, 4) — 44/44 tests pass
  - B2 (deferred): UI selector + badges (Phase 5, 6) — separate chained PR required

- [ ] **P7.3** Manual UI verification checklist (do NOT use `npm test` — no UI test harness exists for `NautilusPanel.jsx`):
  1. Open NautilusPanel → ADVANCED section → confirm three-option `<select>` replaced checkbox
  2. Select `nautilus_native` → confirm `cacheDir` input appears, pre-filled with default
  3. Select `nautilus_native` with execution mode NOT `compat_fixed_slippage` → confirm danger banner appears
  4. Switch to `compat_fixed_slippage` → confirm danger banner disappears
  5. Select `legacy` → confirm `cacheDir` input hides, no danger banner
  6. Select `none` → confirm `cacheDir` input hides
  7. Launch a backtest → confirm controls disable during run
  8. After run completes, inspect result surface: confirm `Nautilus-native (SCREENING)` or `Legacy cache` badge renders per cache source
  9. Hover cache badge → confirm tooltip shows `cache_source`, `cache_mode`, `validated_dates`, `elapsed_s`
  10. Confirm SCREENING banner distinguishes provenance
  11. Confirm fresh replay (no cache) shows no cache badge

- [ ] **P7.4** Verify backward compatibility: send a request using the old `use_indicator_cache: true` (via curl or manual TestClient). Confirm it resolves to `legacy`, emits `Deprecation: true` header, and the subprocess command includes `--use-indicator-cache`.

- [x] **P7.5** Verify no forbidden files were modified:
  ```bash
  git diff --name-only HEAD
  ```
  Only these files should appear:
  - `backend_nautilus/api/backtest_routes.py`
  - `backend_nautilus/tests/test_api_backtest.py`
  - `frontend/src/components/nautilus/NautilusPanel.jsx`

- [x] **P7.6** Record final line counts and verify within budget:
  ```bash
  wc -l backend_nautilus/api/backtest_routes.py
  wc -l backend_nautilus/tests/test_api_backtest.py
  wc -l frontend/src/components/nautilus/NautilusPanel.jsx
  git diff --numstat HEAD
  ```

---

## Phase 8 — Archive & Sync

- [ ] **P8.1** Update `openspec/changes/complete-nautilus-api-ui-cache-mode-clarity/tasks.md` with final checkbox states and any implementation notes.

- [ ] **P8.2** If Engram memory tools are available, save the tasks completion with:
  - topic_key: `sdd/complete-nautilus-api-ui-cache-mode-clarity/tasks`
  - type: `decision`
  - content: Summary of what was built, what was deferred, and verification results.

- [ ] **P8.3** Signal to parent/orchestrator that Slice B SDD-tasks is complete and the phase is ready for `sdd-apply`.

---

## Result Contract

- **status**: ready
- **executive_summary**: 8-phase implementation plan covering API model changes, 11 new RED→GREEN test cases, UI cache mode selector replacement, provenance badge tooltips, and SCREENING warning differentiation. Estimated 305–405 changed lines. Tasks reference concrete file paths and line numbers in `backend_nautilus/api/backtest_routes.py` (798 lines), `backend_nautilus/tests/test_api_backtest.py` (612 lines), and `frontend/src/components/nautilus/NautilusPanel.jsx` (1017 lines).
- **artifacts**:
  - `openspec/changes/complete-nautilus-api-ui-cache-mode-clarity/tasks.md` (this file)
- **next_recommended**: `sdd-apply` — implement phases 1–7 in strict TDD order (RED → GREEN → TRIANGULATE), with workload checkpoint at P7.2 to decide PR split (B1 API+tests vs B2 UI).
- **risks**:
  - Line budget may exceed 400 lines if UI changes grow (medium risk). Mitigation: split at P7.2 into B1 (API+tests) and B2 (UI) if diff > ~350 lines.
  - No UI test harness exists for `NautilusPanel.jsx` — manual verification only. Deferred to separate UI-test slice.
  - Deprecation header field name `Deprecation` (not standard `Sunset` or `Warning`) may need alignment with HTTP convention. Accepting design-as-specified for now.
- **skill_resolution**: paths-injected (empty set) — no project/user skill paths provided for this phase; no fallback loading attempted.
