# Delta for Actor Planner Parity

## MODIFIED Requirements

### Requirement: Matrix Coverage

The parity matrix SHALL cover at minimum three strategies with distinct actor dependency profiles: `05152026_diagnostic_vwap_tap_fidelity` (VWAP/general), a trapped/squeeze strategy, a VPOC breakout strategy, and `05142026_test_generator_manual_vah_position_only` (VAH).

Strategies requiring unported actors (depth L2 only — `liq_*` is now ported) MUST be quarantined with a non-empty recorded reason string. Quarantined strategies MUST NOT produce test cells.

(Previously: `liq_*` strategies were quarantined alongside depth L2; now `liq_*` is unblocked since LiquidationActor is ported.)

#### Scenario: Distinct actor profiles covered

- GIVEN the matrix configuration lists all non-quarantined strategies
- WHEN the test collects cells
- THEN at least three strategies with distinct actor dependency sets are present

#### Scenario: Quarantined strategy excluded with reason

- GIVEN a strategy that depends on an unported depth L2 actor
- WHEN the matrix is constructed
- THEN that strategy appears in a quarantine registry with a non-empty reason string; zero test cells are generated for it

#### Scenario: liq_* strategy no longer quarantined

- GIVEN a strategy that references `liq_*` indicators and LiquidationActor is ported with passing parity test
- WHEN the matrix is constructed
- THEN the strategy is NOT in the quarantine registry; test cells ARE generated for it; the strategy participates in parity validation

## ADDED Requirements

### Requirement: Quarantine Registry Update for liq_* Unblock

The quarantine registry SHALL remove all `liq_*` prefix entries once LiquidationActor parity test passes. The `validation_status` logic in the actor planner SHALL treat `liq_*` indicators as ported and available. Strategies previously quarantined solely due to `liq_*` dependencies SHALL transition to `VALIDATED` status (or `WARNING` only if they also reference other unported actors).

#### Scenario: liq_* removed from quarantine registry

- GIVEN LiquidationActor parity test passes
- WHEN the quarantine registry is queried for `liq_*` prefix
- THEN `liq_*` is NOT in the quarantine list; the registry returns no quarantine reason for `liq_*` indicators

#### Scenario: Strategy with only liq_* dependencies becomes VALIDATED

- GIVEN a strategy whose only unported dependency was `liq_*` (no depth L2 references)
- WHEN `validation_status` is computed after LiquidationActor port
- THEN `validation_status` is `"VALIDATED"`; the strategy is eligible for dep-plan execution

#### Scenario: Strategy with liq_* AND depth L2 remains WARNING

- GIVEN a strategy referencing both `liq_*` and depth L2 indicators
- WHEN `validation_status` is computed after LiquidationActor port
- THEN `validation_status` is `"WARNING"` with reason citing depth L2 (not `liq_*`); full plan fallback applies

### Requirement: Deferral Documentation

The actor-planner-parity spec SHALL document that semantics redesign for sweep, trapped, absorption, and imbalance indicators is explicitly deferred to `canonical-orderflow-semantics-redesign`. Current definitions are canonical (parity-proven). This deferral is recorded in `docs/ORDERFLOW_COVERAGE_MATRIX.md` and does not affect quarantine or validation logic.

#### Scenario: Deferral documented in coverage matrix

- GIVEN the completed `docs/ORDERFLOW_COVERAGE_MATRIX.md`
- WHEN sweep/trapped/absorption/imbalance entries are inspected
- THEN each entry references `canonical-orderflow-semantics-redesign` as a future follow-up; current definitions are marked CANONICAL
