# LLM critic benchmark (plan V3, M6.3)

The plan allows an optional LLM critic only "si mejora hallazgos en benchmark M5". The M5
synthetic cases (`backend/tests/generator/fixtures/generator_evals/cases/`) carry generator
expectations (schema, semantic, fire-rate, unsupported indicators) but **no critic ground
truth**, so this benchmark adds a labelled critic set to the M5 evaluation suite:
`backend/generator/evals/critic_labels.json` (16 samples: 4 clean controls and 12 flawed
strategies, each flaw in a keyword and a prose variant). The labels were written by the
implementer, not adjudicated independently; treat results as indicative.

## What is compared

- **Deterministic critic** (`HypothesisCritic`): the shipped, blocking-capable critic.
- **LLM critic** (`backend/generator/llm_designer/llm_critic.py`): advisory only. Closed
  vocabulary (`incompatible_conditions`, `invalidation_conflict`, `mechanism_restatement`,
  `rare_without_context`, `lookahead_wording`, `thesis_strategy_mismatch`); every finding is
  a warning, unknown codes are dropped, card and strategy are sent as untrusted data, JSON
  mode, and it never approves, ranks or claims profitability.
- **Deterministic + LLM** (union), on the same samples.

## Adoption rule (fixed before any paid run)

Adopt only if the LLM run completed every sample and, **on the codes both critics can emit**
(everything except `thesis_strategy_mismatch`), deterministic + LLM improves F1 by at least
0.10 without losing more than 0.10 precision. `thesis_strategy_mismatch` is reported but
cannot decide adoption: the deterministic critic cannot emit it, so it would win by
construction.

## Spend cap

`scripts/evaluate_llm_critic.py --provider openai --model <m> --max-usd 1 --output <dir>`

- Hard limit USD 1 (`run_benchmark` and the CLI both enforce it).
- Each call is reserved as 3 worst-case attempts (`retry_llm` makes at most 3; the OpenAI
  provider uses raw httpx without SDK retries) of `UTF-8 bytes + 1024` input tokens and the
  full `max_tokens` output. The ledger charges the reservation, so it is an upper bound of
  billable spend; provider-reported usage is shown separately.
- Only `--provider openai` with the default endpoint; zero or unknown catalog prices are
  refused; three consecutive failures stop the run; the output directory must be writable
  before the first call, and a paid report is printed if the files cannot be written.
- Offline mode (`--offline`) runs only the deterministic critic, without provider calls.

Deterministic baseline on the labels (offline): precision 0.83, recall 0.42, F1 0.56.

## Result (2026-11-17, openai / gpt-6.1-terra, max_tokens 1500)

All 16 samples, no failures. Reported spend **USD 0.0216**; ledger upper bound USD 0.4906
of the USD 1 cap.

| | Precision | Recall | F1 |
|---|---|---|---|
| Deterministic (all codes) | 0.83 | 0.42 | 0.56 |
| LLM alone | 0.46 | 0.92 | 0.61 |
| Deterministic + LLM | 0.46 | 1.00 | 0.63 |
| **Shared codes: deterministic** | 0.83 | 0.50 | 0.62 |
| **Shared codes: deterministic + LLM** | 0.83 | 1.00 | 0.91 |
| `thesis_strategy_mismatch` (LLM only) | 0.14 | 1.00 | — |

The adoption rule is met on the shared codes (F1 +0.29, no precision loss). The LLM flagged
`thesis_strategy_mismatch` on 15 of 16 samples, so that code is **not** integrated.
Integration: designer `critic_mode="llm"` (requires `hypothesis_critic_v1`, default
`deterministic`), advisory warnings only, shared codes only. One run on implementer-written
labels and a model that ignores temperature: indicative, not a guarantee.
