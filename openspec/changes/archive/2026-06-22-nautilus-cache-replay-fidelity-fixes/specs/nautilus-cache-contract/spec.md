# Delta for Nautilus Cache Contract

## ADDED Requirements

### Requirement: Corrected Warmup Metadata Does Not Break the Evaluator Consumer

`nautilus_cache_evaluator.py`'s consumption of `day.metadata.get("warmup_days")` MUST
continue to function correctly after the per-chunk warmup metadata fix (see Fidelity spec,
"Per-Chunk Warmup Metadata Correctness"): a chunk-0 day's `warmup_days == 0` MUST NOT be
misinterpreted by the evaluator as "missing metadata" (falling back to a default) when zero
is in fact the correct, semantically meaningful value for that day.

(Previously: this consumer relied on the raw configured `warmup_days` parameter being
stamped on every day, including chunk-0 days that never had warmup; no requirement existed
constraining its behavior once the corrected per-chunk value could legitimately be `0`.)

#### Scenario: Evaluator reads a corrected chunk-0 day without misinterpreting zero

- GIVEN a chunk-0 cached day with the corrected `metadata["warmup_days"] == 0`
- WHEN `nautilus_cache_evaluator.py` reads `day.metadata.get("warmup_days")` for that day
- THEN it treats `0` as the genuine per-chunk warmup count, not as an absent-value sentinel
- AND evaluator output for that day is unaffected by the metadata correction

#### Scenario: Evaluator reads a corrected non-chunk-0 day unchanged

- GIVEN a non-chunk-0 cached day with the corrected `metadata["warmup_days"]` equal to its
  real per-chunk injected warmup count
- WHEN `nautilus_cache_evaluator.py` reads that value
- THEN evaluator behavior is identical to its behavior before this fix, since non-chunk-0
  values were already correct in the common case this requirement targets
