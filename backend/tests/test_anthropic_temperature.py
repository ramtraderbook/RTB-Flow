"""Claude 5.5 rejects `temperature` ("temperature is deprecated for this model"): omit it per catalog."""
import pytest

from backend.llm.base import LLMMessage, LLMRequest, LLMRole


def _provider():
    from backend.llm.anthropic_provider import AnthropicProvider
    return AnthropicProvider(api_key="test-key")


@pytest.mark.parametrize("model", ["claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5"])
def test_claude_55_request_omits_temperature(model):
    req = LLMRequest(messages=[LLMMessage(role=LLMRole.USER, content="hola")], temperature=0.7)
    kwargs = _provider()._build_api_kwargs(req, model)
    assert "temperature" not in kwargs
    assert kwargs["model"] == model


def test_models_that_support_temperature_keep_it():
    req = LLMRequest(messages=[LLMMessage(role=LLMRole.USER, content="hola")], temperature=0.3)
    kwargs = _provider()._build_api_kwargs(req, "claude-sonnet-4-6")
    assert kwargs["temperature"] == 0.3


def test_catalog_marks_claude_55_without_temperature():
    from backend.llm.catalog import load_catalog
    models = load_catalog()["anthropic"].models
    for model in ("claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5"):
        assert models[model].supports_temperature is False
