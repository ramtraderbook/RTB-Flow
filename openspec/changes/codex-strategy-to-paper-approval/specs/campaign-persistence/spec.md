# Delta for Campaign Persistence

## ADDED Requirements

### Requirement: Approval Lineage Is Durable And Content-Bound

Persistence MUST append Generator operation, candidate, YAML, SCREENING ledger, selector/version, Fresh window, economics, instrument rules, replay generation, Fresh receipt, and Campaign approval hashes. Same-binding retries MUST be idempotent; conflicting bindings MUST fail closed across restart.

#### Scenario: Restart recovers one binding
- GIVEN a persisted approval operation
- WHEN a new process resumes it
- THEN it loads the exact lineage and refuses conflicting hashes

### Requirement: Daily Fresh Checkpoints Are Observational

Each completed replay day MUST append a checkpoint bound to operation, sealed window, replay-generation identifier, covered interval, and progress evidence. A checkpoint MUST NOT contain resumable engine state, authorize skipping earlier data, or contribute to a validation verdict.

#### Scenario: Partial progress grants no acceptance
- GIVEN checkpoints for only part of the sealed window
- WHEN validation is evaluated
- THEN the candidate remains unvalidated and no partial metric is trusted

### Requirement: Recovery Replays The Complete Sealed Window

After interruption, recovery MUST retain the interrupted generation and its checkpoints, allocate a new generation in the same lineage, and replay the identical sealed window from its beginning. Only one complete generation MAY supply the accepted Fresh receipt.

#### Scenario: Interrupted generation is superseded safely
- GIVEN generation one stopped after a daily checkpoint
- WHEN recovery starts generation two
- THEN generation two begins at the sealed start and generation one's partial state is not restored

#### Scenario: Window mutation is refused
- GIVEN an interrupted lineage with a sealed window
- WHEN recovery is requested with different dates
- THEN recovery fails closed instead of creating comparable evidence

### Requirement: Evidence Purpose Survives Persistence

Every persisted Fresh and Campaign receipt MUST distinguish bounded executability/fidelity evidence from full-IS statistical or performance evidence. Approval history MUST remain append-only and MUST record zero downstream launch calls.

#### Scenario: Bounded receipt cannot masquerade as full IS
- GIVEN a seven-day Fresh receipt
- WHEN Campaign evidence is read after restart
- THEN its bounded purpose remains explicit and cannot satisfy a full-IS performance slot
