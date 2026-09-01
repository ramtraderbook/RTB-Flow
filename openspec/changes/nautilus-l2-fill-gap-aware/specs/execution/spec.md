# Delta for Execution

## MODIFIED Requirements

### Requirement: Execution Mode Configuration

The system SHALL expose `compat_fixed_slippage`, `nautilus_trade_fill`, and `nautilus_l2_fill`; default SHALL remain `nautilus_trade_fill`. `nautilus_l2_fill` SHALL be accepted only for explicit backtest requests with an approved raw-L2 manifest, and SHALL always produce `EXPERIMENTAL` output. It MUST be rejected for cache, WFO, campaign, promotion, paper, testnet, and live scopes. The removed `--allow-native-experimental` flag and API field MUST remain unavailable.
(Previously: `nautilus_l2_fill` was hard-rejected for every scope.)

#### Scenario: Default native mode
- GIVEN no execution mode is supplied
- WHEN a backtest initializes
- THEN `nautilus_trade_fill` runs through native fills.

#### Scenario: Compat fallback remains selectable
- GIVEN `--execution-mode compat_fixed_slippage`
- WHEN a run starts
- THEN the legacy simulator runs and reports its compatibility class/label.

#### Scenario: Explicit L2 backtest opt-in
- GIVEN `nautilus_l2_fill` and a valid manifest are supplied for backtest
- WHEN initialization completes
- THEN native L2 replay runs and result class is `EXPERIMENTAL`.

#### Scenario: L2 is rejected outside backtest
- GIVEN L2 mode is requested for cache, live, paper, testnet, WFO, campaign, or promotion
- WHEN scope validation runs
- THEN the request fails explicitly without fallback.

#### Scenario: Removed opt-in controls stay absent
- GIVEN either `--allow-native-experimental` or its API field
- WHEN input is parsed
- THEN it is unknown/ignored per version policy and cannot authorize execution.

### Requirement: Experimental Mode Guardrails

Gate failures continue to block `nautilus_trade_fill`; untested gates yield `EXPERIMENTAL`; compat remains a baseline. L2 is independently classified `EXPERIMENTAL` regardless of gate state and is never promotion evidence. Gate and L2 metadata MUST be retained in metrics.
(Previously: L2 was grouped with unsupported modes and always hard-rejected.)

#### Scenario: Native gate outcomes
- GIVEN trade-fill mode with all gates passed, failed, or untested
- WHEN results classify
- THEN outcomes are respectively `VALIDATED`, blocked, or `EXPERIMENTAL`.

#### Scenario: Native gate metadata
- GIVEN a trade-fill run completes with passed or untested gates
- WHEN metrics are written
- THEN actual gate status and metadata are retained.

#### Scenario: L2 never validates
- GIVEN an eligible L2 replay and any gate state
- WHEN metrics are written
- THEN `result_class` is `EXPERIMENTAL` and promotion is denied.

#### Scenario: Compat remains independent
- GIVEN compat mode with any gate state
- WHEN metrics are written
- THEN its existing compatibility classification remains unchanged.

#### Scenario: Compat gate bypass
- GIVEN compat mode and failed or missing native gates
- WHEN the run starts
- THEN compat follows its established baseline path without native gate blocking.

#### Scenario: Untested native gates
- GIVEN gate evidence is missing, skipped, unreadable, or legacy-format
- WHEN trade-fill mode runs
- THEN it proceeds as `EXPERIMENTAL` and records `untested`.

#### Scenario: L2 metadata is auditable
- GIVEN an L2 run completes
- WHEN metrics are written
- THEN gate state, manifest identity, segments, gaps, reseeds, and censored exposure are present.

#### Scenario: Minimal actor warning remains
- GIVEN the VAH minimal actor plan is used
- WHEN results are output
- THEN its existing experimental warning remains visible.

## ADDED Requirements

### Requirement: No Silent Fallback Across Modes

A failed or unavailable producer-native L2 bundle, auxiliary binding, loaded strategy YAML, native matcher, or segment MUST produce an explicit blocked/error outcome before engine construction; fixture-only or reduced strategy shapes are invalid. The system MUST NOT switch to trade-fill or compat execution.

#### Scenario: L2 input failure
- GIVEN an unreadable or invalid manifest
- WHEN replay starts
- THEN it stops with a diagnostic and performs zero fallback fills.
