# ADR-0014: DSPy is not adopted for the LLM Generator (for now)

- **Status:** Accepted (2026-11-17)
- **Context:** Plan V3, MEJORA 5, task M5.4/M5b. Evidence in
  `docs/generator_evals/M5B_DSPY_SPIKE.md`.

## Context

The plan asks for an offline, isolated DSPy/GEPA spike and an objective
"use / do not use" decision, measured on a non-financial holdout, without
changing production dependencies.

## Decision

Do not integrate DSPy into the Generator. Keep the spike script
(`scripts/spikes/m5b_dspy_spike.py`) for reproducibility; it is not imported by
production code and DSPy stays out of `requirements.txt`.

## Rationale

- The wiring works: the existing M5a evaluator serves as a GEPA-style metric and
  DSPy reproduces the M5a baseline exactly (13/13 cases, 3/13 first-pass success).
- The current dataset (dev 4 / eval 5 / holdout 4) cannot demonstrate a holdout
  improvement.
- The smallest GEPA preset needs 416 metric (model) calls on the 9-case validation
  set, plus reflection calls: a paid workload not authorized for this spike.
- Typed contracts, deterministic metrics, A/B reports and the causal critic already
  exist in our own code.

## Consequences

- No new production dependency. Prompt optimization stays manual and benchmarked
  through M5a.
- Reopen when the conditions listed in the spike report are met (larger versioned
  splits, measured per-call cost with an owner budget, and holdout improvement shipped
  behind a flag with fallback).
