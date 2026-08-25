# Delta for Strategy Authoring Front-End

## ADDED Requirements

### Requirement: Executable Economics Preflight Fails Closed

Before SCREENING, an independent verifier MUST use the exact authored YAML economics, authoritative historical prices for the requested window, and canonical instrument `min_notional` and `size_increment`. It MUST quantize executable quantity exactly as native execution does, recompute post-quantization notional, and reject any candidate whose minimum permitted entry cannot satisfy the venue floor. Missing, stale, synthetic, or unbound source evidence MUST fail closed.

#### Scenario: Quantization drops below minimum
- GIVEN raw sizing appears sufficient but lot quantization produces sub-minimum notional
- WHEN preflight runs against authoritative prices and instrument rules
- THEN the candidate is rejected before SCREENING

#### Scenario: Exact executable economics pass
- GIVEN every minimum permitted entry remains valid after native quantization
- WHEN preflight binds YAML, price, instrument, window, and result hashes
- THEN SCREENING MAY begin with the durable preflight receipt

### Requirement: Fresh Rechecks Executable Economics Independently

Immediately before Fresh, a verifier independent of admission MUST recompute the same constraints from the selected candidate YAML, sealed Fresh raw-data prices, and current bound instrument rules. It MUST NOT trust the earlier pass alone; any mismatch or invalid quantity MUST prevent launch.

#### Scenario: Changed rule blocks Fresh
- GIVEN SCREENING passed but the bound native instrument rule differs at Fresh
- WHEN the recheck runs
- THEN Fresh is not launched and the mismatch is durable

## MODIFIED Requirements

### Requirement: `GENERATED` — YAML Authored From The Brief With Acceptance Examples

`GENERATED` MUST use either brief-authored YAML or the exact content-bound YAML of a P0-5 `VALIDATED` candidate. Acceptance examples and sha256 MUST accompany either source.

(Previously: only direct assistant authoring from brief logic and parameters could produce the YAML.)

#### Scenario: Generation produces a file and a hash together
- GIVEN a complete `IDEA` brief
- WHEN direct generation runs
- THEN YAML, examples, and sha256 are recorded together

#### Scenario: P0-5 candidate is imported without mutation
- GIVEN P0-5 `VALIDATED` and a confirmed matching brief
- WHEN Campaign imports it
- THEN exact YAML and Fresh lineage are recorded without mutation
