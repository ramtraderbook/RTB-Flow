# Delta for Reporting Honesty

## ADDED Requirements

### Requirement: L2 Sensitivity-Only Reporting

L2 output MUST be `EXPERIMENTAL` and sensitivity-only. `metrics.json` MUST preserve existing API/UI summary fields and contain the exact normalized object under `l2_experimental_audit`; top-level execution/classification fields MUST agree. Its atomically persisted bytes are authoritative for API and verifier. Audit MUST enumerate producer authority/receipt, both source classes/hashes, strategy/config, durations, gaps/reseeds, exclusions, fills, contained trades, and censorship; state the 1 Hz `$100` archive is not fill input; and reject promotion/paper/testnet/live use.

#### Scenario: Complete audit report
- GIVEN an eligible L2 replay
- WHEN metrics are persisted
- THEN all provenance, segment, gap, reseed, fill, exclusion, and censor counts are present in deterministic bytes or persistence fails without a partial result.

#### Scenario: Nested envelope remains UI-compatible
- GIVEN an L2 replay completes
- WHEN canonical metrics are loaded by API/UI
- THEN existing summaries remain and `l2_experimental_audit` equals the normalized audit; a naked-audit file is rejected.

#### Scenario: Cross-segment exposure is censored
- GIVEN an order or position crosses a gap/boundary
- WHEN reporting completes
- THEN it is counted as censored and no synthetic close or cross-segment PnL is reported.

#### Scenario: Short segment is excluded honestly
- GIVEN a segment fails declared warmup plus bounded margin
- WHEN eligibility is evaluated
- THEN it is excluded with its measured duration and reason.

#### Scenario: Promotion is refused
- GIVEN any L2 result, even with passing gates
- WHEN a promotion/paper/live request is attempted
- THEN it is rejected with the experimental no-promotion reason.

### Requirement: Existing Reporting Compatibility

Compat and native trade-fill reporting MUST retain their existing result classes, metrics, and no-fallback semantics.

#### Scenario: Compat regression
- GIVEN a compat run
- WHEN metrics are written
- THEN its established compatibility class and label remain unchanged.
