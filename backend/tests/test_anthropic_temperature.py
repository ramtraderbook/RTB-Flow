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


# --- Claude 5.5 responses can start with a thinking block (live smoke 2026-11-23) ---
import asyncio
from types import SimpleNamespace


def _response(blocks, model="claude-haiku-5-5"):
    return SimpleNamespace(
        content=blocks,
        stop_reason="end_turn",
        model=model,
        usage=SimpleNamespace(input_tokens=1000, output_tokens=500),
    )


def _generate_with(blocks, model="claude-haiku-5-5"):
    provider = _provider()

    async def create(**kwargs):
        return _response(blocks, model)

    provider._client = SimpleNamespace(messages=SimpleNamespace(create=create))
    req = LLMRequest(messages=[LLMMessage(role=LLMRole.USER, content="hola")], model=model)
    return asyncio.run(provider.generate(req))


def test_thinking_block_is_skipped_and_text_is_returned():
    thinking = SimpleNamespace(type="thinking", thinking="razonando...", signature="sig")
    text = SimpleNamespace(type="text", text="name: demo\n")
    resp = _generate_with([thinking, text])
    assert resp.content == "name: demo\n"
    assert resp.usage.prompt_tokens == 1000
    assert resp.usage.completion_tokens == 500
    assert resp.usage.estimated_cost_usd > 0


def test_multiple_text_blocks_are_joined_in_order():
    blocks = [SimpleNamespace(type="text", text="a: 1\n"), SimpleNamespace(type="text", text="b: 2\n")]
    assert _generate_with(blocks).content == "a: 1\nb: 2\n"


def test_response_without_text_block_is_invalid():
    from backend.llm.exceptions import LLMInvalidResponseError
    thinking = SimpleNamespace(type="thinking", thinking="solo pienso", signature="sig")
    with pytest.raises(LLMInvalidResponseError):
        _generate_with([thinking])


def test_plain_text_response_unchanged():
    assert _generate_with([SimpleNamespace(type="text", text="ok")], "claude-sonnet-4-6").content == "ok"
