# Generator Screening Milestone Specification

## Purpose

NL-to-`VALIDATED` boundary.

## Requirements

### Requirement: Server-Owned Intent Admission

The server MUST derive controls, seal `StrategyIntent`, and atomically persist request, intent, identities, and hashes before dispatch. Clients and models MUST NOT author safety-critical controls.

#### Scenario: Normal client admission
- GIVEN valid natural language and controls
- WHEN any client requests admission
- THEN exact input and authoritative intent are atomic before dispatch

#### Scenario: Invalid admission
- GIVEN invalid required controls
- WHEN admission occurs
- THEN no partial run or intent is persisted

### Requirement: Multiple Semantically Valid YAML Candidates

An admitted run MUST persist at least two distinct YAMLs and validate each structurally and semantically before SCREENING. Invalid or duplicate candidates MUST NOT count.

#### Scenario: Candidate generation
- GIVEN an admitted run
- WHEN generation completes
- THEN multiple valid YAMLs and evidence are durable

#### Scenario: Generation exhaustion
- GIVEN insufficient valid distinct YAMLs
- WHEN attempts exhaust
- THEN the run terminates before SCREENING

### Requirement: SCREENING-Only Generation Boundary

Generation and Cribado MUST produce immutable `SCREENING` evidence only and MUST NOT represent it as validation.

#### Scenario: Screening completion
- GIVEN valid YAML
- WHEN Cribado completes
- THEN its result remains `SCREENING`

### Requirement: Durable Deterministic Shortlist

The server MUST persist an immutable shortlist using only signal evidence, cleanliness, coverage, diversity, and stable identity. Eligibility and order MUST NOT read financial estimates.

#### Scenario: Repeatable ranking
- GIVEN identical SCREENING evidence
- WHEN ranking repeats or resumes
- THEN membership and order are byte-equivalent

#### Scenario: No eligible evidence
- GIVEN no eligible candidate
- WHEN ranking completes
- THEN an empty shortlist persists and validation exhausts

### Requirement: Sequential Restart-Safe Fresh Validation

The coordinator MUST attempt one candidate at a time and record dispatch and outcome durably. Restart MUST reconcile without duplicate advancement.

#### Scenario: Restart during validation
- GIVEN an unresolved durable attempt
- WHEN the server restarts
- THEN it reconciles it before another starts

### Requirement: Exact Fresh Evidence Binding

An independent verifier MUST accept fresh no-cache native evidence only when identity, YAML fingerprint, window, normalized economics, fee, slippage, execution mode, planner, and fidelity evidence match exactly.

#### Scenario: Exact receipt
- GIVEN all bindings match a `VALIDATED` result
- WHEN verification runs
- THEN an accepted receipt is appended

#### Scenario: Mismatched receipt
- GIVEN any mismatch or missing evidence
- WHEN verification runs
- THEN the candidate remains unvalidated

### Requirement: Durable Candidate Outcome

The first accepted receipt MUST create a separate durable `VALIDATED` candidate and terminate. Failure MUST retain its receipt and advance; exhaustion MUST become `COMPLETED_NO_VALIDATED_CANDIDATE`, preserving SCREENING evidence.

#### Scenario: First validation succeeds
- GIVEN an accepted receipt
- WHEN committed
- THEN exactly that candidate becomes `VALIDATED` and processing stops

#### Scenario: Shortlist exhausts
- GIVEN all candidates failed or were rejected
- WHEN the last outcome commits
- THEN the run ends `COMPLETED_NO_VALIDATED_CANDIDATE`

### Requirement: Downstream Transition Guardrail

The coordinator MUST reject Save, Campaign, Paper, Testnet, Mainnet, or equivalent transitions in every state.

#### Scenario: Forbidden transition
- GIVEN any state
- WHEN a forbidden transition is requested
- THEN it is rejected and audited without side effects

### Requirement: Productive Evidence Classification

Verification MUST label mocks, fixtures, synthetic data, and injected accessors. Productive acceptance MUST exercise real callers, persistence, verification, and cache/aggTrades without wall-clock decisions.

#### Scenario: Seam-only proof
- GIVEN seam-only assertions
- WHEN evidence is reported
- THEN productive verification remains false

#### Scenario: Real vertical proof
- GIVEN productive dependencies and real data
- WHEN the lifecycle smoke completes
- THEN producer, persistence, verifier, and observation are distinguished
