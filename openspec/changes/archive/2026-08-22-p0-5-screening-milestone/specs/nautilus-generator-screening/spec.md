# Delta for Nautilus Generator Screening

## MODIFIED Requirements

### Requirement: Batch Evaluation and Metric-Key Parity

The worker MUST write named YAMLs, call `batch_evaluate_from_nautilus_cache` once, adapt `avg_duration` to `avg_duration_seconds` and required keys, and persist one `SCREENING` result per strategy. Eligibility and priority MUST use only signal evidence, cleanliness, coverage, diversity, and stable identity. They MUST NOT use financial estimates; those MAY remain non-authoritative evidence.

(Previously: `FitnessEvaluator` financial metrics supplied the authoritative ranking.)

#### Scenario: N strategies produce N safely prioritized SCREENING results

- GIVEN N strategies and a valid cache for the requested range
- WHEN batch evaluation completes
- THEN N `SCREENING` results persist with metric-key parity
- AND eligibility and order exclude financial estimates
