"""Current OpenAI / Claude models in the LLM catalog (updated 2026-11-12).

Ids and prices were read from the providers' official pages on that date:
OpenCode Zen model + pricing tables, and Anthropic's model overview.
"""

import pytest

from backend.llm.anthropic_provider import _MODELS_NO_PREFILL
from backend.llm.catalog import get_model_info, get_provider_info

ZEN = "opencode_zen"

ZEN_CURRENT = {
    # id: (family, input $/1M, output $/1M)
    "gpt-6-astra": ("gpt", 10.0, 50.0),
    "gpt-6.1-sol": ("gpt", 2.0, 10.0),
    "gpt-6-sol": ("gpt", 2.0, 10.0),
    "gpt-6-luna": ("gpt", 0.10, 0.50),
    "claude-fable-5-2": ("claude", 8.0, 40.0),
    "claude-opus-5-5": ("claude", 4.0, 20.0),
    "claude-sonnet-5-5": ("claude", 2.0, 10.0),
    "claude-haiku-5-5": ("claude", 0.10, 0.50),
}

ANTHROPIC_CURRENT = {
    "claude-fable-5-2": (8.0, 40.0),
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
}


@pytest.mark.parametrize("model_id,expected", sorted(ZEN_CURRENT.items()))
def test_zen_serves_the_current_models(model_id, expected):
    family, price_in, price_out = expected
    info = get_model_info(ZEN, model_id)
    assert info is not None, f"{model_id} missing from the Zen catalog"
    assert info.family == family
    assert (info.input_price_per_1m, info.output_price_per_1m) == (price_in, price_out)
    assert not info.deprecated
    # Newer GPT/Claude models reject `temperature` (HTTP 400) on Zen; omitting it
    # is always accepted, so new entries must not send it until proven otherwise.
    assert info.supports_temperature is False


@pytest.mark.parametrize("model_id,expected", sorted(ANTHROPIC_CURRENT.items()))
def test_anthropic_direct_lists_the_claude_5_family(model_id, expected):
    info = get_model_info("anthropic", model_id)
    assert info is not None, f"{model_id} missing from the Anthropic catalog"
    assert (info.input_price_per_1m, info.output_price_per_1m) == expected
    # No assistant prefill: ending on a user message is valid for every model.
    assert model_id in _MODELS_NO_PREFILL


@pytest.mark.parametrize(
    "model_id", ["gpt-5.2-codex", "gpt-5.1-codex", "gpt-5.1-codex-max", "gpt-5.1-codex-mini"]
)
def test_models_zen_retired_are_flagged_deprecated(model_id):
    info = get_model_info(ZEN, model_id)
    assert info is not None and info.deprecated is True


def test_existing_defaults_and_entries_are_untouched():
    # The AI Analysis Engine and other callers share this catalog.
    assert get_provider_info("anthropic").default_model == "claude-sonnet-4-6"
    assert get_provider_info(ZEN).default_model == "deepseek-v4.1-flash"  # owner decision 2026-11-18
    assert get_model_info(ZEN, "claude-sonnet-5") is not None
    assert get_model_info("anthropic", "claude-sonnet-4-6") is not None
    assert "claude-sonnet-4-6" in _MODELS_NO_PREFILL
