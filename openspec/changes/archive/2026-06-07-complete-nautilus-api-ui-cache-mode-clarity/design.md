# Design: Complete Nautilus API/UI Cache Mode Clarity

**Change ID:** `complete-nautilus-api-ui-cache-mode-clarity`  
**Slice:** B — API/UI mode selector, provenance labels, result comprehension  
**Phase:** SDD-DESIGN  
**Status:** complete  
**Scope:** `backend_nautilus/api`, Nautilus backtest UI, API tests only. No implementation in this phase.

---

## 1. Executive design summary

Slice B adds an explicit cache mode contract to the Nautilus backtest API and UI without changing cache storage, replay, indicator math, fills, orders, paper/live, L2, or the legacy `backend/` engine.

The design introduces:

- `cache_mode: "none" | "nautilus_native" | "legacy"` on `RunBody`;
- `cache_dir: Optional[str]` used only for `nautilus_native`;
- a deprecated `use_indicator_cache` shim that continues to map to legacy cache;
- deterministic request normalization before subprocess launch;
- subprocess flag mapping to existing CLI flags only:
  - `none` → no cache flag;
  - `nautilus_native` → `--use-nautilus-cache` plus optional `--cache-dir`;
  - `legacy` → `--use-indicator-cache`;
- a UI selector replacing the old ambiguous checkbox;
- result badges/tooltips and SCREENING warnings that distinguish Nautilus-native cache from legacy bridge cache.

Primary goal: reduce false-confidence risk by making cache provenance and `SCREENING` semantics visible at request time and result review time.

---

## 2. Architecture decisions

### Decision 1 — API `cache_mode` is the source of truth

`cache_mode` becomes the forward-compatible request contract. `use_indicator_cache` remains accepted only as a deprecated compatibility shim.

**Rationale:** the existing boolean cannot represent three distinct modes and currently exposes only the legacy bridge path. The enum maps 1:1 to the existing CLI capability.

### Decision 2 — Do not modify CLI/cache/evaluator internals

The API only selects existing CLI flags. It does not alter `scripts/run_backtest_nautilus.py`, `backend_nautilus/backtest/nautilus_cache_evaluator.py`, `legacy_cache_bridge.py`, cache keys, or cache storage.

**Rationale:** Slice A already established the cache contract. Slice B is exposure and comprehension only.

### Decision 3 — Cross-field validation lives in API; cache artifact validation remains in evaluator

The API rejects impossible request combinations, especially `cache_mode="nautilus_native"` with any execution mode other than `compat_fixed_slippage`. Nautilus-native cache freshness, missing days, stale hashes, and snapshot validity remain owned by the evaluator.

**Rationale:** API validation prevents known contract violations before launch while preserving the evaluator as the fidelity authority.

### Decision 4 — Treat `cache_source="none"` as fresh replay in UI/result rendering

Current CLI fresh replay annotates metrics with `cache_source="none"`. The UI must normalize `null`, empty, and `"none"` to “no cache” so a fresh replay does not display a misleading `Cache: none` badge.

**Rationale:** result comprehension requires “no cache” to be visually distinct from a cache source. This is a rendering/API-surface normalization only; it does not affect metrics.

---

## 3. API model and contract

### `RunBody` changes

File: `backend_nautilus/api/backtest_routes.py`

Add imports/types:

- `Literal` from `typing`.
- Optional `Field` from `pydantic` if descriptions/deprecation text are desired.

Model shape:

```python
class RunBody(BaseModel):
    # existing fields...
    execution_mode: str = "compat_fixed_slippage"
    planner_mode: str = "warn"
    max_ticks: Optional[int] = None

    cache_mode: Literal["none", "nautilus_native", "legacy"] = "none"
    cache_dir: Optional[str] = None

    # deprecated compatibility shim
    use_indicator_cache: bool = False
    allow_native_experimental: bool = False
```

### `_BacktestRun` persistence changes

Add fields to `_BacktestRun.__init__`:

- `cache_mode: str = "none"`
- `cache_dir: Optional[str] = None`

Expose in `to_status_dict()`:

- `cache_mode`
- `cache_dir`
- keep `use_indicator_cache` for old consumers, but set it from the resolved mode: `cache_mode == "legacy"`.

### `POST /run` response additions

Existing response shape is preserved. Additive fields:

- `cache_mode`
- `cache_dir`
- `warnings` only when a deprecated shim is used.

When `use_indicator_cache=True` participates in resolution, set:

- header `Deprecation: true`
- body `warnings: ["use_indicator_cache is deprecated, set cache_mode='legacy' or 'none'"]`

### `GET /runs/{run_id}/result` additions

Additive top-level fields:

- `cache_mode`: resolved run-record mode;
- `cache_dir`: run-record requested directory or `null`.

Top-level `cache_source` should be normalized for result consumers:

- `None`, `""`, and `"none"` → `null`;
- `"nautilus_native"` and `"legacy_indicator_bridge"` pass through.

The nested `metrics` payload can remain the raw file contents for auditability.

---

## 4. Request normalization and validation algorithm

Implement a small helper near existing validation helpers, e.g. `_resolve_cache_request(body, response) -> tuple[str, Optional[str], list[str]]`.

Algorithm:

1. Start with `resolved_mode = body.cache_mode or "none"` and `warnings = []`.
2. If `body.use_indicator_cache is True`:
   - append the deprecation warning;
   - set `response.headers["Deprecation"] = "true"`;
   - if `resolved_mode in {"none", "legacy"}`: set `resolved_mode = "legacy"`;
   - if `resolved_mode == "nautilus_native"`: raise HTTP 400 with structured detail:
     ```json
     {
       "message": "Conflicting cache selection",
       "errors": ["use_indicator_cache is deprecated and cannot be combined with cache_mode='nautilus_native'"]
     }
     ```
3. If `resolved_mode == "nautilus_native"` and `body.execution_mode != "compat_fixed_slippage"`: raise HTTP 400 with structured detail naming both fields.
4. Resolve directory:
   - if `resolved_mode == "nautilus_native"`: `resolved_cache_dir = body.cache_dir.strip() or None`;
   - else: `resolved_cache_dir = None` and ignore any provided `cache_dir`.
5. Optional early path check: if a non-empty `resolved_cache_dir` is explicitly provided, resolve relative paths against `_PROJECT_ROOT` and return HTTP 400 if the path does not exist. This is only typo protection; evaluator validation remains authoritative.
6. Pass `resolved_mode` and `resolved_cache_dir` into `_BacktestRun` and command construction.

This helper should be called after basic `execution_mode` validation and before run creation/command construction.

---

## 5. Subprocess flag mapping

Keep all Nautilus integration through the existing CLI script and venv resolution.

Command mapping:

```python
if resolved_cache_mode == "nautilus_native":
    cmd.append("--use-nautilus-cache")
    if resolved_cache_dir:
        cmd.extend(["--cache-dir", resolved_cache_dir])
elif resolved_cache_mode == "legacy":
    cmd.append("--use-indicator-cache")
# none: no cache flags
```

Do not pass `--cache-dir` for `legacy` or `none`, even if the request body included one.

### Nautilus integration precision

- `--use-nautilus-cache` enters `evaluate_from_nautilus_cache`, using Nautilus-native actor-produced registry snapshots and Slice A strict validation. Result class remains `SCREENING`.
- `--use-indicator-cache` enters the legacy bridge path. Result class remains `SCREENING`, source `legacy_indicator_bridge`.
- Fresh replay (`cache_mode="none"`) remains the normal Nautilus backtest path and may be `VALIDATED`/`EXPERIMENTAL`/`BLOCKED` according to existing result-class logic.
- No actors, instruments, simulated exchange, fills, order semantics, or cache artifact schema are changed.

---

## 6. API flow sequence

```mermaid
sequenceDiagram
    participant UI as NautilusPanel
    participant API as POST /api/nautilus/backtest/run
    participant Run as _BacktestRun
    participant CLI as scripts/run_backtest_nautilus.py
    participant Eval as Existing evaluator/cache path

    UI->>API: RunBody(cache_mode, cache_dir, execution_mode, ...)
    API->>API: Validate dates/params/execution_mode
    API->>API: Resolve deprecated use_indicator_cache shim
    API->>API: Reject nautilus_native unless compat_fixed_slippage
    API->>Run: Persist resolved cache_mode/cache_dir
    API->>CLI: Launch subprocess with mapped cache flags
    CLI->>Eval: none / --use-nautilus-cache / --use-indicator-cache
    Eval-->>CLI: metrics.json(result_class, cache_source, cache_stats)
    CLI-->>API: process exits; result files available
    UI->>API: GET /runs/{run_id}/result
    API-->>UI: result + cache_mode/cache_dir/cache_source/cache_stats
```

---

## 7. UI state and rendering design

File: `frontend/src/components/nautilus/NautilusPanel.jsx`

### State

Replace:

```jsx
const [useIndicatorCache, setUseIndicatorCache] = useState(false)
```

With:

```jsx
const DEFAULT_NAUTILUS_CACHE_DIR = 'data/nautilus_indicator_cache/btcusdt_precise'
const [cacheMode, setCacheMode] = useState('none')
const [cacheDir, setCacheDir] = useState(DEFAULT_NAUTILUS_CACHE_DIR)
```

Computed state:

```jsx
const cacheModeIncompatible =
  cacheMode === 'nautilus_native' && executionMode !== 'compat_fixed_slippage'
```

### Selector rendering

In ADVANCED, replace the checkbox with a select:

- `none` → `No cache (fresh replay)`
- `nautilus_native` → `Nautilus-native cache (SCREENING only)`
- `legacy` → `Legacy indicator cache (bridge, deprecated)`

Disable while `isRunning`.

### Cache directory input

Render only when `cacheMode === 'nautilus_native'`:

- text input;
- pre-filled with `DEFAULT_NAUTILUS_CACHE_DIR`;
- disabled while running;
- if cleared, request omits `cache_dir` and CLI default applies.

### Incompatible-combination warning

Render a danger banner when `cacheModeIncompatible`:

> ⚠ Nautilus-native cache requires execution_mode = compat_fixed_slippage.

The banner warns before submit. The run button does not need to be blocked; the API remains source of truth and will return 400.

### Request body

Build request with the new contract:

```jsx
body = {
  ...body,
  // existing fields...
  cache_mode: cacheMode,
  allow_native_experimental: allowNativeExperimental,
}

if (cacheMode === 'nautilus_native' && cacheDir.trim()) {
  body.cache_dir = cacheDir.trim()
}
```

Do not send `use_indicator_cache` from the new UI.

---

## 8. UI result provenance rendering

Add small local helper functions in `NautilusPanel.jsx` (or inline constants if keeping diff minimal):

- `normalizeCacheSource(source)` → returns `null` for falsy/`"none"`, else source.
- `cacheCoverage(cacheStats)` → prefers `days_cached/days_total`; falls back to `validated_dates.length/requested_dates.length`.
- `formatCacheBadge(cacheSource, cacheStats)`.
- `formatCacheTooltip(cacheSource, cacheStats)`.
- `formatScreeningWarning(cacheSource)`.

### Badge text rules

- `nautilus_native`:
  - `Nautilus-native (SCREENING) · 5/5 days · 45.2s`
- `legacy_indicator_bridge`:
  - `Legacy cache · 5/10 days`
- unknown source:
  - `Cache: <source>`
- fresh replay:
  - no cache badge.

Use existing `S.tag('info')`. Add `title={cacheTooltip}` to expose provenance.

### Tooltip fields

Include available values:

- `cache_source`
- `cache_mode`
- `cache_dir`
- `validated_dates`
- `requested_dates`
- `missing_dates`
- `elapsed_s`

Missing values should render as `N/A` or be omitted, never break the badge.

### SCREENING warning rules

- `nautilus_native`:
  - `⚠ Nautilus-native cache screening result — validate candidates with fresh Nautilus replay before claiming edge.`
- `legacy_indicator_bridge`:
  - `⚠ Legacy cache screening result (bridge, lenient validation) — rebuild with --use-nautilus-cache when possible and validate with fresh Nautilus replay before claiming edge.`
- fallback:
  - keep the generic cache screening warning.

---

## 9. UI flow sequence

```mermaid
sequenceDiagram
    participant Op as Operator
    participant UI as NautilusPanel
    participant API as Nautilus API

    Op->>UI: Opens ADVANCED
    UI-->>Op: Shows cache selector (none/native/legacy)
    Op->>UI: Selects nautilus_native
    UI-->>Op: Shows cache_dir input and compatibility banner if needed
    Op->>UI: Runs backtest
    UI->>API: POST /run with cache_mode/cache_dir
    API-->>UI: run_id + resolved cache_mode
    UI->>API: Poll status/result
    API-->>UI: result_class, cache_source, cache_stats
    UI-->>Op: Shows result_class badge, cache provenance badge, SCREENING warning
```

---

## 10. Test design

### API tests — required

File: `backend_nautilus/tests/test_api_backtest.py`

Use existing mocked `subprocess.Popen`, `_strategy_exists`, `_check_data_available`, `_RESULTS_DIR`, and `_LOGS_DIR` patterns.

Add tests for:

1. default omitted `cache_mode` launches with no `--use-nautilus-cache`, no `--use-indicator-cache`, no `--cache-dir`;
2. `cache_mode="nautilus_native"` + compat mode adds `--use-nautilus-cache` only;
3. `cache_mode="nautilus_native"` + `cache_dir="/custom/path"` adds both `--use-nautilus-cache` and `--cache-dir /custom/path`;
4. `cache_mode="legacy"` adds `--use-indicator-cache` and never `--cache-dir`;
5. `cache_mode="legacy"` + stale `cache_dir` ignores the dir;
6. `cache_mode="nautilus_native"` + `execution_mode="nautilus_trade_fill"` returns 400 and does not call `Popen`;
7. `use_indicator_cache=True` with omitted/default `cache_mode` resolves to legacy, emits `Deprecation: true`, returns `warnings`, and command has `--use-indicator-cache`;
8. `use_indicator_cache=True` + `cache_mode="legacy"` is accepted with deprecation warning;
9. `use_indicator_cache=True` + `cache_mode="nautilus_native"` returns 400 and does not call `Popen`;
10. result/status payload includes persisted `cache_mode` and `cache_dir`;
11. fresh replay result with raw metrics `cache_source="none"` does not expose a cache source as top-level provenance, if API normalization is implemented.

### UI tests — deferred/minimal strategy

No new `NautilusPanel` Vitest suite is required in Slice B because the component currently has no tests and meaningful setup/fetch mocking would exceed this slice's intended review size.

Minimal verification strategy for apply/verify:

- static review of request body construction to ensure `use_indicator_cache` is gone from new UI submissions;
- manual browser check of ADVANCED selector states;
- manual result rendering check with mocked/real result payloads for `nautilus_native`, `legacy_indicator_bridge`, and fresh replay;
- future follow-up: extract formatting helpers and test them as pure functions once UI test scaffolding is introduced.

---

## 11. Rollout and rollback

### Rollout

1. Land API model/normalization/tests first under strict TDD.
2. Update UI selector/request body/result provenance in the same slice if total diff remains under review budget.
3. Verify with `pytest backend_nautilus/tests/test_api_backtest.py`.
4. Do not run builds.
5. Do not modify cache, CLI, trading, or legacy backend files.

### Rollback

Rollback is safe and non-destructive:

1. Revert `backend_nautilus/api/backtest_routes.py` changes. Existing `use_indicator_cache` boolean behavior returns.
2. Revert added API tests.
3. Revert `frontend/src/components/nautilus/NautilusPanel.jsx` to the checkbox UI.
4. Ignore any persisted in-memory `cache_mode/cache_dir` fields; run store is not durable.

No cache artifacts, strategy files, fills, orders, or historical results require migration.

---

## 12. Files touched and review-line forecast

| File | Change type | Forecast |
|---|---:|---:|
| `backend_nautilus/api/backtest_routes.py` | API model, normalization, command mapping, result/status fields | ~65-85 lines |
| `backend_nautilus/tests/test_api_backtest.py` | cache-mode request/validation tests | ~150-180 lines |
| `frontend/src/components/nautilus/NautilusPanel.jsx` | selector, cache dir input, warnings, badge/tooltip rendering | ~110-140 lines |
| **Total** |  | **~325-405 lines** |

Review budget risk is near the configured 400-line threshold if optional path-existence tests or UI helper extraction grow. If implementation exceeds 400 changed lines, split into:

- B1: API + tests;
- B2: UI selector/provenance rendering.

---

## 13. Risks and mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| UI says one mode but sends another | false confidence | one `cacheMode` state; remove old checkbox state from request builder |
| Deprecated shim silently overrides explicit native request | wrong cache path | 400 on `use_indicator_cache=True` + `cache_mode="nautilus_native"` |
| Nautilus-native cache launched with native fill mode | violates Slice A contract | API 400 plus existing CLI fail-fast |
| Fresh replay displays as `Cache: none` | operator confusion | normalize `"none"` to no cache badge |
| Diff exceeds review budget | review fatigue | split API/tests and UI if forecast crosses 400 lines |
| UI behavior untested | regression risk | keep UI changes local/simple; manual verification; future UI test slice |

---

## 14. Explicit non-goals

Do not modify:

- any file under `backend/`;
- `scripts/run_backtest_nautilus.py`;
- `scripts/build_cache_nautilus.py`;
- `backend_nautilus/backtest/cache.py`;
- `backend_nautilus/backtest/nautilus_cache.py`;
- `backend_nautilus/backtest/nautilus_cache_evaluator.py`;
- `backend_nautilus/backtest/legacy_cache_bridge.py`;
- `backend_nautilus/backtest/bar_snapshot_actor.py`;
- indicator math, signal logic, fill/order semantics, exchange integration, paper/live, or L2/depth behavior.

---

## 15. Next recommended phase

Proceed to `sdd-tasks`, with implementation tasks ordered as:

1. API tests for cache-mode contract;
2. API model/normalization/flag mapping;
3. UI selector/request body;
4. UI provenance badge and SCREENING warning;
5. targeted verification.
