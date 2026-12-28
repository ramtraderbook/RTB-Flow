"""Claude 5.5 rejects `temperature` ("temperature is deprecated for this model"): omit it per catalog."""
import pytest

from backend.llm.base import LLMMessage, LLMRequest, LLMRole


def _provider():
    from backend.llm.anthropic_provider import AnthropicProvider
    return AnthropicProvider(api_key="test-key")


@pytest.mark.parametrize("model", ["claude-opus-5-6", "claude-sonnet-5-6", "claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5"])
def test_claude_55_request_omits_temperature(model):
    req = LLMRequest(messages=[LLMMessage(role=LLMRole.USER, content="hola")], temperature=0.7)
    kwargs = _provider()._build_api_kwargs(req, model)
    assert "temperature" not in kwargs
    assert kwargs["model"] == model


def test_models_that_support_temperature_keep_it():
    # All current direct Anthropic catalog models omit temperature; an id whose
    # catalog entry does not force omission still keeps the caller's value.
    req = LLMRequest(messages=[LLMMessage(role=LLMRole.USER, content="hola")], temperature=0.3)
    kwargs = _provider()._build_api_kwargs(req, "model-with-temperature-support")
    assert kwargs["temperature"] == 0.3


def test_catalog_marks_claude_55_without_temperature():
    from backend.llm.catalog import load_catalog
    models = load_catalog()["anthropic"].models
    for model in ("claude-opus-5-6", "claude-sonnet-5-6", "claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5"):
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


def _generate_with(blocks, model="claude-haiku-5-5", stop_reason="end_turn"):
    provider = _provider()

    async def create(**kwargs):
        response = _response(blocks, model)
        response.stop_reason = stop_reason
        return response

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


@pytest.mark.parametrize("blocks,stop_reason,reason", [
    ([SimpleNamespace(type="thinking", thinking="solo pienso", signature="sig")], "end_turn", "empty_output"),
    ([SimpleNamespace(type="thinking", thinking="solo pienso", signature="sig")], "max_tokens", "incomplete"),
    ([], "end_turn", "empty_output"),
])
def test_response_without_text_block_is_invalid(monkeypatch, blocks, stop_reason, reason):
    from backend.llm.anthropic_provider import cost_tracker
    from backend.llm.exceptions import LLMResponseError
    recorded = []
    monkeypatch.setattr(cost_tracker, "record", lambda *args, **kwargs: recorded.append((args, kwargs)))
    with pytest.raises(LLMResponseError) as raised:
        _generate_with(blocks, stop_reason=stop_reason)
    exc = raised.value
    assert exc.reason == reason
    assert exc.provider == "anthropic"
    assert f"stop_reason={stop_reason}" in str(exc)
    assert exc.usage.prompt_tokens == 1000
    assert exc.usage.completion_tokens == 500
    assert exc.usage.estimated_cost_usd > 0
    assert len(recorded) == 1
    assert recorded[0][0][0] is exc.usage
    assert recorded[0][1]["provider"] == "anthropic"


def test_plain_text_response_unchanged():
    assert _generate_with([SimpleNamespace(type="text", text="ok")], "claude-sonnet-5-6").content == "ok"


# --- W3: the SDK must not retry on its own, or our retry observer never sees the timeout ---
def test_sdk_client_does_not_retry_internally():
    client = _provider()._get_client()
    assert client.max_retries == 0


def test_sdk_timeout_reaches_the_retry_observer(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    import anthropic
    import httpx

    from backend.llm.retry import retry_timeout_observer

    provider = _provider()
    ok = SimpleNamespace(model="claude-sonnet-5-5", stop_reason="end_turn",
                         usage=SimpleNamespace(input_tokens=3, output_tokens=2),
                         content=[SimpleNamespace(type="text", text="---\nname: s")])
    create = AsyncMock(side_effect=[
        anthropic.APITimeoutError(request=httpx.Request("POST", "https://offline.invalid")), ok])
    provider._client = SimpleNamespace(messages=SimpleNamespace(create=create))
    monkeypatch.setattr("backend.llm.retry.asyncio.sleep", AsyncMock())
    seen = []

    async def scenario():
        token = retry_timeout_observer.set(lambda: seen.append(1))
        try:
            return await provider.generate(LLMRequest(messages=[LLMMessage(role=LLMRole.USER, content="x")]))
        finally:
            retry_timeout_observer.reset(token)

    response = asyncio.run(scenario())
    assert create.await_count == 2 and seen == [1]
    assert response.usage.prompt_tokens == 3


# --- S2: direct claude-fable-5-2 (offline only: no paid Fable calls) ---
def test_direct_fable_omits_temperature():
    req = LLMRequest(messages=[LLMMessage(role=LLMRole.USER, content="hola")], temperature=0.7)
    kwargs = _provider()._build_api_kwargs(req, "claude-fable-5-2")
    assert "temperature" not in kwargs


# --- S3: JSON mode (LLM critic) must not pass the unsupported `betas` kwarg ---
def _json_request(system="Sos un critico."):
    from backend.llm.base import ResponseFormat
    messages = [LLMMessage(role=LLMRole.SYSTEM, content=system)] if system else []
    messages.append(LLMMessage(role=LLMRole.USER, content="Evalua la hipotesis."))
    return LLMRequest(messages=messages, response_format=ResponseFormat.JSON)


@pytest.mark.parametrize("model", ["claude-opus-5-6", "claude-sonnet-5-6", "claude-sonnet-5-5", "claude-haiku-5-5"])
def test_json_mode_uses_an_instruction_not_betas(model):
    kwargs = _provider()._build_api_kwargs(_json_request(), model)
    assert "betas" not in kwargs
    assert "JSON" in kwargs["system"] and kwargs["system"].startswith("Sos un critico.")


def test_json_mode_without_system_prompt_still_instructs_json():
    kwargs = _provider()._build_api_kwargs(_json_request(system=None), "claude-sonnet-5-5")
    assert "betas" not in kwargs and "JSON" in kwargs["system"]


def test_json_mode_request_is_accepted_by_the_installed_sdk_signature():
    import inspect
    from anthropic.resources.messages import AsyncMessages
    kwargs = _provider()._build_api_kwargs(_json_request(), "claude-sonnet-5-5")
    params = inspect.signature(AsyncMessages.create).parameters
    assert set(kwargs) <= set(params), sorted(set(kwargs) - set(params))
