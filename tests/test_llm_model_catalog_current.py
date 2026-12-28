"""Current OpenAI / Claude / Zen models in the LLM catalog (synced 2026-12-28).

Ids and prices were read from the providers' official pages and the live Zen
model list on that date.
"""

import pytest

from backend.llm.catalog import get_model_info, get_provider_info, list_models

ZEN = "opencode_zen"

# id: (family, input $/1M, output $/1M, supports_temperature)
ZEN_CURRENT = {
    "gpt-6.3-astra": ("gpt", 8.0, 40.0, False),
    "gpt-6.2-astra": ("gpt", 8.0, 40.0, False),
    "gpt-6.2-sol": ("gpt", 2.0, 10.0, False),
    "gpt-6-astra": ("gpt", 10.0, 50.0, False),
    "gpt-6.1-sol": ("gpt", 2.0, 10.0, False),
    "gpt-6-sol": ("gpt", 2.0, 10.0, False),
    "gpt-6-luna": ("gpt", 0.10, 0.50, False),
    "gpt-5.6-sol": ("gpt", 4.0, 20.0, False),
    "gpt-5.6-terra": ("gpt", 2.0, 12.0, False),
    "gpt-5.6-luna": ("gpt", 0.20, 1.20, False),
    "gpt-5.5": ("gpt", 5.0, 30.0, True),
    "gpt-5.5-pro": ("gpt", 30.0, 180.0, False),
    "gpt-5.4": ("gpt", 2.50, 15.0, True),
    "gpt-5.4-pro": ("gpt", 30.0, 180.0, False),
    "gpt-5.4-nano": ("gpt", 0.20, 1.25, True),
    "gpt-5.3-codex": ("gpt", 1.75, 14.0, True),
    "gpt-5.3-codex-spark": ("gpt", 1.75, 14.0, False),
    "gpt-5.2": ("gpt", 1.75, 14.0, True),
    "gpt-5.1": ("gpt", 1.07, 8.50, True),
    "gpt-5": ("gpt", 1.07, 8.50, False),
    "gpt-5-codex": ("gpt", 1.07, 8.50, False),
    "claude-opus-5-6": ("claude", 4.0, 20.0, False),
    "claude-opus-5-5": ("claude", 4.0, 20.0, False),
    "claude-sonnet-5-6": ("claude", 2.0, 10.0, False),
    "claude-sonnet-5-5": ("claude", 2.0, 10.0, False),
    "claude-fable-5-2": ("claude", 8.0, 40.0, False),
    "claude-haiku-5-5": ("claude", 0.10, 0.50, False),
    "gemini-3.6-flash": ("gemini", 0.75, 3.75, True),
    "gemini-3.7-flash": ("gemini", 0.75, 3.75, True),
    "gemini-3.8-flash": ("gemini", 0.75, 3.75, True),
    "gemini-4-hydrogen": ("gemini", 1.5, 7.5, False),
    "gemini-4-neon": ("gemini", 3.0, 15.0, False),
    "gemini-4-argon": ("gemini", 4.0, 20.0, False),
    "gemini-4-carbon": ("gemini", 4.0, 20.0, False),
    "gemini-helium": ("gemini", 1.5, 7.5, False),
    "grok-4.7": ("gpt", 2.0, 6.0, True),
    "grok-4.6": ("gpt", 2.0, 6.0, True),
    "grok-4.5": ("gpt", 2.0, 6.0, True),
    "muse-ember-1.1": ("gpt", 0.07, 0.35, True),
    "muse-ember-1.0": ("gpt", 0.10, 0.50, True),
    "muse-wonder-1.0": ("gpt", 4.0, 20.0, True),
    "muse-spark-1.3": ("gpt", 1.25, 4.25, True),
    "muse-spark-1.2": ("gpt", 1.25, 4.25, True),
    "deepseek-v4.1-flash": ("oss", 0.12, 0.48, True),
    "deepseek-v4.1-flash-fast": ("oss", 0.60, 2.40, True),
    "deepseek-v4.1-flash-ultra-fast": ("oss", 1.20, 4.80, True),
    "deepseek-v4-pro": ("oss", 1.74, 3.48, True),
    "glm-5.3": ("oss", 0.56, 1.76, True),
    "glm-5.3-fast": ("oss", 2.80, 8.80, True),
    "glm-5.3-flash": ("oss", 0.15, 0.50, True),
    "qwen3.8-flash": ("oss", 0.15, 0.47, True),
    "qwen3.8-max": ("oss", 2.0, 6.0, True),
    "qwen3.8-omni-flash": ("oss", 0.113, 0.382, True),
    "kimi-k3": ("oss", 3.0, 15.0, False),
    "kimi-k3.1-pro": ("oss", 2.0, 10.0, False),
    "kimi-k3.1-pro-fast": ("oss", 4.0, 20.0, False),
    "minimax-m3.1-flash": ("oss", 0.15, 0.60, True),
    "minimax-m3": ("oss", 0.30, 1.20, True),
    "mistral-large-4": ("oss", 0.68, 2.09, True),
    "amazon-ergo-1.0": ("oss", 1.10, 3.30, False),
    "hy4": ("oss", 0.834, 2.501, True),
    "nemotron-3.5-super-vl": ("oss", 0.15, 0.50, True),
}

ANTHROPIC_CURRENT = {
    "claude-fable-5-2": (8.0, 40.0),
    "claude-opus-5-6": (4.0, 20.0),
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-6": (2.0, 10.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
}

OPENAI_CURRENT = {
    # id: (input, output, (over-272K input, over-272K output))
    "gpt-6.3-astra": (8.0, 40.0, (16.0, 60.0)),
    "gpt-6.2-astra": (8.0, 40.0, (16.0, 60.0)),
    "gpt-6.2-sol": (2.0, 10.0, (4.0, 15.0)),
    "gpt-6.1-sol": (2.0, 10.0, (4.0, 15.0)),
    "gpt-6-sol": (2.0, 10.0, (4.0, 15.0)),
    "gpt-6.1-terra": (1.0, 5.0, (2.0, 7.5)),
    "gpt-6-astra": (10.0, 50.0, (20.0, 75.0)),
    "gpt-6-luna": (0.10, 0.50, (0.20, 0.75)),
}

ZEN_RETIRED = {
    "gpt-5-nano": (0.0, 0.0),
    "gemini-3.5-flash": (1.5, 9.0),
    "gpt-5.4-mini": (0.75, 4.50),
    "gpt-5.2-codex": (1.75, 14.0),
    "gpt-5.1-codex": (1.07, 8.50),
    "gpt-5.1-codex-max": (1.25, 10.0),
    "gpt-5.1-codex-mini": (0.25, 2.0),
    "gemini-3.1-pro": (2.0, 12.0),
    "gemini-3-flash": (0.50, 3.0),
    "glm-5.2": (1.40, 4.40),
    "glm-5.1": (1.40, 4.40),
    "glm-5": (1.00, 3.20),
    "kimi-k2.5": (0.60, 3.0),
    "minimax-m2.5-free": (0.0, 0.0),
    "mimo-v2-pro-free": (0.0, 0.0),
    "mimo-v2-omni-free": (0.0, 0.0),
    "nemotron-3-super-free": (0.0, 0.0),
}

ZEN_TIERS = {
    "gpt-6.3-astra": (16.0, 60.0),
    "gpt-6.2-astra": (16.0, 60.0),
    "gpt-6.2-sol": (4.0, 15.0),
    "gpt-6.1-sol": (4.0, 15.0),
    "gpt-6-astra": (20.0, 75.0),
    "gpt-6-sol": (4.0, 15.0),
    "gpt-6-luna": (0.20, 0.75),
    "gpt-5.6-sol": (8.0, 30.0),
    "gpt-5.6-terra": (4.0, 18.0),
    "gpt-5.6-luna": (0.40, 1.80),
    "gpt-5.5": (10.0, 45.0),
    "gpt-5.4": (5.0, 22.5),
    "claude-haiku-5-5": (0.50, 2.50),
    "grok-4.5": (4.0, 12.0),
    "grok-4.6": (4.0, 12.0),
    "grok-4.7": (4.0, 12.0),
    "muse-ember-1.0": (0.30, 1.50),
}


@pytest.mark.parametrize("model_id,expected", sorted(ZEN_CURRENT.items()))
def test_zen_serves_the_current_models(model_id, expected):
    family, price_in, price_out, supports_temperature = expected
    info = get_model_info(ZEN, model_id)
    assert info is not None, f"{model_id} missing from the Zen catalog"
    assert info.family == family
    assert (info.input_price_per_1m, info.output_price_per_1m) == (price_in, price_out)
    assert not info.deprecated
    assert info.supports_temperature is supports_temperature


@pytest.mark.parametrize("model_id,expected", sorted(ANTHROPIC_CURRENT.items()))
def test_anthropic_direct_lists_the_claude_5_family(model_id, expected):
    info = get_model_info("anthropic", model_id)
    assert info is not None, f"{model_id} missing from the Anthropic catalog"
    assert (info.input_price_per_1m, info.output_price_per_1m) == expected
    assert not info.deprecated


@pytest.mark.parametrize("model_id,expected", sorted(OPENAI_CURRENT.items()))
def test_openai_direct_lists_the_current_models_and_tiers(model_id, expected):
    price_in, price_out, tier = expected
    info = get_model_info("openai", model_id)
    assert info is not None, f"{model_id} missing from the OpenAI catalog"
    assert (info.input_price_per_1m, info.output_price_per_1m) == (price_in, price_out)
    assert info.pricing_max == tier
    assert info.context_window == 1050000
    assert info.supports_temperature is False


@pytest.mark.parametrize("model_id,expected", sorted(ZEN_RETIRED.items()))
def test_models_zen_retired_are_hidden_but_still_priced(model_id, expected):
    info = get_model_info(ZEN, model_id)
    assert info is not None and info.deprecated is True
    assert (info.input_price_per_1m, info.output_price_per_1m) == expected
    assert model_id not in {m.id for m in list_models(ZEN)}


@pytest.mark.parametrize("model_id,expected", sorted(ZEN_TIERS.items()))
def test_zen_documented_tiers_are_present(model_id, expected):
    info = get_model_info(ZEN, model_id)
    assert info.tier_pricing_known is True
    assert info.pricing_max == expected


def test_current_claude_lineup_and_defaults():
    assert get_provider_info("anthropic").default_model == "claude-sonnet-5-5"
    assert get_provider_info(ZEN).default_model == "deepseek-v4.1-flash"
    assert get_provider_info("openai").default_model == "gpt-6.1-sol"
    for provider in ("anthropic", ZEN):
        models = get_provider_info(provider).models
        assert {name for name in models if name.startswith("claude-")} == set(ANTHROPIC_CURRENT)


@pytest.mark.parametrize("provider", ("anthropic", ZEN, "openai"))
def test_provider_defaults_are_not_deprecated(provider):
    info = get_provider_info(provider)
    assert info.models[info.default_model].deprecated is False
