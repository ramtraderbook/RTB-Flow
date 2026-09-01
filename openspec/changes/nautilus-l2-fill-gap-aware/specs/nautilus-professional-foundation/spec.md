# Delta for Nautilus Professional Foundation

## MODIFIED Requirements

### Requirement: Truthful Nautilus Migration Status

Documentation MUST distinguish `nautilus_l2_fill` as implemented only in the explicit backtest replay lane, always `EXPERIMENTAL`, and not promotion evidence. It MUST identify raw-L2 discontinuities, segment exclusions, and the still-supported trade-fill and compat lanes.
(Previously: documentation said L2 was blocked until modeling existed.)

#### Scenario: Status matrix is current
- GIVEN a reader opens migration documentation
- WHEN status is inspected
- THEN L2 is marked backtest-only/EXPERIMENTAL and compat/native trade-fill remain available.

#### Scenario: Sensitivity evidence is not promoted
- GIVEN L2 results are documented
- WHEN a reader evaluates their use
- THEN docs state they cannot validate or promote an edge.

### Requirement: Nautilus Result Classification

Every result MUST expose its use class. Fresh L2 replay MUST be `EXPERIMENTAL` regardless of gate outcomes; cache remains `SCREENING`; unsupported scopes are blocked; no consumer may relabel L2 as `VALIDATED`.
(Previously: unsupported `nautilus_l2_fill` was only a rejected request.)

#### Scenario: L2 classification
- GIVEN a completed L2 backtest
- WHEN metrics are written
- THEN `result_class` is `EXPERIMENTAL` with mode and provenance.

#### Scenario: API preserves class
- GIVEN backend metrics classify L2 as experimental
- WHEN the API returns results
- THEN the same class and warnings are preserved.

#### Scenario: Cache remains screening
- GIVEN any indicator-cache evaluation
- WHEN metrics are written
- THEN its class remains `SCREENING` with cache metadata.

#### Scenario: Unsupported request is explicit
- GIVEN an unsupported L2 scope is requested
- WHEN the runner rejects it
- THEN it reports the reason and never falls back.

## ADDED Requirements

### Requirement: Professional L2 Evidence Boundary

Operator-facing status MUST separate raw-data evidence, fixtures/mocks, and unverified claims; it MUST never imply exchange FIFO truth from conservative queue modeling.

#### Scenario: Queue claim is bounded
- GIVEN an L2 result includes queue-position modeling
- WHEN status is rendered
- THEN it states conservative modeling rather than exchange FIFO truth.
