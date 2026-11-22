# LLM Generator — Anthropic in the selector, Zen→OpenAI credit fallback, Experiment 3 (models)

Owner decisions 2026-11-22. Branch `feat/generator-providers-fallback-exp3` from origin/master.
Generator-only: never edit `backend_nautilus/**`, the cache/code_hash surface or Campaigns. Paid runs wait until the Desktop checkout is free (another session's benchmark).

## Specs

- S1 (user, verbatim): "tambien quisera retomar Antrophic (ya tenemos creditos API) (configura OPUS 5.5, Sonet 5.5, Haiku 5.5)". The Generator selector shows the `anthropic` provider with `claude-opus-5-5`, `claude-sonnet-5-5`, `claude-haiku-5-5` (already in backend/llm/catalog.yaml); remove the frontend-only hiding (HIDDEN_PROVIDERS and the Claude-model filter in useGenerator.ts). It supersedes the owner decision of 2026-11-18 ("el Generador no usa modelos de Anthropic"). Docs updated.
- S2 (user, verbatim): "si open code se quda sin creditos, pasas a OpenIA" + decision "gpt-6.1-sol (US$ 2/10)". When an `opencode_zen` request fails with credit exhaustion (HTTP 402, or a non-transient 4xx whose message indicates insufficient balance/credits/quota/payment), the iterator switches the run's designer provider to `openai` / `gpt-6.1-sol` for the remaining iterations (the failed iteration is retried once with the new provider), records the switch in the run's config_json (`provider_fallback_event`: from, to, iteration, reason, at) and attributes each iteration's provider/model/cost to the provider actually used. Controlled by designer field `provider_fallback` ("openai" default | "none"); preflight reports whether OpenAI is configured. Never silent: logged WARNING and visible in run detail.
- S3 (decision verbatim): "Frenar el A/B (recomendado)". The A/B harness sends `provider_fallback: "none"` and, if a run stops for provider failure (credits), stops the whole experiment (no further launches) and reports it.
- S4 (user, verbatim): "o alguna prueba haces con opencode, otra prueba con openIA y otra prueba con antropic asi probamos diferentes modelos" + selection: DeepSeek V4.1 Flash (Zen), gpt-6.1-sol (OpenAI), Claude Sonnet 5.5 + Haiku 5.5, Claude Opus 5.5. Experiment 3 in scripts/generator_ab.py: same 12-brief corpus, prompt v1, classic lane, 8 iterations, temperature 0.7 fixed, memory off, 1 repetition, 5 arms (one per model). Per-run budget per model sized so 8 iterations fit (no early budget stop), total cap configurable. Descriptive comparison only (candidates, diversity, valid YAML, rejections by layer, cost per valid YAML and per candidate); no default changes, no pre-registered pass/fail.

## Tasks

- T1 — S1 — frontend selector + Vitest + docs — commit: pending
- T2 — S2 — backend fallback (iterator/provider selection/routes designer field/preflight) + tests + docs — commit: pending
- T3 — S3, S4 — harness: provider_fallback none, stop on provider failure, exp3 arms/budgets/summary + tests + AB_PLAN docs — commit: pending
- T4 — judgment day + independent verify — pending
- T5 — (Desktop free) real smoke per provider (Zen, OpenAI, 3 Claude), then Exp1, Exp2, Exp3 — pending

## Log

- L1 (user, verbatim): "si open code se quda sin creditos, pasas a OpenIA y tambien quisera retomar Antrophic (ya tenemos creditos API) (configura OPUS 5.5, Sonet 5.5, Haiku 5.5)"
- L2 (user, verbatim): "o alguna prueba haces con opencode, otra prueba con openIA y otra prueba con antropic asi probamos diferentes modelos"
- L3 (decisions): fallback model gpt-6.1-sol; A/B stops on Zen credit exhaustion; Exp3 models: DeepSeek V4.1 Flash (Zen), gpt-6.1-sol, Claude Sonnet 5.5, Claude Haiku 5.5, Claude Opus 5.5.
- L5 (decision): per-iteration provider/model columns would need a storage schema change (high-risk). Attribution is narrowed: the persisted `provider_fallback_event.iteration` marks the boundary (iterations >= it ran on the fallback provider), and each iteration's `cost_usd` must be computed with the provider/model that actually answered. No storage.py changes. After the switch, every later call in the run (designer, planner, semantic repair) uses the new provider.
- L4 (evidence): catalog backend/llm/catalog.yaml already lists claude-*-5-5 direct Anthropic models (not called live); frontend hides Anthropic (useGenerator.ts HIDDEN_PROVIDERS ~168-170, 787-796; Claude filter ~814-819); no backend ban; LLMAPIError 4xx → FAIL_PROVIDER, consecutive failures stop with PROVIDER_UNAVAILABLE (iterator.py:109-130, 609-612, 710-725); no failover exists.
