# LLM Generator — Anthropic in the selector, Zen→OpenAI credit fallback, Experiment 3 (models)

Owner decisions 2026-11-22. Branch `feat/generator-providers-fallback-exp3` from origin/master.
Generator-only: never edit `backend_nautilus/**`, the cache/code_hash surface or Campaigns. Paid runs wait until the Desktop checkout is free (another session's benchmark).

## Specs

- S1 (user, verbatim): "tambien quisera retomar Antrophic (ya tenemos creditos API) (configura OPUS 5.5, Sonet 5.5, Haiku 5.5)". The Generator selector shows the `anthropic` provider with `claude-opus-5-5`, `claude-sonnet-5-5`, `claude-haiku-5-5` (already in backend/llm/catalog.yaml); remove the frontend-only hiding (HIDDEN_PROVIDERS and the Claude-model filter in useGenerator.ts). It supersedes the owner decision of 2026-11-18 ("el Generador no usa modelos de Anthropic"). Docs updated.
- S2 (user, verbatim): "si open code se quda sin creditos, pasas a OpenIA" + decision "gpt-6.1-sol (US$ 2/10)". When an `opencode_zen` request fails with credit exhaustion (HTTP 402, or a non-transient 4xx whose message indicates insufficient balance/credits/quota/payment), the iterator switches the run's designer provider to `openai` / `gpt-6.1-sol` for the remaining iterations (the failed iteration is retried once with the new provider), records the switch in the run's config_json (`provider_fallback_event`: from, to, iteration, reason, at) and attributes each iteration's provider/model/cost to the provider actually used. Controlled by designer field `provider_fallback` ("openai" default | "none"); preflight reports whether OpenAI is configured. Never silent: logged WARNING and visible in run detail.
- S3 (decision verbatim): "Frenar el A/B (recomendado)". The A/B harness sends `provider_fallback: "none"` and, if a run stops for provider failure (credits), stops the whole experiment (no further launches) and reports it.
- S4 (user, verbatim): "o alguna prueba haces con opencode, otra prueba con openIA y otra prueba con antropic asi probamos diferentes modelos" + selection: DeepSeek V4.1 Flash (Zen), gpt-6.1-sol (OpenAI), Claude Sonnet 5.5 + Haiku 5.5, Claude Opus 5.5. Experiment 3 in scripts/generator_ab.py: same 12-brief corpus, prompt v1, classic lane, 8 iterations, temperature 0.7 fixed, memory off, 1 repetition, 5 arms (one per model). Per-run budget per model sized so 8 iterations fit (no early budget stop), total cap configurable. Descriptive comparison only (candidates, diversity, valid YAML, rejections by layer, cost per valid YAML and per candidate); no default changes, no pre-registered pass/fail.

## Tasks

- T1 — S1 — frontend selector + Vitest + docs — 14b98ab4 ✅
- T2 — S2 — backend fallback — 3470cc5b, 1ec0c5ae, 8b8d0660, b6bd03d8, 22af86db, HEAD ✅
- T3 — S3, S4 — harness — 4f999ff1 + the same fix commits ✅
- T4 — judgment day APPROVED (round 1 fixed JD-A-001/JD-B-001, re-judged verified) + 4 independent verify rounds ✅
- T5 — Zen/OpenAI smokes and Exp1 complete; reference `docs/generator_evals/AB_RESULTS_EXP1.md`. Claude smoke, Exp3 and Exp2 pending.
- T6 — S1, S4 — omit unsupported `temperature` on direct Claude 5.5 requests; focused RED/GREEN, independent offline verification and regression suite passed; live confirmation pending (Risk: item 3, shared adapter; implementation commit before rebase: 163856c5).

## Log

- L1 (user, verbatim): "si open code se quda sin creditos, pasas a OpenIA y tambien quisera retomar Antrophic (ya tenemos creditos API) (configura OPUS 5.5, Sonet 5.5, Haiku 5.5)"
- L2 (user, verbatim): "o alguna prueba haces con opencode, otra prueba con openIA y otra prueba con antropic asi probamos diferentes modelos"
- L3 (decisions): fallback model gpt-6.1-sol; A/B stops on Zen credit exhaustion; Exp3 models: DeepSeek V4.1 Flash (Zen), gpt-6.1-sol, Claude Sonnet 5.5, Claude Haiku 5.5, Claude Opus 5.5.
- L8 (evidence, real smoke 2026-11-23, 2 iterations each, classic, fallback none): zen_deepseek llm_0caa8a422b3b OK (fire_rate reject, then fail_fitness reaching Cribado; 1 candidate; $0.0134). openai_sol llm_723921d82188 OK (same pattern; 1 candidate; $0.0646). claude_sonnet llm_e87028115712, claude_haiku llm_7e4968fdf0b0, claude_opus llm_4f7b421a68e7 failed on the first call: Anthropic 400 invalid_request_error "Your credit balance is too low to access the Anthropic API". The quota protection stopped each run at once with stop_reason provider_unavailable (no retries, no spend). At the time of the first smoke the account reported insufficient API credit. Exp1 launched with --max-total-usd 6.
- L13 (evidence, Judgment Day on 8acdfd96, f0f2095f, 99041b89): one severe row frozen, JD-A-001 CRITICAL: a billed thinking-only Claude response raised before usage was recorded, so its cost was booked as $0 (judge B reported the same defect as JD-B-001 WARNING). Round 1 fix: AnthropicProvider records usage first and raises LLMResponseError(usage, reason incomplete|empty_output, stop reason in the message); the iterator books exc.usage and classifies it as non-transient FAIL_PROVIDER. Both judges re-judged JD-A-001 verified. Final verification: 2344 passed, 1 skipped, 1 warning. JUDGMENT: APPROVED. Informational rows kept, not fixed: direct Claude JSON mode passes unsupported `betas` (pre-existing; only the LLM critic uses it); semantic repair ignores finish_reason max_tokens; exp3b silently launches zero runs if the Lab catalog is stale; harness does not cross-check the reported model; exp3b must use its own --out; direct claude-fable-5-2 likely still sends temperature; stale catalog notes; thinking not mapped to reasoning.
- L12 (user, verbatim): "tambien quisera que prueba gpt-6.2-sol, gpt-6.1-terra y glm 5.3 flash y glm5.3 normal de opencode..." → exp3b (48 runs, same rules as exp3). gpt-6.2-sol verified in OpenAI docs (launched 2026-11-17, $2/$10 per 1M) and added to the openai catalog section; exp3b RED 2 / GREEN 49; catalog pin tests updated. Owner chose to keep the engine busy ("Seguir con todo") although other sessions are waiting; the Lab needs a restart after exp3 so its cached catalog sees gpt-6.2-sol.
- L11 (evidence): smoke after f0f2095f, 2 iterations each: Sonnet `llm_556a661b6183` $0.116, Haiku `llm_2a4286a9daae` $0.0059, Opus `llm_3b950f16fc37` $0.222; all three reached Cribado with 1 candidate, ~44-45k tokens per run, cost and tokens recorded. Live Claude 5.5 compatibility confirmed for the classic lane. Exp3 launched with --max-total-usd 40.
- L10 (evidence): smoke after the temperature fix (Sonnet `llm_29432502abe0`, Haiku `llm_404bf73a1a78`, Opus `llm_fb10302f1d9f`): HTTP 200 from Anthropic, but every call failed with `'ThinkingBlock' object has no attribute 'text'` (recorded as fail_parse; billed calls recorded at $0 because the exception happened before usage extraction). Fix: keep only `type == "text"` blocks, join them in order, and raise LLMInvalidResponseError when there is none. Focused RED 3 failed / GREEN 9 passed.
- L9 (evidence): after credits were added, all three Claude runs still returned provider failures; direct Sonnet (`llm_94ba16415600`) and Haiku (`llm_64fb773f7279`) returned HTTP 400: "`temperature` is deprecated for this model." The fix uses the existing per-model catalog capability. Focused checks: RED 4 failed/1 passed, GREEN 5 passed; independent check `mwtjmpwu-1p-h3qr` verified the serialized SDK request offline (no live call), including unchanged requests for older models. Baseline differential matched stdout/stderr/exit for six unaffected cases; regression suite `backend/tests/test_anthropic_temperature.py backend/tests/generator tests`: 2336 passed, 1 skipped, 1 warning.
- L7 (user, verbatim): "vas a gastar 125$ en el experimento?" — clarified: $120 was the sum of worst-case per-run reservations; the harness checks spent + the NEXT run's reservation against the cap. Expected real spend for exp3 is about $25 ($15-35). Owner decision: "Los 5 modelos, tope US$ 40" → run exp3 with `--max-total-usd 40`.
- L6 (evidence/decisions): the verify rounds found these issues, all fixed with tests:
  - classifier false positives on "billing" and "credit card";
  - a missed Zen 401 disabled-model credit error;
  - planner and repair paths not switching providers;
  - the admission hash changed by the new default field (fixed by omitting the default);
  - quota from OpenAI/Anthropic in a last-iteration repair recorded as fail_validate;
  - exp3 budgets not fitting repairs or 8192 output tokens;
  - a REGRESSION I introduced in the shared iterator: a post-accounting BUDGET_EXCEEDED break that changed stop reasons and accounting on normal runs (removed; the no-error loop is now identical to b77666b4);
  - resume not preserving a terminal quota stop;
  - the harness missing a provider stop on milestone terminal polling.
  Parent decisions:
  - Exhausted quota/credits with no possible fallback stops the run at once with PROVIDER_UNAVAILABLE.
  - The harness halts only when stop_reason == provider_unavailable.
  - target_passed is 8 for exp1/exp3 classic arms and 3 for both exp2 lanes.
  - The Sol temperature confound is accepted.
  Suites: backend/tests/generator + tests 2331 passed, 1 skipped; Vitest hooks+generator 280 passed.
- L5 (decision): per-iteration provider/model columns would need a storage schema change (high-risk). Attribution is narrowed: the persisted `provider_fallback_event.iteration` marks the boundary (iterations >= it ran on the fallback provider), and each iteration's `cost_usd` must be computed with the provider/model that actually answered. No storage.py changes. After the switch, every later call in the run (designer, planner, semantic repair) uses the new provider.
- L4 (evidence): catalog backend/llm/catalog.yaml already lists claude-*-5-5 direct Anthropic models (not called live); frontend hides Anthropic (useGenerator.ts HIDDEN_PROVIDERS ~168-170, 787-796; Claude filter ~814-819); no backend ban; LLMAPIError 4xx → FAIL_PROVIDER, consecutive failures stop with PROVIDER_UNAVAILABLE (iterator.py:109-130, 609-612, 710-725); no failover exists.
