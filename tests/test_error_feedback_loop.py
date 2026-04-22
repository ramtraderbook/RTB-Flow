"""
Tests para el feedback loop de errores en el LLM Designer.

Verifica que después de FAIL_VALIDATE, FAIL_PARSE y FAIL_BACKTEST, los errores
se inyectan como mensajes USER sintéticos en el historial de ContextManager,
y que el trim no los descarta.
"""

from __future__ import annotations

import pytest

from backend.generator.llm_designer.context_manager import ContextManager
from backend.generator.llm_designer.models import DesignerConfig
from backend.llm.base import LLMMessage, LLMRole


# ─── Stub mínimo de LLMProvider ───────────────────────────────────────────────


class _StubProvider:
    """Provider fake que solo implementa count_tokens."""

    default_model = "stub-model"

    def count_tokens(self, text: str) -> int:
        # Estimación simple: 1 token ≈ 4 caracteres
        return len(text) // 4


# ─── Fixture ──────────────────────────────────────────────────────────────────


def _make_ctx(max_turns: int = 10, budget: float = 0.9) -> ContextManager:
    cfg = DesignerConfig(
        provider="stub",
        max_context_turns=max_turns,
        context_window_budget=budget,
    )
    return ContextManager(provider=_StubProvider(), designer_config=cfg)


# ─── Tests ────────────────────────────────────────────────────────────────────


class TestInjectErrorFeedback:

    def test_inject_validate_errors_appear_in_history(self):
        """inject_error_feedback añade un mensaje USER con los errores al historial."""
        ctx = _make_ctx()
        ctx.add_user("prompt inicial")
        ctx.add_assistant("---\nname: strat_v1\n")

        errors = [
            "required_conditions[0].indicator 'delta_accum_xyz' not in allowed indicators",
            "optional_conditions[1].module 'foo' is not allowed",
        ]
        ctx.inject_error_feedback(outcome="fail_validate", errors=errors)

        history = ctx.history
        # El último mensaje debe ser USER (el feedback inyectado)
        assert history[-1].role == LLMRole.USER
        content = history[-1].content
        assert "VALIDATION ERRORS" in content
        assert "delta_accum_xyz" in content
        assert "foo" in content
        assert "ALLOWED INDICATORS" in content

    def test_inject_parse_error_prefix(self):
        ctx = _make_ctx()
        ctx.add_user("prompt inicial")
        ctx.inject_error_feedback(outcome="fail_parse", errors=["Unexpected character at line 5"])

        content = ctx.history[-1].content
        assert "PARSE ERROR" in content
        assert "Unexpected character" in content

    def test_inject_backtest_error_prefix(self):
        ctx = _make_ctx()
        ctx.add_user("prompt inicial")
        ctx.inject_error_feedback(outcome="fail_backtest", errors=["KeyError: 'delta_accum_5m_96'"])

        content = ctx.history[-1].content
        assert "BACKTEST ERROR" in content
        assert "KeyError" in content

    def test_inject_empty_errors_is_noop(self):
        ctx = _make_ctx()
        ctx.add_user("prompt inicial")
        length_before = len(ctx.history)
        ctx.inject_error_feedback(outcome="fail_validate", errors=[])
        assert len(ctx.history) == length_before

    def test_injected_message_survives_trim_by_turns(self):
        """El mensaje inyectado al final no es descartado por el trim de max_turns."""
        ctx = _make_ctx(max_turns=2)  # solo 2 turnos = 4 mensajes max

        # Añadir varios pares para forzar trim
        for i in range(5):
            ctx.add_user(f"user {i}")
            ctx.add_assistant(f"assistant {i}")

        # Inyectar feedback (debe quedar al final)
        ctx.inject_error_feedback(
            outcome="fail_validate",
            errors=["indicator 'bad_name' not found"],
        )

        # Forzar trim
        history = ctx.get_history_for_request()

        # El último mensaje debe ser el feedback inyectado
        assert history[-1].role == LLMRole.USER
        assert "VALIDATION ERRORS" in history[-1].content

        # El primer mensaje siempre se preserva
        assert history[0].content == "user 0"

    def test_injected_message_numbered_list(self):
        """Los errores se numeran en el mensaje."""
        ctx = _make_ctx()
        ctx.add_user("prompt inicial")
        errors = ["error A", "error B", "error C"]
        ctx.inject_error_feedback(outcome="fail_validate", errors=errors)

        content = ctx.history[-1].content
        assert "1. error A" in content
        assert "2. error B" in content
        assert "3. error C" in content

    def test_iteration2_prompt_includes_error_block(self):
        """Simula el flujo: iteración 1 falla → historial de iteración 2 incluye el error."""
        ctx = _make_ctx()

        # Iteración 1: prompt enviado + respuesta del LLM + error feedback inyectado
        first_user_msg = "Design a scalping strategy using ALLOWED INDICATORS..."
        ctx.add_user(first_user_msg)
        ctx.add_assistant("---\nname: bad_strat\ndirection: long\n")

        validate_errors = [
            "required_conditions[0].indicator 'ghost_indicator_5m' not found in allowed indicators for module 'orderflow'",
            "required_conditions[1].indicator 'made_up_signal_1h' not found in allowed indicators for module 'general'",
        ]
        ctx.inject_error_feedback(outcome="fail_validate", errors=validate_errors)

        # Iteración 2: llamar get_history_for_request() para obtener el historial
        history = ctx.get_history_for_request()

        # El historial debe contener el mensaje de error como penúltimo mensaje USER
        error_messages = [m for m in history if "VALIDATION ERRORS" in m.content]
        assert len(error_messages) == 1, "Debe haber exactamente un mensaje de error en el historial"

        error_content = error_messages[0].content
        assert "ghost_indicator_5m" in error_content
        assert "made_up_signal_1h" in error_content
        assert "ALLOWED INDICATORS" in error_content
        assert "Do not invent new indicator names" in error_content


class TestTrimProtectsLastMessages:

    def test_trim_token_budget_preserves_last_two(self):
        """El trim por tokens no descarta los últimos 2 mensajes."""
        ctx = _make_ctx(budget=0.001)  # budget mínimo para forzar trim

        ctx.add_user("primer mensaje — " + "x" * 50)  # ancla
        for i in range(4):
            ctx.add_user(f"user medio {i} " + "y" * 100)
            ctx.add_assistant(f"assistant medio {i} " + "z" * 100)

        # Inyectar feedback al final
        ctx.inject_error_feedback(
            outcome="fail_validate",
            errors=["indicator 'nonexistent' not allowed"],
        )

        # Forzar trim
        history = ctx.get_history_for_request(system_prompt="system")

        # Siempre primer mensaje preservado
        assert "primer mensaje" in history[0].content
        # Último mensaje = feedback inyectado
        assert "VALIDATION ERRORS" in history[-1].content
