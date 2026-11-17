# M5a — offline synthetic baseline

- Code provenance: `72cd5dad8609651bed27714bb3ec94a206e59536` plus the **uncommitted slice C diff** that introduces this report, policy wiring and fixture corrections. This report does not identify a committed slice C; the parent must record that commit after review.
- Dataset SHA-256: `379f480ffca93006f6a951c7ae0f885e813ec27f192b1aa7d2f9dc1b66fa9b9b`.
- Deterministic `summary.json` SHA-256: `172f9f4db5dddffa9b6db7cecb607fea069fa8845c67744e026ff6b7ef532e69`.
- Version string in report: `unknown`; it is deliberately independent of Git.

Reproduce from the checkout containing slice C (choose a disposable directory outside `data/`):

```text
python -B scripts/evaluate_llm_generator.py --output <TEMP_OUTPUT_DIRECTORY>
```

## Metrics

Rates use all cases in each column as denominator. Diversity is evaluated in case-ID order across the complete selected dataset; split duplicate counts therefore include earlier splits.

| Metric | All (13) | Dev (4) | Eval (5) | Holdout (4) |
|---|---:|---:|---:|---:|
| valid_yaml_rate | 0.9231 | 1.0000 | 0.8000 | 1.0000 |
| strict_schema_rate | 0.6923 | 1.0000 | 0.2000 | 1.0000 |
| semantic_pass_rate | 0.6154 | 1.0000 | 0.0000 | 1.0000 |
| first_pass_success_rate | 0.2308 | 0.7500 | 0.0000 | 0.0000 |
| repair_rate | 0.0769 | 0.0000 | 0.2000 | 0.0000 |
| avg_repair_calls | 0.0769 | 0.0000 | 0.2000 | 0.0000 |
| novel_thesis_rate | 0.6154 | 1.0000 | 0.8000 | 0.0000 |
| duplicates exact / same thesis | 0 / 4 | 0 / 0 | 0 / 0 | 0 / 4 |
| expectation_match_rate | 0.9231 | 1.0000 | 0.8000 | 1.0000 |
| prompt / completion tokens | 163 / 719 | 40 / 270 | 62 / 185 | 61 / 264 |
| synthetic cost USD | 0.001601 | 0.000580 | 0.000432 | 0.000589 |
| synthetic latency ms | 2857 | 1074 | 731 | 1052 |
| screening_eligible_rate | not_measured | not_measured | not_measured | not_measured |

Error classes (all): fire_rate 5, parse_error 1, schema_error 1, semantic_rejection 1, unsupported_indicator 2. These are case-final classifications; R05 warnings remain warnings rather than rejections.

## Triage of the nine original mismatches

| Cases | Classification and disposition | Evidence |
|---|---|---|
| 01, 10, 15 | (a) Fixture omitted `fire_rate`; corrected. | `backend/generator/llm_designer/iterator.py:2021` and `:2031`: `volume != DEAD` and a directional indicator without selective anchor are rejected. |
| 02, 04 | (a) Fixture omitted warning `R05`; corrected, without changing expected structural validity. | `backend/signals/semantic_validator.py:560`, `:598`, `:647`: missing context warns and does not by itself make the strategy invalid. |
| 07 | (a) Expected label `operator_type` did not match the runner's `schema_error` classification of the real catalog type error; corrected label, not the response. | `backend/signals/strategy_validator.py:554`, `:568`; `backend/generator/evals/runner.py` `_evaluate` labels catalog validation failures. |
| 11, 12 | (a) `duplicate` is not the observed validator rule here: fire-rate rejects these responses before the iterator's duplicate lookup. Corrected rule to `fire_rate`; same-thesis classification remains separate. | `backend/generator/llm_designer/iterator.py:1691`, `:1808`, `:2021`; `backend/generator/screening_priority.py:55`. |
| 08 | (a) Single-condition thesis differs from the two-condition momentum thesis; corrected duplicate class. RA01 is also observed and retained in expected rules. The numeric-exit expectation remains unresolved as (b), below. | `backend/generator/screening_priority.py:55`, `:76`; `backend/generator/llm_designer/archetypes.py:842`, `:906`. |

## Remaining mismatch

| Case | Class | Evidence and limitation |
|---|---|---|
| 08_exits | (b) Runner limitation; **not established as a generator defect** | The first semantic rejection is RA01 (`backend/generator/llm_designer/archetypes.py:842`, `:906`), so this case does not prove whether the live path would reject its out-of-range SL/TP after reaching later stages. `apply_exit_policy` handles only tri-state keys (`backend/generator/llm_designer/exit_policy.py:27`, `:156`), not the fixture's synthetic numeric keys; SL ranges appear in prompt formatting (`backend/generator/llm_designer/prompt_builder.py:1349`, `:1356`). The benchmark does not implement a new numeric-exit validator. |

## Scope and limitations

The fake provider's token counts, price and latency are deterministic **synthetic values**, not usage or cost estimates for any real provider. No network, market data, actual Cribado, Replay or signal observations are used. No result here establishes edge, PnL or financial approval. The runner reuses parser, catalog validation, semantic/archetype checks, the importable tri-state exit policy, the existing fire-rate guard and thesis/canonical fingerprints, but does not execute the full iterator, production provider, worker or registry-backed validation. Numeric SL/TP constraint enforcement is not measured. The three omitted plan case types (economics preflight, absent OI/liquidations and their availability, and some provider failure variants) need separate coverage. This is a baseline for later comparisons, not an A/B result or authorization to promote a strategy.
