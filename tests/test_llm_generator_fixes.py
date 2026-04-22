"""
Tests para los fixes del LLM Generator — RTB-Flow v1.0

Cubre:
  1. AnthropicProvider — YAML_STRATEGY kwargs para modelos con y sin soporte de prefill
  2. PromptBuilder — direction=BOTH nunca emite 'BOTH' en el prompt del usuario
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from backend.llm.anthropic_provider import AnthropicProvider, _MODELS_NO_PREFILL
from backend.llm.base import LLMMessage, LLMRequest, LLMRole, ResponseFormat


# ─── Helpers ──────────────────────────────────────────────────────────────────


def _make_yaml_request(model: str) -> LLMRequest:
    """Crea un LLMRequest mínimo con ResponseFormat.YAML_STRATEGY."""
    return LLMRequest(
        system_prompt="You are a trading strategy designer.",
        messages=[LLMMessage(role=LLMRole.USER, content="Generate a YAML strategy now:")],
        model=model,
        temperature=0.7,
        max_tokens=2048,
        response_format=ResponseFormat.YAML_STRATEGY,
    )


def _make_provider() -> AnthropicProvider:
    """Instancia AnthropicProvider con api_key dummy (no hace llamadas reales)."""
    return AnthropicProvider(api_key="sk-ant-test-dummy-key")


# ─── Tests: Anthropic prefill ─────────────────────────────────────────────────


class TestAnthropicPrefill:
    """Verifica que el assistant prefill se omite para modelos que lo rechazan."""

    def test_no_prefill_set_contains_sonnet_4_6(self) -> None:
        """claude-sonnet-4-6 debe estar en _MODELS_NO_PREFILL."""
        assert "claude-sonnet-4-6" in _MODELS_NO_PREFILL

    def test_sonnet_4_6_yaml_does_not_add_assistant_message(self) -> None:
        """Para claude-sonnet-4-6, YAML_STRATEGY NO debe añadir mensaje assistant."""
        provider = _make_provider()
        request = _make_yaml_request("claude-sonnet-4-6")
        kwargs = provider._build_api_kwargs(request, "claude-sonnet-4-6")

        messages = kwargs["messages"]
        roles = [m["role"] for m in messages]
        # El último mensaje NUNCA debe ser "assistant" para modelos sin prefill
        assert roles[-1] != "assistant", (
            "claude-sonnet-4-6 no soporta prefill, el último mensaje debe ser 'user'"
        )
        # No debe haber ningún mensaje con role=assistant
        assert "assistant" not in roles, (
            "No debe haber mensajes assistant para modelos sin prefill"
        )

    def test_sonnet_4_6_yaml_injects_yaml_start_instruction(self) -> None:
        """Para claude-sonnet-4-6, el último user message debe incluir la instrucción YAML."""
        provider = _make_provider()
        request = _make_yaml_request("claude-sonnet-4-6")
        kwargs = provider._build_api_kwargs(request, "claude-sonnet-4-6")

        last_user = kwargs["messages"][-1]
        assert last_user["role"] == "user"
        assert "---" in last_user["content"], (
            "El mensaje de usuario debe incluir instrucción para comenzar con '---'"
        )

    def test_haiku_yaml_uses_classic_prefill(self) -> None:
        """Para claude-haiku-4-5 (no en _MODELS_NO_PREFILL), debe usar assistant prefill."""
        provider = _make_provider()
        request = _make_yaml_request("claude-haiku-4-5")
        kwargs = provider._build_api_kwargs(request, "claude-haiku-4-5")

        messages = kwargs["messages"]
        last = messages[-1]
        assert last["role"] == "assistant", (
            "claude-haiku-4-5 sí soporta prefill, el último mensaje debe ser 'assistant'"
        )
        assert last["content"] == "---", (
            "El mensaje de prefill debe contener '---'"
        )

    def test_text_format_no_assistant_message(self) -> None:
        """Para ResponseFormat.TEXT, no debe haber prefill independientemente del modelo."""
        provider = _make_provider()
        request = LLMRequest(
            system_prompt="Test",
            messages=[LLMMessage(role=LLMRole.USER, content="hello")],
            model="claude-sonnet-4-6",
            response_format=ResponseFormat.TEXT,
        )
        kwargs = provider._build_api_kwargs(request, "claude-sonnet-4-6")
        roles = [m["role"] for m in kwargs["messages"]]
        assert "assistant" not in roles


# ─── Tests: direction=BOTH en PromptBuilder ───────────────────────────────────


class TestPromptBuilderDirection:
    """Verifica que direction=BOTH nunca produce 'BOTH' en el prompt enviado al LLM."""

    def _make_run_config(self, direction: str) -> Any:
        """Crea un LLMRunConfig mínimo para tests."""
        from backend.generator.models import LLMRunConfig
        return LLMRunConfig(
            run_id="test-run-001",
            direction=direction,
            trigger_timeframes=["5m"],
            context_timeframes=["1h"],
            backtest_mode="fast",
            date_from="2025-01-01",
            date_to="2025-01-07",
            fitness_targets={"min_pf": 1.2},
            exit_constraints={"sl_range": [0.3, 0.8]},
            max_iterations=5,
        )

    def _make_designer_config(self) -> Any:
        from backend.generator.llm_designer.models import DesignerConfig
        return DesignerConfig(
            provider="anthropic",
            model="claude-haiku-4-5",
        )

    def _make_stub_registry(self) -> Any:
        """Registry mínimo con un indicador fake."""
        from backend.indicators.base import BaseIndicatorModule, IndicatorRegistry

        class StubModule(BaseIndicatorModule):
            def __init__(self) -> None:
                super().__init__("orderflow")
                self._set("delta_5m", 0.0)

            async def initialize(self) -> None:
                pass

            def get_metadata(self) -> dict:
                return {
                    "delta_5m": {
                        "type": "float",
                        "description": "Delta 5m",
                        "module": "orderflow",
                        "backtest_modes": ["fast", "precise", "full"],
                    }
                }

        registry = IndicatorRegistry()
        registry.register_module(StubModule())
        return registry

    @pytest.mark.parametrize("_trial", range(10))
    def test_both_direction_never_emits_both_in_prompt(self, _trial: int) -> None:
        """Con direction=BOTH, el texto del user prompt nunca debe contener 'direction: BOTH'."""
        from backend.generator.llm_designer.prompt_builder import PromptBuilder

        run_config = self._make_run_config("BOTH")
        designer_config = self._make_designer_config()
        registry = self._make_stub_registry()

        builder = PromptBuilder(run_config, designer_config, indicator_registry=registry)
        request = builder.build_request(iteration=1, history=[])

        # Buscar el último mensaje de usuario
        user_msgs = [m for m in request.messages if m.role == LLMRole.USER]
        assert user_msgs, "Debe haber al menos un mensaje de usuario"
        full_text = "\n".join(m.content for m in user_msgs)

        # Verificar que el prompt no instruye al modelo a emitir "BOTH"
        assert "direction: BOTH" not in full_text.upper().replace(" ", ""), (
            f"El prompt NO debe instruir direction: BOTH. Texto: {full_text[:300]}"
        )
        assert "BOTH" not in full_text.split("**Dirección**:")[1][:20] if "**Dirección**:" in full_text else True, (
            "La línea de dirección en el prompt no debe contener BOTH"
        )

    def test_both_resolves_to_long_or_short_only(self) -> None:
        """_resolve_direction con BOTH debe retornar solo LONG o SHORT."""
        from backend.generator.llm_designer.prompt_builder import PromptBuilder

        run_config = self._make_run_config("BOTH")
        designer_config = self._make_designer_config()
        registry = self._make_stub_registry()
        builder = PromptBuilder(run_config, designer_config, indicator_registry=registry)

        results = {builder._resolve_direction() for _ in range(100)}
        assert results.issubset({"LONG", "SHORT"}), (
            f"_resolve_direction solo debe retornar LONG o SHORT, obtuvo: {results}"
        )
        # Con 100 intentos, estadísticamente ambos deben aparecer
        assert "LONG" in results and "SHORT" in results, (
            "Con 100 intentos, esperamos ver ambos LONG y SHORT (distribución random)"
        )

    def test_long_direction_preserved(self) -> None:
        """Con direction=LONG, el prompt debe decir LONG exactamente."""
        from backend.generator.llm_designer.prompt_builder import PromptBuilder

        run_config = self._make_run_config("LONG")
        designer_config = self._make_designer_config()
        registry = self._make_stub_registry()
        builder = PromptBuilder(run_config, designer_config, indicator_registry=registry)

        assert builder._resolve_direction() == "LONG"

    def test_short_direction_preserved(self) -> None:
        """Con direction=SHORT, el prompt debe decir SHORT exactamente."""
        from backend.generator.llm_designer.prompt_builder import PromptBuilder

        run_config = self._make_run_config("SHORT")
        designer_config = self._make_designer_config()
        registry = self._make_stub_registry()
        builder = PromptBuilder(run_config, designer_config, indicator_registry=registry)

        assert builder._resolve_direction() == "SHORT"
