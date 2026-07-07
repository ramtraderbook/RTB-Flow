# Nautilus UI Advanced Controls Specification

## Purpose

Expose Nautilus backtester CLI-level flags through the existing UI and API with progressive disclosure, safety gates, and result metadata surfacing. Default behavior MUST remain unchanged — compat mode, warn planner, no cache, no tick limit.

## ADDED Requirements

### Requirement: RunBody Advanced Fields

The system SHALL extend RunBody with five optional fields: `execution_mode` (default `compat_fixed_slippage`), `planner_mode` (default `warn`), `max_ticks` (default `None`), `use_indicator_cache` (default `false`), `allow_native_experimental` (default `false`). Defaults MUST preserve current compatibility-mode behavior exactly.

#### Scenario: Omitting all advanced fields

- GIVEN a POST /run request with no advanced fields
- WHEN the server processes it
- THEN execution_mode is `compat_fixed_slippage`, planner_mode is `warn`, max_ticks is None, use_indicator_cache is false, allow_native_experimental is false; behavior is identical to current UI

#### Scenario: max_ticks omitted vs provided

- GIVEN a POST /run request
- WHEN max_ticks is omitted
- THEN the subprocess argv MUST NOT contain `--max-ticks`
- WHEN max_ticks is provided as 500
- THEN argv MUST contain `--max-ticks 500`

### Requirement: Native Execution Gate

The system MUST reject any request where `execution_mode` is `nautilus_trade_fill` or `nautilus_l2_fill` and `allow_native_experimental` is `false`, returning HTTP 400 with a message containing `allow_native_experimental`. The API SHALL NOT silently downgrade to compat mode.

#### Scenario: Native mode without explicit opt-in

- GIVEN a POST with `execution_mode: "nautilus_trade_fill"` and `allow_native_experimental: false`
- WHEN the server validates
- THEN response is HTTP 400 with body containing `allow_native_experimental`

#### Scenario: Compat mode without opt-in flag

- GIVEN a POST with `execution_mode: "compat_fixed_slippage"` and `allow_native_experimental: false`
- WHEN the server validates
- THEN response is HTTP 200; compat mode does not require the flag

### Requirement: Enum Validation

`execution_mode` MUST be one of `compat_fixed_slippage`, `nautilus_trade_fill`, `nautilus_l2_fill`. `planner_mode` MUST be one of `strict`, `warn`, `compat`. `max_ticks`, when provided, MUST be >= 1. Invalid values SHALL return HTTP 400.

#### Scenario: Invalid execution_mode or planner_mode

- GIVEN a POST with `execution_mode: "ultra_mode"`
- WHEN the server validates
- THEN response is HTTP 400

#### Scenario: max_ticks below minimum

- GIVEN a POST with `max_ticks: 0` or `max_ticks: -5`
- WHEN the server validates
- THEN response is HTTP 400

### Requirement: Result Metadata Passthrough

GET `/runs/{id}/result` SHALL include top-level convenience fields `execution_mode`, `validation_status`, `actor_plan`, and `cache_stats` extracted from the run's metrics when present. The `metrics` object MUST remain unchanged for backward compatibility.

#### Scenario: Metadata available in result

- GIVEN a completed run whose metrics.json contains `validation_status`, `actor_plan`, and `cache_stats`
- WHEN GET /runs/{id}/result is called
- THEN response includes these four fields at top level alongside `trades`, `metrics`, `equity_curve`, `report_text`

#### Scenario: Metadata absent from metrics

- GIVEN a completed run whose metrics.json lacks these fields
- WHEN GET /runs/{id}/result is called
- THEN the convenience fields are omitted or `null`; no error is raised

### Requirement: Progressive Disclosure UI

NautilusPanel MUST render an "Advanced" section collapsed by default via `<details>`. All controls SHALL default to compat-mode values. The section contains: `<select>` for execution_mode (3 options), `<select>` for planner_mode (3 options), `<input type="number">` for max_ticks, checkbox for use_indicator_cache, checkbox for allow_native_experimental (disabled unless execution_mode is native). State is local `useState` only — no Zustand.

#### Scenario: Advanced section collapsed by default

- GIVEN NautilusPanel renders
- WHEN no user interaction has occurred
- THEN the Advanced section is collapsed; no advanced controls are visible

#### Scenario: allow_native_experimental checkbox gated by mode

- GIVEN the Advanced section is open and execution_mode is `compat_fixed_slippage`
- THEN allow_native_experimental checkbox is disabled or hidden
- WHEN execution_mode changes to `nautilus_trade_fill`
- THEN allow_native_experimental checkbox becomes enabled

### Requirement: Experimental and Warning Banners

A red experimental banner MUST render in the results panel when `execution_mode` is not `compat_fixed_slippage`. A yellow warning banner MUST render when result contains `actor_plan.warning`. Messages SHALL be visible and distinct from normal results.

#### Scenario: Native execution banner visible

- GIVEN a completed run with `execution_mode: "nautilus_trade_fill"`
- WHEN results are displayed
- THEN a red banner states the mode is experimental and not parity-approved

#### Scenario: Actor plan warning visible

- GIVEN a completed run with `actor_plan.warning: "experimental minimal actor plan"`
- WHEN results are displayed
- THEN a yellow banner displays the warning text verbatim

### Requirement: Cache Stats Badge

When `cache_stats` is present in results, the UI SHALL display a badge in the results panel: `"Cache: {days_cached}/{total} days"` for indicator-cache mode, or `"Cache: nautilus_native ({elapsed}s)"` for native cache mode. If no cache stats exist, no badge renders.

#### Scenario: Cache stats displayed for compat mode

- GIVEN result contains `cache_stats: {"days_cached": 45, "days_total": 60}`
- WHEN results panel renders
- THEN badge shows `"Cache: 45/60 days"`

#### Scenario: Cache stats absent

- GIVEN result has no `cache_stats` field
- WHEN results panel renders
- THEN no cache badge is displayed

### Requirement: Heavy Gate Policy

The 3-day parity and cache verification gates MUST NOT block normal UI backtest runs. They MUST be presented as static informational text with a docs reference inside the Advanced section, not as blocking UI actions or buttons.

#### Scenario: Parity gate is informational only

- GIVEN the Advanced section is open
- THEN static text reads that parity verification is a manual/CI step with a docs reference; no button, link to a run, or blocking action exists
