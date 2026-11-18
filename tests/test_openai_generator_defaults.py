"""Generator defaults must not override an explicitly selected provider."""
import pytest
from backend.api.generator_routes import LLMDesignerConfigBody
from backend.generator.llm_designer.models import DesignerConfig
from backend.llm.catalog import get_provider_info


def test_internal_config_keeps_legacy_default():
    config_type = DesignerConfig
    config = config_type()
    assert config.provider == "openai"
    assert config.model is None
    assert get_provider_info(config.provider).default_model == "gpt-6.1-sol"


@pytest.mark.parametrize("config_type", [LLMDesignerConfigBody, DesignerConfig])
@pytest.mark.parametrize("provider", ["anthropic", "opencode_zen"])
def test_explicit_provider_keeps_its_own_default_model(config_type, provider):
    config = config_type(provider=provider)
    assert config.provider == provider
    expected = "deepseek-v4.1-flash" if config_type is LLMDesignerConfigBody and provider == "opencode_zen" else None
    assert config.model == expected
    assert get_provider_info(provider).default_model != "gpt-6.1-sol"


@pytest.mark.parametrize("payload, expected", [
    ({}, ("opencode_zen", "deepseek-v4.1-flash")),
    ({"model": None}, ("opencode_zen", "deepseek-v4.1-flash")),
    ({"provider": "openai"}, ("openai", None)),
    ({"model": "glm-5.3"}, ("opencode_zen", "glm-5.3")),
])
def test_api_default_and_explicit_choices(payload, expected):
    config = LLMDesignerConfigBody(**payload)
    assert (config.provider, config.model) == expected
