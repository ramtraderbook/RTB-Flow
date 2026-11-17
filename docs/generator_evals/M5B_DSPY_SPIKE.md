# M5b — DSPy spike (offline, isolated)

**Decision:** do not adopt DSPy for the Generator now. See
`docs/ADR/ADR-0014-dspy-not-adopted-for-generator.md`.

## Scope and isolation

- Owner authorization: "Sí, en un venv aislado" (tracker L39).
- DSPy 3.5.0 (MIT) installed only in a temporary venv created with
  `--system-site-packages` under the OS temp directory. `requirements.txt`, the
  project venvs and production code are unchanged; nothing imports DSPy.
- The venv added 9 packages (`dspy 3.5.0`, `gepa 0.1.4`, `diskcache`, `json_repair`,
  `orjson`, `regex`, `tqdm`, `certifi`, `pip`), about 29 MB. Its other requirements
  (`pydantic`, `pyyaml`, `requests`, `jsonschema`, `anyio`, `cachetools`,
  `cloudpickle`) were already satisfied by the system site; `pip check` reported no
  broken requirements.
- No network calls to any model, no provider, no cache, no market data, no
  production DB. All model outputs come from DSPy's `DummyLM`.

## What was measured

`scripts/spikes/m5b_dspy_spike.py` (requires the isolated venv, `PYTHONPATH` set to
the repository root, and an output directory as its argument) wraps the drafting step
as a `dspy.Predict` signature `brief, allowed_indicators, archetype, exit_constraints
-> strategy_yaml`. Its metric is the existing non-financial M5a evaluator
(`backend.generator.evals.runner._evaluate`), returning a score and textual feedback
(error class and rule codes), the shape GEPA expects.

| Measurement | Result |
| --- | --- |
| Dataset | 13 synthetic cases, `dataset_sha256` `379f480f…66fa9b9b` (same as M5a) |
| Splits | dev 4, eval 5, holdout 4 |
| Parity with M5a first pass | 13/13 cases identical; first-pass success 3/13 in both |
| GEPA `auto="light"` metric calls, valset 9 (eval + holdout) | 416 |
| Same, valset 50 | 580 |
| Same, valset 200 | 1180 |

Metric calls are student-program model calls; GEPA also makes reflection-model
calls on top of them. Each student call carries the Generator's full prompt
(system contract, catalog snapshot and constraints), so the cost of one light
optimization run is roughly `416 × cost_per_generator_call` plus reflection calls.
Measured afterwards (T19, 2026-11-17): a real dry-run with `openai` /
`gpt-6.1-terra` (structured draft and critic ON, no Cribado) cost **USD 0.024–0.026
per generator call** (≈21–23k input and ≈550–610 output tokens, 8–12 s). One
light GEPA run on the 9-case valset would therefore cost roughly **USD 10** in
generator calls alone (416 × ≈USD 0.025), plus reflection calls, and more with a
pricier model. Two calls are a small sample, not a pricing model.

## Why not adopt now

1. **No holdout evidence is possible with this dataset.** A 4-case holdout cannot
   show a significant improvement over the 3/13 baseline; the plan requires
   rejecting optimizations that do not improve holdout.
2. **Any optimization is a paid, large-volume model workload** (hundreds of calls for
   the smallest preset), outside the authorization granted for this spike.
3. **The value DSPy would add is already covered** by own code: typed contracts
   (M2 `HypothesisCard`, M3 `StrategyDraftV1`), deterministic non-financial metrics
   and A/B reports (M5a), and the causal critic (M6).
4. Adoption would add a production dependency set to the Generator for a gain that
   cannot yet be demonstrated.

The spike is technically positive: the M5a metric plugs into DSPy without changes
and DSPy reproduces the baseline exactly.

## Reopen conditions

- At least ~50 versioned cases per split, with holdout never used for tuning.
- A measured per-call cost from a real provider run and an explicit owner budget
  that covers one light GEPA run plus reflection calls.
- A holdout first-pass success improvement over the current prompts, with the
  optimized prompt shipped behind a flag and the current prompt as fallback (M5.5).
- No benchmark metric may grant financial approval or promotion.
