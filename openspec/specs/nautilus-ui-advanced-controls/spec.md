# nautilus-ui-advanced-controls Specification

## Purpose
TBD - created by archiving change nautilus-backtester-ui-advanced-controls. Update Purpose after archive.
## Requirements
### Requirement: RunBody Advanced Fields

RunBody SHALL default `execution_mode` to `nautilus_trade_fill`, `planner_mode` to `warn`, `max_ticks` to `None`, and `use_indicator_cache` to `false`. It SHALL retain those controls, SHALL NOT expose `allow_native_experimental`, and MUST accept an explicit read-only L2 manifest reference only for backtest requests; absent or implicit roots are invalid.
(Previously: compat was default and native modes depended on `allow_native_experimental`.)

#### Scenario: Omitted execution mode
- GIVEN a run request omits advanced fields
- WHEN validated
- THEN trade-fill, planner warn, no max-ticks, and cache false are selected; removed opt-in fields cannot alter them.

#### Scenario: max_ticks remains explicit
- GIVEN max_ticks is omitted or set to a positive value
- WHEN the subprocess is built
- THEN its argument remains omitted or explicitly forwarded.

#### Scenario: L2 manifest is explicit
- GIVEN an L2 request has a manifest reference
- WHEN validated
- THEN only declared project-owned roots are eligible; no discovery/copy occurs.
### Requirement: Native Execution Gate

The API MUST allow `nautilus_l2_fill` only for explicit backtest scope with a valid manifest. Compat remains valid without any native opt-in. It MUST reject L2 for live/paper/testnet/cache/WFO/campaign/promotion and MUST NOT downgrade to another mode.
(Previously: every native mode required `allow_native_experimental` and L2 was rejected.)

#### Scenario: L2 backtest accepted
- GIVEN L2 and a valid manifest are submitted for backtest
- WHEN validation runs
- THEN the request is accepted as experimental.

#### Scenario: Disallowed scope rejected
- GIVEN L2 is requested outside backtest
- WHEN validation runs
- THEN HTTP 400 (or equivalent) explains the scope restriction.
### Requirement: Enum Validation

`execution_mode` MUST be one of the three supported values and `planner_mode` MUST remain `strict`, `warn`, or `compat`; invalid values remain HTTP 400. L2 scope and manifest validation SHALL happen before process launch.
(Previously: enum validation admitted a value that was unconditionally rejected later.)

#### Scenario: Invalid mode
- GIVEN an unknown execution mode
- WHEN validated
- THEN the request is rejected.

#### Scenario: Invalid max_ticks
- GIVEN max_ticks is zero or negative
- WHEN validated
- THEN the request is rejected.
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

A dedicated red warning MUST render for L2 results stating backtest-only, EXPERIMENTAL, conservative modeling, and no promotion. Trade-fill's obsolete global experimental banner remains absent; actor-plan warnings remain visible.
(Previously: every non-compat mode used one parity warning.)

#### Scenario: L2 banner
- GIVEN an L2 result
- WHEN results render
- THEN the dedicated scope and no-promotion warning is visible.

#### Scenario: Actor warning remains
- GIVEN an actor-plan warning in any result
- WHEN results render
- THEN the warning text remains visible.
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

