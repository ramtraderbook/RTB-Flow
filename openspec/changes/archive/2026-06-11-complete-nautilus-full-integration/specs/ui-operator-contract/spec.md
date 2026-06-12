# Delta for UI Operator Contract

## Purpose

Operator-facing defaults, labels, and warnings in the Nautilus backtest panel MUST reflect that `nautilus_trade_fill` is the canonical execution mode, `compat_fixed_slippage` is an explicit fallback, and cache results are SCREENING-grade regardless of execution mode.

## MODIFIED Requirements

### Requirement: Execution Mode Selector Default Is Native

The NautilusPanel execution mode selector MUST default to `nautilus_trade_fill`. The `compat_fixed_slippage` option MUST remain available but labeled as a fallback/baseline mode. `nautilus_l2_fill` MUST remain listed but hard-rejected at submission time.

(Previously: selector defaulted to `compat_fixed_slippage`; `nautilus_trade_fill` carried an "experimental" warning banner.)

#### Scenario: Fresh panel defaults to nautilus_trade_fill

- GIVEN a fresh NautilusPanel is rendered
- WHEN the execution mode selector is initialized
- THEN the selected value is `nautilus_trade_fill`; no experimental warning is shown for this default

#### Scenario: Compat mode labeled as fallback

- GIVEN the execution mode selector dropdown is rendered
- WHEN the operator views the options
- THEN `compat_fixed_slippage` is labeled "compat_fixed_slippage (fallback)" or with equivalent fallback indication

#### Scenario: L2 fill mode rejected at submission

- GIVEN the operator selects `nautilus_l2_fill`
- WHEN the run request is submitted
- THEN the API returns HTTP 400 or the CLI hard-rejects with "execution mode not supported for backtesting"

### Requirement: Native Experimental Banner Removed

The `allow native experimental` checkbox and the "Experimental — native execution is not parity-approved" danger banner MUST be removed from the NautilusPanel. These UI elements are no longer needed because `nautilus_trade_fill` is the default and its trustworthiness is conveyed via the `result_class` badge and gate status.

(Previously: `allowNativeExperimental` state variable, checkbox, and danger banner were rendered when `executionMode !== 'compat_fixed_slippage'`.)

#### Scenario: Experimental checkbox absent

- GIVEN the NautilusPanel ADVANCED section is rendered
- WHEN the operator views the controls
- THEN the `allow native experimental` checkbox MUST NOT appear

#### Scenario: Native experimental danger banner absent

- GIVEN a `nautilus_trade_fill` execution mode is selected
- WHEN the operator views the ADVANCED section
- THEN no banner stating "Experimental — native execution is not parity-approved" or equivalent is shown; result trustworthiness is conveyed via `result_class` badge (VALIDATED/EXPERIMENTAL/BLOCKED)

### Requirement: Result Execution Mode Badge Reflects Default Correctly

The `execution_mode` badge in the results section MUST show the actual execution mode used. When `resultExecutionMode` is `nautilus_trade_fill`, the badge MUST render as `ok` style (green), not `danger` style (red). When `resultExecutionMode` is `compat_fixed_slippage`, the badge MUST render with a neutral or informational style indicating fallback.

(Previously: `resultExecutionMode !== 'compat_fixed_slippage'` rendered a `danger` style badge and an additional experimental warning banner.)

#### Scenario: Native execution mode shows green badge

- GIVEN a completed result with `execution_mode = "nautilus_trade_fill"` and `result_class = "VALIDATED"`
- WHEN the result section is rendered
- THEN the execution mode badge uses the `ok` (green) style; no experimental warning banner appears below it

#### Scenario: Compat execution mode shows fallback badge

- GIVEN a completed result with `execution_mode = "compat_fixed_slippage"`
- WHEN the result section is rendered
- THEN the execution mode badge uses a neutral/informational style (not green/danger) and includes a fallback label

### Requirement: SCREENING Banner Preserved and Cache-Agnostic

The SCREENING warning banner MUST continue to appear for `result_class = "SCREENING"` results regardless of execution mode. The banner MUST instruct the operator to validate candidates with fresh replay before claiming edge. This requirement explicitly preserves the existing SCREENING semantics in the new native-default context.

(Previously: SCREENING banner existed for cache results. No change in behavior, but the contract is restated because the default mode change could imply that native+cache should be VALIDATED — it MUST NOT.)

#### Scenario: Native mode + cache shows SCREENING banner

- GIVEN a result with `execution_mode = "nautilus_trade_fill"` and `result_class = "SCREENING"` and `cache_source = "nautilus_native"`
- WHEN the result section is rendered
- THEN the SCREENING warning banner appears with text instructing validation via fresh replay

#### Scenario: Compat mode + cache shows SCREENING banner

- GIVEN a result with `execution_mode = "compat_fixed_slippage"` and `result_class = "SCREENING"` and `cache_source = "legacy_indicator_bridge"`
- WHEN the result section is rendered
- THEN the SCREENING warning banner appears

### Requirement: Parity Gate Banner Updated

The static parity gate warning at the bottom of the ADVANCED section MUST be updated from "3-day parity gate is manual/CI" to reflect that the parity gate is now part of the automated CI gate suite (B1 deliverable). The warning text MUST indicate that gate status determines `result_class`.

(Previously: `<div style={S.banner('warn')}>⚠ 3-day parity gate is manual/CI. See docs/NAUTILUS_BACKTESTER_USAGE.md.</div>`.)

#### Scenario: Parity gate banner references CI gate suite

- GIVEN the ADVANCED section is rendered
- WHEN the operator views the section
- THEN the banner text references the CI parity gate suite and links result classification to gate status; the text does NOT say parity is "manual"