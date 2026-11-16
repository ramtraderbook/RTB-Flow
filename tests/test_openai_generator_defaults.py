"""Generator defaults must not override an explicitly selected provider."""
import pytest
from backend.api.generator_routes import LLMDesignerConfigBody
from backend.generator.llm_designer.models import DesignerConfig
from backend.llm.catalog import get_provider_info


@pytest.mark.parametrize("config_type", [LLMDesignerConfigBody, DesignerConfig])
def test_generator_defaults_to_direct_openai_sol(config_type):
    config = config_type()
    assert config.provider == "openai"
    assert config.model is None
    assert get_provider_info(config.provider).default_model == "gpt-6.1-sol"


@pytest.mark.parametrize("config_type", [LLMDesignerConfigBody, DesignerConfig])
@pytest.mark.parametrize("provider", ["anthropic", "opencode_zen"])
def test_explicit_provider_keeps_its_own_default_model(config_type, provider):
    config = config_type(provider=provider)
    assert config.provider == provider
    assert config.model is None
    assert get_provider_info(provider).default_model != "gpt-6.1-sol"
