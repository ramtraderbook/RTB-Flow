"""Direct OpenAI provider (Responses API) for the LLM Generator.

No network and no real key: the HTTP layer is an ``httpx.MockTransport``.
"""
from __future__ import annotations

import asyncio
import json
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from backend.llm import factory
from backend.llm.base import LLMMessage, LLMRequest, LLMRole
from backend.llm.catalog import get_model_info, get_provider_info
from backend.llm.exceptions import (
    LLMAPIError,
    LLMConfigError,
    LLMConnectionError,
    LLMInvalidResponseError,
    LLMRateLimitError,
    LLMTimeoutError,
    LLMResponseError,
)
from backend.llm.openai_provider import OpenAIProvider

_FAKE_KEY = "test-key-not-real"

_OK_BODY = {
    "status": "completed",
    "output": [
        {"type": "reasoning", "summary": []},
        {
            "type": "message",
            "status": "completed",
            "content": [{"type": "output_text", "text": "name: demo\n"}],
        },
    ],
    "usage": {"input_tokens": 1000, "output_tokens": 500},
}


def _provider(handler, **kwargs: Any) -> OpenAIProvider:
    provider = OpenAIProvider(api_key=_FAKE_KEY, **kwargs)
    provider._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        headers=dict(provider._client.headers),
    )
    return provider


def _request(**overrides: Any) -> LLMRequest:
    params: dict[str, Any] = {
        "messages": [LLMMessage(role=LLMRole.USER, content="design a strategy")],
        "system_prompt": "you are a designer",
        "max_tokens": 4096,
        "temperature": 0.7,
    }
    params.update(overrides)
    return LLMRequest(**params)


def _generate(provider: OpenAIProvider, request: LLMRequest | None = None):
    with patch("backend.llm.retry.asyncio.sleep", new=AsyncMock()):
        return asyncio.run(provider.generate(request or _request()))


def _error_handler(status: int, body: dict | None = None, headers: dict | None = None):
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(status, json=body or {"error": {"message": "boom"}}, headers=headers)

    return handler, calls


# ── Catalog ──────────────────────────────────────────────────────────────────


def test_catalog_declares_openai_provider_with_confirmed_models_and_prices():
    info = get_provider_info("openai")

    assert info.base_url == "https://api.openai.com/v1"
    assert info.api_key_env == "OPENAI_API_KEY"
    assert info.auth_type == "bearer"
    assert info.default_model == "gpt-6.1-sol"
    assert {
        model_id: (m.input_price_per_1m, m.output_price_per_1m, m.context_window, m.family)
        for model_id, m in info.models.items()
    } == {
        "gpt-6.3-astra": (8.00, 40.00, 1050000, "gpt"),
        "gpt-6.2-astra": (8.00, 40.00, 1050000, "gpt"),
        "gpt-6-astra": (10.00, 50.00, 1050000, "gpt"),
        "gpt-6.1-sol": (2.00, 10.00, 1050000, "gpt"),
        "gpt-6.2-sol": (2.00, 10.00, 1050000, "gpt"),
        "gpt-6.1-terra": (1.00, 5.00, 1050000, "gpt"),
        "gpt-6-luna": (0.10, 0.50, 1050000, "gpt"),
        "gpt-6-sol": (2.00, 10.00, 1050000, "gpt"),
    }
    assert all(m.supports_temperature is False for m in info.models.values())


def test_existing_provider_catalog_entries_are_unchanged():
    assert get_provider_info("anthropic").default_model == "claude-sonnet-5-5"
    current = {"claude-sonnet-5-6", "claude-opus-5-6", "claude-sonnet-5-5", "claude-opus-5-5", "claude-fable-5-2", "claude-haiku-5-5"}
    assert set(get_provider_info("anthropic").models) == current
    assert {m for m in get_provider_info("opencode_zen").models if m.startswith("claude-")} == current
    assert get_provider_info("opencode_zen").default_model == "deepseek-v4.1-flash"  # owner decision 2026-11-18
    zen_sol = get_model_info("opencode_zen", "gpt-6.1-sol")
    assert (zen_sol.input_price_per_1m, zen_sol.output_price_per_1m) == (2.00, 10.00)


# ── Factory ──────────────────────────────────────────────────────────────────


def _settings(**keys: str) -> SimpleNamespace:
    base = {
        "anthropic_api_key": "",
        "opencode_zen_api_key": "",
        "opencode_zen_base_url": "",
        "openai_api_key": "",
        "openai_base_url": "",
        "llm_default_provider": "anthropic",
        "llm_default_model": "",
    }
    base.update(keys)
    return SimpleNamespace(**base)


def test_factory_builds_openai_provider_with_its_own_key_and_default_model():
    provider = factory._create_provider("openai", _settings(openai_api_key=_FAKE_KEY))

    assert isinstance(provider, OpenAIProvider)
    assert provider.provider_name == "openai"
    assert provider.default_model == "gpt-6.1-sol"
    assert provider.base_url == "https://api.openai.com/v1"


@pytest.mark.parametrize(
    "provider, expected",
    [
        # El default global es de otro provider: manda el default del catalogo.
        ("openai", "gpt-6.1-sol"),
        # El default global pertenece al provider: se respeta como antes.
        ("anthropic", "claude-sonnet-5-5"),
        ("opencode_zen", "claude-sonnet-5-5"),
    ],
)
def test_global_default_model_only_applies_to_a_provider_that_offers_it(provider, expected):
    settings = _settings(
        anthropic_api_key="a", opencode_zen_api_key="z", openai_api_key=_FAKE_KEY,
        llm_default_model="claude-sonnet-5-5",
    )

    assert factory._create_provider(provider, settings).default_model == expected

    fake_config = SimpleNamespace(settings=settings)
    with patch.dict(sys.modules, {"backend.config": fake_config}):
        assert factory.get_provider(provider, force_new=True).default_model == expected
        assert factory.get_provider(provider, model="gpt-6-luna" if provider == "openai" else "claude-opus-5-5",
                                    force_new=True).default_model != expected


def test_factory_openai_without_key_raises_config_error_naming_the_variable():
    with pytest.raises(LLMConfigError) as excinfo:
        factory._create_provider("openai", _settings())

    assert str(excinfo.value) == (
        "OPENAI_API_KEY no configurada. Agrega OPENAI_API_KEY=sk-... al archivo .env"
    )


@pytest.mark.parametrize(
    "keys, expected",
    [
        ({}, {"anthropic": False, "opencode_zen": False, "openai": False}),
        ({"openai_api_key": _FAKE_KEY}, {"anthropic": False, "opencode_zen": False, "openai": True}),
        ({"anthropic_api_key": "a"}, {"anthropic": True, "opencode_zen": False, "openai": False}),
        ({"opencode_zen_api_key": "z"}, {"anthropic": False, "opencode_zen": True, "openai": False}),
    ],
)
def test_provider_listing_reports_each_provider_from_its_own_key(keys, expected):
    # factory importa backend.config de forma perezosa; se inyecta un módulo falso
    # para no depender de un .env real (ni leerlo).
    fake_config = SimpleNamespace(settings=_settings(**keys))
    with patch.dict(sys.modules, {"backend.config": fake_config}):
        listing = factory.get_provider_info()

    assert {entry["provider"]: entry["configured"] for entry in listing} == expected
    assert _FAKE_KEY not in json.dumps(listing)
    openai_entry = next(entry for entry in listing if entry["provider"] == "openai")
    assert openai_entry["default_model"] == "gpt-6.1-sol"
    assert openai_entry["models"] == [
        "gpt-6.3-astra", "gpt-6.2-astra", "gpt-6.1-sol", "gpt-6.2-sol",
        "gpt-6-astra", "gpt-6.1-terra", "gpt-6-sol", "gpt-6-luna",
    ]


def test_factory_still_builds_anthropic_and_zen_from_their_own_keys():
    from backend.llm.anthropic_provider import AnthropicProvider
    from backend.llm.opencode_zen_provider import OpenCodeZenProvider

    settings = _settings(anthropic_api_key="a", opencode_zen_api_key="z", openai_api_key=_FAKE_KEY)

    assert isinstance(factory._create_provider("anthropic", settings), AnthropicProvider)
    zen = factory._create_provider("opencode_zen", settings)
    assert isinstance(zen, OpenCodeZenProvider)
    assert zen._api_key == "z"


# ── Request / response ───────────────────────────────────────────────────────


def test_generate_posts_responses_request_and_parses_text_usage_and_cost():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_OK_BODY)

    response = _generate(_provider(handler))

    assert len(seen) == 1
    assert seen[0].method == "POST"
    assert str(seen[0].url) == "https://api.openai.com/v1/responses"
    assert seen[0].headers["Authorization"] == f"Bearer {_FAKE_KEY}"
    assert json.loads(seen[0].content) == {
        "model": "gpt-6.1-sol",
        "input": [
            {"role": "system", "content": "you are a designer"},
            {"role": "user", "content": "design a strategy"},
        ],
        "max_output_tokens": 4096,
    }
    assert response.content == "name: demo\n"
    assert response.provider == "openai"
    assert response.model == "gpt-6.1-sol"
    assert response.finish_reason == "completed"
    assert (response.usage.prompt_tokens, response.usage.completion_tokens, response.usage.total_tokens) == (1000, 500, 1500)
    # 1000 in @ $2/M + 500 out @ $10/M
    assert response.usage.estimated_cost_usd == pytest.approx(0.007)


def test_cost_uses_the_openai_catalog_entry_for_the_requested_model():
    provider = OpenAIProvider(api_key=_FAKE_KEY)

    assert provider.estimate_cost(1_000_000, 1_000_000, "gpt-6.1-terra") == pytest.approx(6.00)
    assert provider.estimate_cost(1_000_000, 1_000_000) == pytest.approx(12.00)


def test_unknown_model_is_rejected_before_any_request():
    handler, calls = _error_handler(200)

    with pytest.raises(LLMConfigError):
        _generate(_provider(handler), _request(model="gpt-does-not-exist"))

    assert calls == []


def test_stop_sequences_are_rejected_before_any_request():
    handler, calls = _error_handler(200)

    with pytest.raises(LLMConfigError) as excinfo:
        _generate(_provider(handler), _request(stop_sequences=["END"]))

    assert str(excinfo.value) == (
        "openai: stop_sequences no esta soportado por la Responses API; "
        "quitalo de la solicitud o usa otro provider"
    )
    assert calls == []


def test_base_url_override_is_used():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_OK_BODY)

    _generate(_provider(handler, base_url="https://proxy.example/v1/"))

    assert str(seen[0].url) == "https://proxy.example/v1/responses"


@pytest.mark.parametrize(
    "body",
    [
        {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"},
         "output": [{"type": "reasoning", "summary": []}], "usage": {"input_tokens": 10, "output_tokens": 4096}},
        {"status": "completed", "output": [], "usage": {}},
    ],
)
def test_response_without_output_text_raises_instead_of_returning_empty(body):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    with pytest.raises(LLMResponseError) as excinfo:
        _generate(_provider(handler))

    assert ("sin texto de salida" in str(excinfo.value) or "respuesta incompleta" in str(excinfo.value))
    assert f"status={body['status']}" in str(excinfo.value)


def test_incomplete_reason_is_reported():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"},
            "output": [], "usage": {},
        })

    with pytest.raises(LLMResponseError) as excinfo:
        _generate(_provider(handler))

    assert "max_output_tokens" in str(excinfo.value)


@pytest.mark.parametrize("status, blocks, expected_reason", [
    ("incomplete", [{"type": "output_text", "text": "name: partial"}], "incomplete"),
    ("completed", [{"type": "refusal", "refusal": "denied"}], "refusal"),
    ("completed", [], "empty_output"),
])
def test_billed_unusable_output_records_usage_and_raises_provider_error(status, blocks, expected_reason):
    body = {"status": status, "output": [{"type": "message", "content": blocks}],
            "usage": {"input_tokens": 1000, "output_tokens": 500},
            "incomplete_details": {"reason": "max_output_tokens"}}
    handler, calls = _error_handler(200, body)
    with patch("backend.llm.openai_provider.cost_tracker.record") as record:
        with pytest.raises(LLMAPIError) as caught:
            _generate(_provider(handler))
    assert len(calls) == 1
    assert caught.value.reason == expected_reason
    assert caught.value.usage.estimated_cost_usd == pytest.approx(0.007)
    assert (caught.value.usage.prompt_tokens, caught.value.usage.completion_tokens) == (1000, 500)
    record.assert_called_once()
    assert record.call_args.args[0] == caught.value.usage
    assert record.call_args.kwargs["provider"] == "openai"


def test_unsupported_temperature_is_reported_and_omitted(caplog):
    handler, calls = _error_handler(200, _OK_BODY)
    with caplog.at_level("WARNING"):
        _generate(_provider(handler), _request(temperature=0.9))
    assert "temperature" not in json.loads(calls[0].content)
    assert "temperature no soportada" in caplog.text


# ── Error mapping ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("status", [401, 403])
def test_auth_errors_are_config_errors_and_not_retried(status):
    handler, calls = _error_handler(status, {"error": {"message": "Incorrect API key provided"}})

    with pytest.raises(LLMConfigError) as excinfo:
        _generate(_provider(handler))

    assert str(excinfo.value) == (
        f"openai: API key invalida o sin permisos (HTTP {status}). Incorrect API key provided"
    )
    assert len(calls) == 1
    assert _FAKE_KEY not in str(excinfo.value)


@pytest.mark.parametrize("status", [400, 404, 422])
def test_other_client_errors_are_api_errors_and_not_retried(status):
    handler, calls = _error_handler(status, {"error": {"message": "bad request"}})

    with pytest.raises(LLMAPIError) as excinfo:
        _generate(_provider(handler))

    assert type(excinfo.value) is LLMAPIError
    assert (excinfo.value.status_code, excinfo.value.provider) == (status, "openai")
    assert str(excinfo.value) == f"openai: HTTP {status}. bad request"
    assert len(calls) == 1


def test_insufficient_quota_is_a_non_retried_api_error_not_a_rate_limit():
    handler, calls = _error_handler(429, {"error": {
        "message": "You exceeded your current quota", "type": "insufficient_quota", "code": "insufficient_quota",
    }})

    with pytest.raises(LLMAPIError) as excinfo:
        _generate(_provider(handler))

    assert type(excinfo.value) is LLMAPIError
    assert (excinfo.value.status_code, excinfo.value.provider) == (429, "openai")
    assert str(excinfo.value) == "openai: sin saldo o cuota (HTTP 429). You exceeded your current quota"
    assert len(calls) == 1


def test_rate_limit_is_retried_and_carries_retry_after():
    handler, calls = _error_handler(429, {"error": {"message": "slow down", "type": "rate_limit_exceeded"}},
                                    headers={"Retry-After": "2"})

    with pytest.raises(LLMRateLimitError) as excinfo:
        _generate(_provider(handler))

    assert (excinfo.value.status_code, excinfo.value.provider, excinfo.value.retry_after) == (429, "openai", 2)
    assert len(calls) == 3


def test_server_error_is_a_retried_api_error():
    handler, calls = _error_handler(503, {"error": {"message": "overloaded"}})

    with pytest.raises(LLMAPIError) as excinfo:
        _generate(_provider(handler))

    assert (excinfo.value.status_code, excinfo.value.provider) == (503, "openai")
    assert str(excinfo.value) == "openai: error de servidor 503. overloaded"
    assert len(calls) == 3


@pytest.mark.parametrize(
    "raised, expected",
    [
        (httpx.ReadTimeout("timed out"), LLMTimeoutError),
        (httpx.ConnectError("refused"), LLMConnectionError),
    ],
)
def test_transport_failures_map_to_timeout_and_connection_errors(raised, expected):
    def handler(request: httpx.Request) -> httpx.Response:
        raise raised

    with pytest.raises(expected) as excinfo:
        _generate(_provider(handler))

    assert excinfo.value.provider == "openai"


# ── Confidencialidad de la credencial ─────────────────────────────────────────────


@pytest.mark.parametrize("status", [400, 401, 403, 429, 503])
@pytest.mark.parametrize("as_json", [False, True])
def test_upstream_errors_cannot_echo_credentials(status, as_json, caplog):
    def handler(request: httpx.Request) -> httpx.Response:
        message = f"Incorrect API key provided: {_FAKE_KEY}. Authorization: Bearer {_FAKE_KEY}"
        if as_json:
            return httpx.Response(status, json={"error": {"message": message}})
        return httpx.Response(status, text=message)

    with caplog.at_level("DEBUG"):
        with pytest.raises((LLMConfigError, LLMAPIError)) as excinfo:
            _generate(_provider(handler))

    assert _FAKE_KEY not in str(excinfo.value)
    assert _FAKE_KEY not in caplog.text
    assert "[REDACTED]" in str(excinfo.value)


@pytest.mark.parametrize(
    "error_type",
    [httpx.ReadError, httpx.WriteError, httpx.RemoteProtocolError, httpx.ProxyError],
)
def test_other_network_failures_are_retried_connection_errors(error_type):
    from backend.generator.llm_designer.iterator import classify_llm_request_failure
    from backend.generator.llm_designer.models import IterationOutcome

    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise error_type(f"transport failed with Bearer {_FAKE_KEY}")

    with pytest.raises(LLMConnectionError) as excinfo:
        _generate(_provider(handler))

    assert len(calls) == 3
    assert excinfo.value.provider == "openai"
    assert str(excinfo.value) == f"openai: error de conexion ({error_type.__name__})"
    assert classify_llm_request_failure(excinfo.value) == (IterationOutcome.FAIL_PROVIDER, True)


def test_raw_response_and_empty_output_error_cannot_preserve_echoed_credentials():
    echoed = {**_OK_BODY, "diagnostics": {"authorization": f"Bearer {_FAKE_KEY}"}}
    response = _generate(_provider(lambda request: httpx.Response(200, json=echoed)))

    assert _FAKE_KEY not in json.dumps(response.raw_response)
    assert response.raw_response["diagnostics"] == {"authorization": "Bearer [REDACTED]"}
    assert response.content == "name: demo\n"

    empty = {"status": f"failed {_FAKE_KEY}", "output": [], "usage": {}}
    with pytest.raises(LLMResponseError) as excinfo:
        _generate(_provider(lambda request: httpx.Response(200, json=empty)))
    assert _FAKE_KEY not in str(excinfo.value)


@pytest.mark.parametrize("bad_key", ["sk-abc\ndef", "sk-abc def", " sk-abc", "sk-abc\t"])
def test_key_with_whitespace_or_control_characters_is_rejected_without_echoing_it(bad_key):
    with pytest.raises(LLMConfigError) as excinfo:
        OpenAIProvider(api_key=bad_key)

    assert str(excinfo.value) == (
        "OPENAI_API_KEY tiene espacios o caracteres de control. "
        "Revisa el valor en el archivo .env"
    )


def test_health_check_reports_no_credential_material():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"refused Bearer {_FAKE_KEY}")

    result = asyncio.run(_provider(handler).health_check())

    assert result["ok"] is False
    assert result["detail"] == "ConnectError"
    assert _FAKE_KEY not in json.dumps(result)


def test_non_json_success_body_is_an_invalid_response():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>gateway</html>")

    with pytest.raises(LLMInvalidResponseError):
        _generate(_provider(handler))


def test_provider_failures_are_classified_as_provider_failures_by_the_generator():
    from backend.generator.llm_designer.iterator import classify_llm_request_failure
    from backend.generator.llm_designer.models import IterationOutcome

    handler, _calls = _error_handler(429, {"error": {"message": "quota", "code": "insufficient_quota"}})
    with pytest.raises(LLMAPIError) as excinfo:
        _generate(_provider(handler))

    assert classify_llm_request_failure(excinfo.value) == (IterationOutcome.FAIL_PROVIDER, False)
