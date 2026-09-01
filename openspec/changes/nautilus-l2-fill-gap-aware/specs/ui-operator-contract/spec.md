# Delta for UI Operator Contract

## MODIFIED Requirements

### Requirement: Execution Mode Selector Default Is Native

The selector SHALL default to `nautilus_trade_fill`; compat SHALL be labeled fallback/baseline. `nautilus_l2_fill` SHALL be visible as an explicitly experimental, backtest-only option and submission MUST require a manifest reference and reject every non-backtest scope.
(Previously: L2 was listed but hard-rejected at submission.)

#### Scenario: Fresh panel default
- GIVEN a fresh panel
- WHEN controls initialize
- THEN `nautilus_trade_fill` is selected.

#### Scenario: Compat option remains labeled
- GIVEN the selector options are rendered
- WHEN compat is shown
- THEN it is labeled fallback/baseline.

#### Scenario: L2 operator opt-in
- GIVEN the operator selects L2
- WHEN a backtest request includes a valid manifest
- THEN submission is allowed and the result is visibly `EXPERIMENTAL`.

#### Scenario: Scope guard
- GIVEN L2 is selected for live, paper, testnet, cache, WFO, or campaign
- WHEN submitted
- THEN the UI/API shows an explicit rejection and does not downgrade.

### Requirement: Native Experimental Banner Removed

The obsolete native-trade-fill checkbox/banner SHALL remain removed. L2 selection/results SHALL instead show a dedicated backtest-only experimental warning and no-promotion statement.
(Previously: all native experimental messaging was removed without an L2-specific contract.)

#### Scenario: L2 warning is visible
- GIVEN L2 mode or an L2 result
- WHEN the panel renders
- THEN it shows scope, experimental status, and no-promotion warning.

#### Scenario: Trade-fill default stays quiet
- GIVEN default trade-fill mode
- WHEN the panel renders
- THEN no obsolete danger banner appears.

## ADDED Requirements

### Requirement: L2 Provenance And Gap Status

The results panel MUST expose backend-provided manifest provenance, clean segment duration, gap/reseed counts, excluded segments, fills, and censored exposure without inventing values.

#### Scenario: Missing metadata is honest
- GIVEN an L2 response omits a field
- WHEN the panel renders
- THEN it displays unavailable rather than zero or a stronger claim.
