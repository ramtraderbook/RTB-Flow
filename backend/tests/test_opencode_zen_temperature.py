"""Regresión: el provider OpenCode Zen omite `temperature` cuando el modelo no
la soporta (supports_temperature=false), y consistencia selector ↔ catálogo.

Contexto: los modelos de razonamiento de Zen (claude-sonnet-5, claude-opus-4-8,
gpt-5.6-sol, gpt-5.6-terra) devuelven HTTP 400 si el body incluye `temperature`.
El flag supports_temperature (catalog.yaml → ModelInfo) hace que los 4 builders
por familia omitan el campo. Verificado empíricamente 2026-07-17.
"""

from __future__ import annotations

import pytest

from backend.ai_analysis.claude_client import AI_ANALYSIS_MODELS
from backend.llm.base import LLMMessage, LLMRequest, LLMRole
from backend.llm.catalog import get_model_info, reload_catalog
from backend.llm.opencode_zen_provider import OpenCodeZenProvider

# Modelos que RECHAZAN temperature (deben quedar sin el campo en el body).
NO_TEMP_MODELS = ["claude-sonnet-5", "claude-opus-4-8", "gpt-5.6-sol", "gpt-5.6-terra"]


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
    assert get_model_info("opencode_zen", "glm-5.2").supports_temperature is True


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


def test_ai_selector_ids_resolve_in_catalog_with_matching_family():
    # Guard anti-drift: todo id del selector DEBE existir en catalog.yaml con la
    # misma familia (si no, el provider levanta LLMConfigError en runtime).
    for m in AI_ANALYSIS_MODELS:
        info = get_model_info("opencode_zen", m["id"])
        assert info.family == m["family"], f"{m['id']}: {info.family} != {m['family']}"


def test_disabled_zen_models_excluded_from_selector():
    ids = {m["id"] for m in AI_ANALYSIS_MODELS}
    # gemini-3-flash sigue disabled en Zen → NO debe estar en el selector.
    assert "gemini-3-flash" not in ids
    # gemini-3.5-flash está enabled → SÍ debe estar.
    assert "gemini-3.5-flash" in ids
