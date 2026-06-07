# Delta for Nautilus API/UI Cache Mode

Canonical spec: `openspec/specs/nautilus-cache-contract/spec.md`

This delta covers Slice B — the API and UI surface that exposes the Slice A cache contract to operators. It adds new requirements for request handling and UI presentation; it does not modify the cache contract itself, indicator math, fill model, trading decisions, or any file under `backend/`.

---

## ADDED Requirements

### Requirement: API Cache Mode Request Field

The API `RunBody` model MUST accept an explicit `cache_mode` field with three allowed values and MUST resolve it deterministically into a subprocess command.

#### Scenario: Default cache mode is none

- GIVEN a run request is submitted with no `cache_mode` field
- WHEN the request is processed
- THEN `cache_mode` MUST default to `"none"`
- AND the subprocess command MUST NOT include `--use-nautilus-cache` or `--use-indicator-cache`

#### Scenario: Operator requests nautilus_native cache

- GIVEN a run request is submitted with `cache_mode = "nautilus_native"` and `execution_mode = "compat_fixed_slippage"`
- WHEN the request is processed
- THEN the subprocess command MUST include `--use-nautilus-cache`
- AND the subprocess command MUST NOT include `--use-indicator-cache`

#### Scenario: Operator requests nautilus_native with custom cache directory

- GIVEN a run request is submitted with `cache_mode = "nautilus_native"` and `cache_dir = "/custom/path"`
- WHEN the request is processed
- THEN the subprocess command MUST include `--use-nautilus-cache` and `--cache-dir /custom/path`

#### Scenario: Operator requests legacy cache

- GIVEN a run request is submitted with `cache_mode = "legacy"`
- WHEN the request is processed
- THEN the subprocess command MUST include `--use-indicator-cache`
- AND the subprocess command MUST NOT include `--use-nautilus-cache` or `--cache-dir`

#### Scenario: Cache dir is ignored for non-nautilus-native modes

- GIVEN a run request is submitted with `cache_mode = "legacy"` and `cache_dir = "/some/path"`
- WHEN the request is processed
- THEN `cache_dir` MUST be silently ignored
- AND the subprocess command MUST NOT include `--cache-dir`

### Requirement: API Cache Directory Request Field

The API `RunBody` model MUST accept an optional `cache_dir` field that is only meaningful when `cache_mode` is `"nautilus_native"` and MUST be silently ignored for all other cache modes.

#### Scenario: Cache dir is provided for nautilus_native

- GIVEN a run request is submitted with `cache_mode = "nautilus_native"` and `cache_dir = "/data/nautilus_indicator_cache/btcusdt_precise"`
- WHEN the subprocess command is constructed
- THEN the command MUST include `--cache-dir /data/nautilus_indicator_cache/btcusdt_precise`

#### Scenario: Cache dir is omitted for nautilus_native

- GIVEN a run request is submitted with `cache_mode = "nautilus_native"` and no `cache_dir` field
- WHEN the subprocess command is constructed
- THEN the command MUST NOT include `--cache-dir`
- AND the CLI default (`data/nautilus_indicator_cache/btcusdt_precise`) takes effect at runtime

#### Scenario: Cache dir is provided for legacy or none mode

- GIVEN a run request is submitted with `cache_mode = "legacy"` or `cache_mode = "none"` and a `cache_dir` value
- WHEN the subprocess command is constructed
- THEN `cache_dir` MUST be silently ignored and MUST NOT appear in the command

### Requirement: API Backward Compatibility for use_indicator_cache

The API MUST preserve the existing `use_indicator_cache` boolean field for backward compatibility and MUST resolve it deterministically alongside `cache_mode`.

#### Scenario: Legacy field coerced to cache_mode=legacy

- GIVEN a run request is submitted with `use_indicator_cache = true` and `cache_mode` is omitted or `cache_mode = "none"`
- WHEN the request is processed
- THEN `cache_mode` MUST be coerced to `"legacy"`
- AND the subprocess command MUST include `--use-indicator-cache`
- AND the response MUST include a `Deprecation: true` header
- AND the response body MUST include a `warnings` array containing `"use_indicator_cache is deprecated, set cache_mode='legacy' or 'none'"`

#### Scenario: Conflicting cache selection returns 400

- GIVEN a run request is submitted with `use_indicator_cache = true` and `cache_mode = "nautilus_native"`
- WHEN the request is processed
- THEN the API MUST return HTTP 400 with a structured error explaining the conflict
- AND the run MUST NOT be launched

#### Scenario: use_indicator_cache true and cache_mode legacy is accepted

- GIVEN a run request is submitted with `use_indicator_cache = true` and `cache_mode = "legacy"`
- WHEN the request is processed
- THEN the request MUST be accepted
- AND the response MUST include a `Deprecation: true` header and a `warnings` array entry

#### Scenario: use_indicator_cache false and cache_mode explicit is accepted

- GIVEN a run request is submitted with `use_indicator_cache = false` and `cache_mode = "nautilus_native"` (with valid execution_mode)
- WHEN the request is processed
- THEN the request MUST be accepted without deprecation headers
- AND the subprocess command MUST include `--use-nautilus-cache`

### Requirement: API Validation for Nautilus-Native Cache Mode

The API MUST reject requests where `cache_mode = "nautilus_native"` is combined with an incompatible execution mode.

#### Scenario: Nautilus-native with compat_fixed_slippage is accepted

- GIVEN a run request is submitted with `cache_mode = "nautilus_native"` and `execution_mode = "compat_fixed_slippage"`
- WHEN the request is validated
- THEN the request MUST be accepted

#### Scenario: Nautilus-native with naive parities execution mode is rejected

- GIVEN a run request is submitted with `cache_mode = "nautilus_native"` and `execution_mode = "nautilus_trade_fill_fixed_slippage"`
- WHEN the request is validated
- THEN the API MUST return HTTP 400
- AND the error detail MUST identify `cache_mode = "nautilus_native"` as requiring `execution_mode = "compat_fixed_slippage"`

#### Scenario: Nautilus-native with naive execution mode is rejected

- GIVEN a run request is submitted with `cache_mode = "nautilus_native"` and `execution_mode = "nautilus_trade_fill"`
- WHEN the request is validated
- THEN the API MUST return HTTP 400

### Requirement: Run Record Cache Provenance Persistence

The API MUST persist the resolved `cache_mode` and `cache_dir` on the run record so the result endpoint can report provenance even if the original request body is unavailable.

#### Scenario: Cache mode and dir are persisted on the run record

- GIVEN a run request is submitted with `cache_mode = "nautilus_native"` and `cache_dir = "/custom/path"`
- WHEN the run record is created
- THEN the record MUST store `cache_mode = "nautilus_native"` and `cache_dir = "/custom/path"`

#### Scenario: Default cache mode is persisted

- GIVEN a run request is submitted with no `cache_mode` field
- WHEN the run record is created
- THEN the record MUST store `cache_mode = "none"` and `cache_dir = null`

#### Scenario: Legacy coerced cache mode is persisted

- GIVEN a run request is submitted with `use_indicator_cache = true` and `cache_mode` omitted
- WHEN the run record is created
- THEN the record MUST store `cache_mode = "legacy"` (the resolved value, not the original field)

### Requirement: API Cache Mode Test Coverage

The API test suite MUST cover cache mode selection, validation, backward compatibility, and provenance persistence with automated tests.

#### Scenario: Test suite covers default none mode

- GIVEN the API test suite is run
- THEN it MUST include a test that sends a request with `cache_mode` omitted and verifies no cache flag appears in the subprocess command

#### Scenario: Test suite covers nautilus_native mode

- GIVEN the API test suite is run
- THEN it MUST include a test that sends `cache_mode = "nautilus_native"` and verifies `--use-nautilus-cache` appears in the subprocess command

#### Scenario: Test suite covers nautilus_native with cache_dir

- GIVEN the API test suite is run
- THEN it MUST include a test that sends `cache_mode = "nautilus_native"` with a `cache_dir` value and verifies both `--use-nautilus-cache` and `--cache-dir` appear in the subprocess command

#### Scenario: Test suite covers legacy mode

- GIVEN the API test suite is run
- THEN it MUST include a test that sends `cache_mode = "legacy"` and verifies `--use-indicator-cache` appears and `--use-nautilus-cache` and `--cache-dir` do not

#### Scenario: Test suite covers incompatible execution mode rejection

- GIVEN the API test suite is run
- THEN it MUST include a test that sends `cache_mode = "nautilus_native"` with an incompatible execution mode and verifies HTTP 400

#### Scenario: Test suite covers use_indicator_cache shim coercion

- GIVEN the API test suite is run
- THEN it MUST include a test that sends `use_indicator_cache = true` with no explicit `cache_mode` and verifies the response includes `Deprecation` header, `warnings` array, and resolves to `cache_mode = "legacy"`

#### Scenario: Test suite covers conflicting selection rejection

- GIVEN the API test suite is run
- THEN it MUST include a test that sends `use_indicator_cache = true` and `cache_mode = "nautilus_native"` and verifies HTTP 400

#### Scenario: Test suite covers legacy duplicate confirmation

- GIVEN the API test suite is run
- THEN it MUST include a test that sends `use_indicator_cache = true` and `cache_mode = "legacy"` and verifies the request is accepted with deprecation headers

### Requirement: UI Cache Mode Selector

The Nautilus backtest panel MUST replace the single "use indicator cache" checkbox with an explicit three-option cache mode selector whose labels communicate operational semantics.

#### Scenario: Three cache mode options are presented

- GIVEN the Nautilus panel ADVANCED section is rendered
- WHEN the operator views the cache mode control
- THEN the UI MUST present exactly three options:
  - `none` → "No cache (fresh replay)"
  - `nautilus_native` → "Nautilus-native cache (SCREENING only)"
  - `legacy` → "Legacy indicator cache (bridge, deprecated)"

#### Scenario: Default selection is none

- GIVEN a fresh Nautilus panel is rendered
- WHEN the cache mode selector is initialized
- THEN it MUST default to `none`

#### Scenario: Selector is disabled during a running backtest

- GIVEN a backtest run is in flight
- WHEN the cache mode selector is rendered
- THEN the selector MUST be disabled and MUST NOT accept input

#### Scenario: Legacy checkbox is removed

- GIVEN the Nautilus panel ADVANCED section is rendered
- WHEN the operator views the cache controls
- THEN the `use indicator cache` checkbox MUST NOT appear

### Requirement: UI Cache Directory Input

The Nautilus panel MUST show a cache directory text input only when `cache_mode` is `"nautilus_native"` and MUST pre-fill it with the canonical default path.

#### Scenario: Cache dir input shown for nautilus_native

- GIVEN the cache mode selector is set to `"nautilus_native"`
- WHEN the operator views the ADVANCED section
- THEN a text input for cache directory MUST be visible
- AND the input MUST be pre-filled with `data/nautilus_indicator_cache/btcusdt_precise`

#### Scenario: Cache dir input hidden for other modes

- GIVEN the cache mode selector is set to `"none"` or `"legacy"`
- WHEN the operator views the ADVANCED section
- THEN the cache directory input MUST NOT be visible

#### Scenario: Cache dir input is disabled during a running backtest

- GIVEN a backtest run is in flight
- AND the cache mode selector is set to `"nautilus_native"`
- WHEN the operator views the cache directory input
- THEN the input MUST be disabled and MUST NOT accept input

### Requirement: UI Incompatible Combination Warning

The Nautilus panel MUST show a danger banner when the operator selects `cache_mode = "nautilus_native"` with an execution mode other than `compat_fixed_slippage`, making the incompatibility visible before the request is submitted.

#### Scenario: Danger banner shown for incompatible combination

- GIVEN the cache mode selector is set to `"nautilus_native"`
- AND the execution mode selector is set to any value other than `"compat_fixed_slippage"`
- WHEN the operator views the ADVANCED section
- THEN a danger banner MUST be visible stating that `nautilus_native` cache requires `execution_mode = "compat_fixed_slippage"`

#### Scenario: Danger banner hidden for compatible combination

- GIVEN the cache mode selector is set to `"nautilus_native"`
- AND the execution mode selector is set to `"compat_fixed_slippage"`
- WHEN the operator views the ADVANCED section
- THEN the danger banner MUST NOT be visible

#### Scenario: Danger banner hidden for non-nautilus cache modes

- GIVEN the cache mode selector is set to `"none"` or `"legacy"`
- WHEN the operator views the ADVANCED section
- THEN the danger banner related to cache mode MUST NOT be visible regardless of the execution mode

### Requirement: UI Request Body Cache Fields

The Nautilus panel MUST send `cache_mode` and `cache_dir` in the run request body instead of the legacy `use_indicator_cache` field.

#### Scenario: Request body uses cache_mode field

- GIVEN the operator submits a backtest run with `cache_mode = "nautilus_native"`
- WHEN the request body is constructed
- THEN it MUST include `cache_mode: "nautilus_native"`
- AND it MUST NOT include `use_indicator_cache`

#### Scenario: Request body includes cache_dir for nautilus_native

- GIVEN the operator submits a backtest run with `cache_mode = "nautilus_native"` and a custom cache directory
- WHEN the request body is constructed
- THEN it MUST include both `cache_mode: "nautilus_native"` and `cache_dir: "<value>"`

#### Scenario: Request body omits cache_dir for other modes

- GIVEN the operator submits a backtest run with `cache_mode = "none"` or `cache_mode = "legacy"`
- WHEN the request body is constructed
- THEN `cache_dir` MUST be omitted or null

### Requirement: UI Cache Badge Provenance Labels

The Nautilus panel result surface MUST display a cache badge that starts with the cache source name and clearly distinguishes Nautilus-native from legacy provenance.

#### Scenario: Badge shows nautilus_native provenance

- GIVEN a completed backtest result has `cache_source = "nautilus_native"` and `cache_stats` with `elapsed_s = 45.2` and `days_cached = 5` and `days_total = 5`
- WHEN the result cache badge is rendered
- THEN the badge text MUST start with "Nautilus-native"
- AND the badge text MUST include "SCREENING"
- AND the badge MUST include coverage ("5/5 days") and elapsed time ("45.2s")

#### Scenario: Badge shows legacy provenance

- GIVEN a completed backtest result has `cache_source = "legacy_indicator_bridge"` and `cache_stats` with `days_cached = 5` and `days_total = 10`
- WHEN the result cache badge is rendered
- THEN the badge text MUST start with "Legacy cache"
- AND the badge MUST include coverage ("5/10 days")

#### Scenario: Badge fallback for unknown source

- GIVEN a completed backtest result has `cache_source` that is neither `"nautilus_native"` nor `"legacy_indicator_bridge"`
- WHEN the result cache badge is rendered
- THEN the badge MUST display `"Cache: <cache_source>"` as a fallback

#### Scenario: Badge absent for fresh replay

- GIVEN a completed backtest result has `cache_source = null` and `cache_stats = null`
- WHEN the result surface is rendered
- THEN no cache badge MUST be displayed

### Requirement: UI Cache Badge Tooltip Provenance Depth

The cache badge MUST expose full provenance metadata via a tooltip so operators can audit cache source, validation, and coverage without opening log files.

#### Scenario: Tooltip shows full provenance for nautilus_native

- GIVEN a completed backtest result has `cache_source = "nautilus_native"`, `cache_stats.cache_mode = "nautilus_native"`, `cache_stats.validated_dates = ["2026-01-01", "2026-01-02"]`, `cache_stats.missing_dates = []`, and `cache_stats.elapsed_s = 12.5`
- WHEN the operator hovers over or focuses on the cache badge
- THEN a tooltip MUST display `cache_source`, `cache_mode`, `validated_dates`, `missing_dates` (if any), and `elapsed_s`

#### Scenario: Tooltip shows missing dates for legacy

- GIVEN a completed backtest result has `cache_source = "legacy_indicator_bridge"` and `cache_stats.missing_dates = ["2026-01-03"]`
- WHEN the operator hovers over or focuses on the cache badge
- THEN the tooltip MUST display `missing_dates`

#### Scenario: Tooltip degrades gracefully for missing fields

- GIVEN a completed backtest result has `cache_stats` with some fields absent
- WHEN the tooltip is rendered
- THEN absent fields MUST be shown as `"N/A"` or omitted without breaking the tooltip layout

### Requirement: UI SCREENING Warning With Provenance

The SCREENING warning banner MUST distinguish Nautilus-native from legacy provenance and MUST preserve the core message that cache results require fresh replay validation.

#### Scenario: Nautilus-native SCREENING warning

- GIVEN a completed backtest result has `result_class = "SCREENING"` and `cache_source = "nautilus_native"`
- WHEN the SCREENING banner is rendered
- THEN the banner text MUST include "Nautilus-native"
- AND the banner text MUST instruct the operator to validate with fresh Nautilus replay before claiming edge

#### Scenario: Legacy bridge SCREENING warning

- GIVEN a completed backtest result has `result_class = "SCREENING"` and `cache_source = "legacy_indicator_bridge"`
- WHEN the SCREENING banner is rendered
- THEN the banner text MUST include "Legacy cache" or "legacy bridge"
- AND the banner text MUST indicate that the legacy bridge uses lenient validation
- AND the banner text MUST instruct the operator to validate with fresh Nautilus replay before claiming edge

#### Scenario: Fallback SCREENING warning with unknown provenance

- GIVEN a completed backtest result has `result_class = "SCREENING"` and `cache_source` is neither `"nautilus_native"` nor `"legacy_indicator_bridge"`
- WHEN the SCREENING banner is rendered
- THEN the banner MUST display a generic SCREENING warning instructing validation with fresh replay

### Requirement: Preservation of SCREENING Semantics for All Cache Modes

The UI and API MUST preserve the invariant that any result produced from cache (nautilus_native or legacy) is classified as `SCREENING` and MUST NOT present cache screening results as validation-grade.

#### Scenario: Nautilus-native cache result is SCREENING

- GIVEN a backtest run uses `cache_mode = "nautilus_native"` and completes successfully
- WHEN the result is displayed in the UI
- THEN `result_class` MUST be `"SCREENING"`
- AND the SCREENING banner MUST be visible

#### Scenario: Legacy cache result is SCREENING

- GIVEN a backtest run uses `cache_mode = "legacy"` and completes successfully
- WHEN the result is displayed in the UI
- THEN `result_class` MUST be `"SCREENING"`
- AND the SCREENING banner MUST be visible

#### Scenario: Fresh replay result is not forced to SCREENING

- GIVEN a backtest run uses `cache_mode = "none"` with `execution_mode = "compat_fixed_slippage"` and completes successfully
- WHEN the result is displayed in the UI
- THEN `result_class` MAY be `"VALIDATED"` (as determined by the backend, not forced to `"SCREENING"`)

### Requirement: No Forbidden Engine or Fidelity Changes

This change MUST NOT modify cache storage, cache evaluation, indicator math, fill model, order semantics, strategy rule logic, paper/live execution behavior, L2/depth behavior, or any file under `backend/`.

#### Scenario: Cache contract implementations are untouched

- GIVEN the files `backend_nautilus/backtest/cache.py`, `nautilus_cache.py`, `nautilus_cache_evaluator.py`, `legacy_cache_bridge.py`, and `bar_snapshot_actor.py`
- WHEN Slice B is implemented
- THEN none of those files MUST be modified

#### Scenario: CLI scripts are untouched

- GIVEN the files `scripts/run_backtest_nautilus.py` and `scripts/build_cache_nautilus.py`
- WHEN Slice B is implemented
- THEN none of those files MUST be modified

#### Scenario: Legacy backend is untouched

- GIVEN any file under `backend/`
- WHEN Slice B is implemented
- THEN no file under `backend/` MUST be modified

#### Scenario: Fresh replay fidelity is unchanged

- GIVEN a fresh Nautilus replay is run without cache
- WHEN the same replay is run before and after Slice B implementation
- THEN trading decisions, fills, equity curve, and all indicator values MUST be bit-identical