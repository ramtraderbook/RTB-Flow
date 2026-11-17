# M6 — invariant map

Existing checks are not reimplemented by the standalone critic.

| Existing invariant | Authority |
|---|---|
| R01 trigger/required mixing; R02 family/horizon duplication; R03 fast horizon | `backend/signals/semantic_validator.py:404`, `:447`, `:474` |
| R04 incompatible catalog indicators; R05 catalog-required context; R06 context in required | `backend/signals/semantic_validator.py:497`, `:560`, `:429` |
| R07 macro-only horizons; R08 repeated families | `backend/signals/semantic_validator.py:602`, `:624` |
| RA01 archetype compatibility | `backend/generator/llm_designer/archetypes.py:761` |
| Fire-rate antipatterns | `backend/generator/llm_designer/iterator.py:2069` |
| Operator exit policy and authorized coercion | `backend/generator/llm_designer/exit_policy.py:143`, `:175` |
| Card direction, archetype, catalog, falsification presence and duplicate | `backend/generator/llm_designer/hypothesis_planner.py:51` |
| Typed condition operators, numeric ordering, optional counts and exit bounds | `backend/generator/llm_designer/structured_contract.py:13`, `:46`, `:65` |

## Gaps for the critic

- Formally comparable falsification conflicting with an entry or existing exit; otherwise uncertainty.
- Mechanism without identifiable causal language (heuristic warning).
- Proposed rare event lacking structural context (hypothetical warning, not a frequency claim).
- Required conditions with provably empty same-key ranges.
- Availability for the requested window not confirmed: unknown, never an approval.
- Obvious future wording: recommend the existing manual lookahead audit, never certify absence of leakage.

The standalone catalog contract conservatively recognizes only an explicit `availability_confirmed: true`; mere catalog membership is not window evidence. Free-text falsification comparisons are deliberately limited to exact, unqualified numeric expressions. These checks do not repair a proposal or invoke a replay.
