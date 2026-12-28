"""Regresión: el provider OpenCode Zen omite `temperature` cuando el modelo no
la soporta (supports_temperature=false), y consistencia selector ↔ catálogo.

Contexto: los modelos de razonamiento de Zen (claude-sonnet-5, claude-opus-4-8,
gpt-5.6-sol, gpt-5.6-terra) devuelven HTTP 400 si el body incluye `temperature`.
El flag supports_temperature (catalog.yaml → ModelInfo) hace que los 4 builders
por familia omitan el campo. Verificado empíricamente 2026-07-17.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.ai_analysis.claude_client import get_analysis_models
from backend.ai_analysis.routes import router as analysis_router
from backend.config import settings
from backend.llm.base import LLMMessage, LLMRequest, LLMRole
from backend.llm.catalog import get_endpoint_for_model, get_model_info, reload_catalog
from backend.llm.factory import list_available_models
from backend.llm.opencode_zen_provider import OpenCodeZenProvider

# Modelos que RECHAZAN temperature (deben quedar sin el campo en el body).
NO_TEMP_MODELS = ["claude-sonnet-5-6", "claude-opus-5-6", "claude-sonnet-5-5", "claude-opus-5-5", "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna", "kimi-k3", "amazon-ergo-1.0"]


@pytest.fixture(scope="module", autouse=True)
def _fresh_catalog():
    reload_catalog()
    yield
    reload_catalog()


@pytest.fixture
def provider() -> OpenCodeZenProvider:
    # api_key dummy: los builders no tocan la red.
    return OpenCodeZenProvider(api_key="test-key")


def _req(model: str) -> LLMRequest:
    return LLMRequest(
        system_prompt="sys",
        messages=[LLMMessage(role=LLMRole.USER, content="hi")],
        model=model,
        temperature=0.5,
        max_tokens=64,
    )


def test_catalog_marks_reasoning_models_no_temperature():
    for mid in NO_TEMP_MODELS:
        assert get_model_info("opencode_zen", mid).supports_temperature is False, mid


def test_catalog_defaults_supports_temperature_true():
    # Un modelo OSS normal debe aceptar temperature (default del flag).
    assert get_model_info("opencode_zen", "deepseek-v4.1-flash").supports_temperature is True


@pytest.mark.parametrize("supports_temp", [True, False])
def test_anthropic_body_temperature_gating(provider, supports_temp):
    body = provider._build_anthropic_body(_req("m"), "m", supports_temperature=supports_temp)
    assert ("temperature" in body) is supports_temp


@pytest.mark.parametrize("supports_temp", [True, False])
def test_openai_responses_body_temperature_gating(provider, supports_temp):
    body = provider._build_openai_responses_body(_req("m"), "m", supports_temperature=supports_temp)
    assert ("temperature" in body) is supports_temp


@pytest.mark.parametrize("supports_temp", [True, False])
def test_openai_chat_body_temperature_gating(provider, supports_temp):
    body = provider._build_openai_chat_body(_req("m"), "m", supports_temperature=supports_temp)
    assert ("temperature" in body) is supports_temp


@pytest.mark.parametrize("supports_temp", [True, False])
def test_gemini_body_temperature_gating(provider, supports_temp):
    body = provider._build_gemini_body(_req("m"), "m", supports_temperature=supports_temp)
    assert ("temperature" in body["generationConfig"]) is supports_temp


def test_default_builders_send_temperature(provider):
    # Sin pasar el flag (default True) el comportamiento histórico se preserva.
    assert "temperature" in provider._build_anthropic_body(_req("m"), "m")
    assert "temperature" in provider._build_openai_responses_body(_req("m"), "m")
    assert "temperature" in provider._build_openai_chat_body(_req("m"), "m")
    assert "temperature" in provider._build_gemini_body(_req("m"), "m")["generationConfig"]


def test_gemini_endpoint_includes_generate_content_action():
    assert get_endpoint_for_model("opencode_zen", "gemini-3.5-flash") == (
        "https://opencode.ai/zen/v1/models/gemini-3.5-flash:generateContent"
    )


@pytest.mark.parametrize(("configured", "default"), [
    ("gpt-6.1-sol", "gpt-6.1-sol"),
    ("claude-opus-5-6", "claude-opus-5-6"),
    ("not-in-catalog", "claude-sonnet-5-5"),
    ("", "claude-sonnet-5-5"),
])
def test_analysis_endpoint_lists_the_active_generator_zen_models(monkeypatch, configured, default):
    monkeypatch.setattr(settings, "ai_analysis_default_model", configured)
    app = FastAPI()
    app.include_router(analysis_router)
    with TestClient(app) as client:
        response = client.get("/api/analysis/models")

    assert response.status_code == 200
    body = response.json()
    assert body["default"] == default
    models = body["models"]
    expected = [m for m in list_available_models("opencode_zen") if not m["deprecated"]]
    assert [m["id"] for m in models] == [m["model"] for m in expected]
    for model, generator_model in zip(models, expected, strict=True):
        for key in ("provider", "family", "input_cost", "output_cost", "context_window"):
            assert model[key] == generator_model[key]
        assert model["supports_temperature"] == get_model_info(
            "opencode_zen", model["id"],
        ).supports_temperature


def test_ai_selector_ids_resolve_in_catalog_with_matching_family():
    # Guard anti-drift: todo id del selector DEBE existir en catalog.yaml con la
    # misma familia (si no, el provider levanta LLMConfigError en runtime).
    for m in get_analysis_models():
        info = get_model_info("opencode_zen", m["id"])
        assert info.family == m["family"], f"{m['id']}: {info.family} != {m['family']}"


def test_disabled_zen_models_excluded_from_selector():
    models = {m["id"]: m for m in get_analysis_models()}
    ids = set(models)
    # gemini-3-flash sigue disabled en Zen → NO debe estar en el selector.
    assert "gemini-3-flash" not in ids
    # gemini-3.5-flash está disabled en este workspace → tampoco en el selector.
    assert "gemini-3.5-flash" not in ids
    # gemini-3.8-flash respondió y hereda la recomendación de temperatura 0.6.
    assert "gemini-3.8-flash" in ids
    assert models["gemini-3.8-flash"]["temp_recommended"] == 0.6
