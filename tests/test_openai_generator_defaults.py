"""Generator defaults must not override an explicitly selected provider."""
import pytest
from backend.api.generator_routes import LLMDesignerConfigBody
from backend.generator.llm_designer.models import DesignerConfig
from backend.llm.catalog import get_provider_info


@pytest.mark.parametrize("config_type", [LLMDesignerConfigBody, DesignerConfig])
def test_designer_token_default_and_override(config_type):
    assert config_type().max_tokens == 8192
    assert config_type(max_tokens=2048).max_tokens == 2048


def test_loader_token_default_and_override():
    from backend.generator.designer_config_loader import designer_config_from_payload
    assert designer_config_from_payload({}, 'test').max_tokens == 8192
    assert designer_config_from_payload({'max_tokens': 2048}, 'test').max_tokens == 2048


def test_cli_token_default_and_override():
    from scripts.llm_generator import build_parser
    parser = build_parser()
    assert parser.parse_args(['auto-run', '--run-id', 'test']).max_tokens == 8192
    assert parser.parse_args(['auto-run', '--run-id', 'test', '--max-tokens', '2048']).max_tokens == 2048
    assert 'default: 8192' in parser._subparsers._group_actions[0].choices['auto-run'].format_help()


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
