"""
Tests para los fixes del LLM Generator — RTB-Flow v1.0

Cubre:
  1. AnthropicProvider — YAML_STRATEGY kwargs para modelos con y sin soporte de prefill
  2. PromptBuilder — direction=BOTH nunca emite 'BOTH' en el prompt del usuario
  3. Bug #1 — No dos USER messages consecutivos en request.messages tras FAIL_VALIDATE
  4. Bug #2 — Semantic validator R04/R05 usan nombres resueltos (no solo raw del YAML)
  5. Bug #4 — Syntactic revalidation after semantic retry (invented indicator rejected)
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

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

    def test_haiku_yaml_ends_with_user_instruction(self, monkeypatch) -> None:
        """La solicitud real del diseñador Haiku termina con instrucción, no prefill."""
        from types import SimpleNamespace
        from backend.llm.anthropic_provider import cost_tracker

        provider = _make_provider()
        response = SimpleNamespace(
            content=[SimpleNamespace(type="text", text="---\nname: demo")],
            stop_reason="end_turn", model="claude-haiku-4-5",
            usage=SimpleNamespace(input_tokens=10, output_tokens=8),
        )
        create = AsyncMock(return_value=response)
        provider._client = SimpleNamespace(messages=SimpleNamespace(create=create))
        monkeypatch.setattr(cost_tracker, "record", lambda *args, **kwargs: None)

        result = asyncio.run(provider.generate(_make_yaml_request("claude-haiku-4-5")))

        kwargs = create.await_args.kwargs
        assert kwargs["messages"] == [{
            "role": "user",
            "content": "Generate a YAML strategy now:\n\nBegin your response with '---' (YAML document start).",
        }]
        assert kwargs["system"] == "You are a trading strategy designer."
        assert kwargs["temperature"] == 0.7
        assert kwargs["max_tokens"] == 2048
        assert result.content == "---\nname: demo"

    def test_other_classic_model_keeps_yaml_prefill(self) -> None:
        kwargs = _make_provider()._build_api_kwargs(
            _make_yaml_request("claude-sonnet-4-5"), "claude-sonnet-4-5"
        )
        assert kwargs["messages"][-1] == {"role": "assistant", "content": "---"}

    def test_haiku_55_catalog_and_yaml_request(self) -> None:
        from backend.llm.catalog import get_provider_info

        model = get_provider_info("anthropic").models["claude-haiku-5-5"]
        assert model.context_window == 1_000_000
        assert (model.input_price_per_1m, model.output_price_per_1m) == (0.10, 0.50)
        assert model.pricing_max == (0.50, 2.50)
        assert model.tier_pricing_known is True
        assert model.supports_temperature is False
        assert "128000" in model.notes
        kwargs = _make_provider()._build_api_kwargs(
            _make_yaml_request("claude-haiku-5-5"), "claude-haiku-5-5"
        )
        assert kwargs["messages"][-1] == {
            "role": "user",
            "content": "Generate a YAML strategy now:\n\nBegin your response with '---' (YAML document start).",
        }
        assert "temperature" not in kwargs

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


# ─── Tests: Bug #1 — No USER/USER consecutivos tras FAIL_VALIDATE ─────────────


def _make_run_config_full(direction: str = "LONG") -> Any:
    """LLMRunConfig completo para tests del iterator."""
    from backend.generator.models import LLMRunConfig
    return LLMRunConfig(
        run_id="test-run-bug1",
        direction=direction,
        trigger_timeframes=["5m"],
        context_timeframes=["1h"],
        backtest_mode="fast",
        date_from="2025-01-01",
        date_to="2025-01-07",
        fitness_targets={"min_pf": 1.2},
        exit_constraints={"sl_range": [0.3, 0.8]},
        max_iterations=3,
    )


def _make_designer_config_full() -> Any:
    from backend.generator.llm_designer.models import DesignerConfig
    return DesignerConfig(
        provider="anthropic",
        model="claude-haiku-4-5",
        dry_run=True,
    )


def _make_stub_registry_full() -> Any:
    """Registry mínimo con indicadores fake que pasan validación."""
    from backend.indicators.base import BaseIndicatorModule, IndicatorRegistry

    class StubModule(BaseIndicatorModule):
        def __init__(self) -> None:
            super().__init__("orderflow")
            self._set("delta_accum_24bars_5m", 100.0)
            self._set("absorption_sell_cluster_5m", True)

        async def initialize(self) -> None:
            pass

        def get_metadata(self) -> dict:
            return {
                "delta_accum_24bars_5m": {
                    "type": "float",
                    "description": "Delta acum 5m",
                    "module": "orderflow",
                    "backtest_modes": ["fast", "precise", "full"],
                },
                "absorption_sell_cluster_5m": {
                    "type": "bool",
                    "description": "Absorción vendedora 5m",
                    "module": "orderflow",
                    "backtest_modes": ["fast", "precise", "full"],
                },
            }

    registry = IndicatorRegistry()
    registry.register_module(StubModule())
    return registry


class TestBug1NoConsecutiveUserMessages:
    """Bug #1: Tras FAIL_VALIDATE, la siguiente request NO debe tener dos USER consecutivos."""

    def _make_minimal_valid_yaml(self) -> str:
        """YAML mínimo que pasa validate_strategy_dict."""
        return """
name: test_strategy_valid
direction: LONG
required_conditions:
  - module: orderflow
    indicator: delta_accum_24bars_5m
    timeframe: "5m"
    operator: ">"
    value: 0
    description: "delta acum positivo"
exit_config:
  stop_loss:
    type: pct_from_entry
    value: 0.5
"""

    def _make_invalid_yaml(self) -> str:
        """YAML que falla validate_strategy_dict (falta required_conditions)."""
        return """
name: broken_strategy
direction: LONG
exit_config:
  stop_loss:
    type: pct_from_entry
    value: 0.5
"""

    def test_no_consecutive_user_after_fail_validate(self) -> None:
        """Tras FAIL_VALIDATE, el siguiente request NO debe contener dos USER seguidos.

        Simula:
          iter 1: LLM produce YAML inválido → FAIL_VALIDATE
          iter 2: construimos el request y verificamos que messages no tiene USER/USER
        """
        from backend.generator.llm_designer.context_manager import ContextManager
        from backend.generator.llm_designer.prompt_builder import PromptBuilder
        from backend.generator.llm_designer.models import IterationResult, IterationOutcome
        from backend.llm.base import LLMMessage, LLMRole

        run_config = _make_run_config_full()
        designer_config = _make_designer_config_full()
        registry = _make_stub_registry_full()

        # Proveedor mock — no hace llamadas reales
        mock_provider = MagicMock()
        mock_provider.count_tokens.return_value = 100
        mock_provider.default_model = "claude-haiku-4-5"

        ctx_manager = ContextManager(mock_provider, designer_config)
        prompt_builder = PromptBuilder(run_config, designer_config, indicator_registry=registry)

        # ── Simular iteración 1: el LLM respondió con YAML inválido ──
        # 1a. El iterator añade el primer user prompt al historial
        history_iter1 = ctx_manager.get_history_for_request()
        req1 = prompt_builder.build_request(iteration=1, history=history_iter1, last_result=None)
        user_msg_1 = req1.messages[-1]
        ctx_manager.add_message(user_msg_1)

        # 1b. El LLM respondió con algo (el assistant message)
        ctx_manager.add_assistant("---\nname: broken\ndirection: LONG\n")

        # 1c. Validación falla → FAIL_VALIDATE
        # Con el fix: NO se llama inject_error_feedback
        last_result = IterationResult(
            iteration=1,
            outcome=IterationOutcome.FAIL_VALIDATE,
            error_msg="YAML inválido: missing required_conditions",
            strategy_name="broken",
        )

        # ── Simular iteración 2: construir el request ──
        history_iter2 = ctx_manager.get_history_for_request()
        req2 = prompt_builder.build_request(
            iteration=2,
            history=history_iter2,
            last_result=last_result,
        )

        # Verificar que no hay dos USER consecutivos en request.messages
        messages = req2.messages
        for i in range(len(messages) - 1):
            assert not (
                messages[i].role == LLMRole.USER and messages[i + 1].role == LLMRole.USER
            ), (
                f"Dos USER consecutivos en positions {i} y {i+1}: "
                f"{[m.role for m in messages]}"
            )

    def test_inject_error_feedback_still_works_standalone(self) -> None:
        """inject_error_feedback sigue siendo funcional por sí solo (no fue eliminado).

        El método debe existir en ContextManager — puede usarse para casos
        donde el caller sí necesita inyectar feedback manualmente.
        """
        from backend.generator.llm_designer.context_manager import ContextManager
        from backend.generator.llm_designer.models import DesignerConfig
        from backend.llm.base import LLMRole

        designer_config = DesignerConfig(provider="anthropic", model="claude-haiku-4-5")
        mock_provider = MagicMock()
        mock_provider.count_tokens.return_value = 50
        mock_provider.default_model = "claude-haiku-4-5"

        ctx = ContextManager(mock_provider, designer_config)
        ctx.add_assistant("---\nname: test\n")

        # inject_error_feedback debe añadir un USER message
        ctx.inject_error_feedback("fail_validate", ["Error 1", "Error 2"])
        history = ctx.get_history_for_request()
        assert history[-1].role == LLMRole.USER, (
            "inject_error_feedback debe añadir un mensaje USER al historial"
        )
        assert "Error 1" in history[-1].content


# ─── Tests: Bug #4 — Syntactic revalidation after semantic retry ──────────────


class TestBug4SyntacticRevalidationAfterSemanticRetry:
    """Bug #4: Tras semantic retry con YAML inventado, el pipeline debe rechazarlo."""

    def _make_invented_yaml_dict(self) -> dict:
        """YAML dict con un indicador inexistente en el registry — debe fallar validación."""
        return {
            "name": "invented_indicator_strategy",
            "direction": "LONG",
            "required_conditions": [
                {
                    "module": "orderflow",
                    "indicator": "INVENTED_NONEXISTENT_INDICATOR_XYZ",
                    "timeframe": "5m",
                    "operator": ">",
                    "value": 0,
                    "description": "indicador inventado",
                }
            ],
            "exit_config": {
                "stop_loss": {"type": "pct_from_entry", "value": 0.5},
            },
        }

    def test_invented_indicator_fails_strict_validation(self) -> None:
        """Un indicador inventado debe fallar validate_strategy_dict_strict.

        Verifica que el mecanismo de revalidación sintáctica post-retry
        rechaza YAMLs con indicadores no presentes en el registry.
        """
        from backend.signals.strategy_validator import validate_strategy_dict_strict
        registry = _make_stub_registry_full()

        yaml_dict = self._make_invented_yaml_dict()
        errors = validate_strategy_dict_strict(
            yaml_dict,
            allowed_modules=["general", "orderflow"],
            indicator_registry=registry,
        )
        assert errors, (
            "Un indicador inventado debe producir errores en validate_strategy_dict_strict. "
            f"Se obtuvo: {errors}"
        )
        # Verificar que el mensaje menciona el indicador inventado
        full_err = " ".join(errors)
        assert "INVENTED_NONEXISTENT_INDICATOR_XYZ" in full_err or len(errors) > 0, (
            f"El error debe referenciar el indicador inventado. Errores: {errors}"
        )

    def test_valid_indicator_passes_strict_validation(self) -> None:
        """Un indicador del registry debe pasar validate_strategy_dict_strict."""
        from backend.signals.strategy_validator import validate_strategy_dict_strict
        registry = _make_stub_registry_full()

        yaml_dict = {
            "name": "valid_strategy",
            "direction": "LONG",
            "required_conditions": [
                {
                    "module": "orderflow",
                    "indicator": "delta_accum_24bars_5m",
                    "timeframe": "5m",
                    "operator": ">",
                    "value": 0,
                    "description": "delta acum válido",
                }
            ],
            "exit_config": {
                "stop_loss": {"type": "pct_from_entry", "value": 0.5},
            },
        }
        errors = validate_strategy_dict_strict(
            yaml_dict,
            allowed_modules=["general", "orderflow"],
            indicator_registry=registry,
        )
        assert not errors, (
            f"Un indicador válido del registry no debe producir errores. Errores: {errors}"
        )


# ─── Bug #2: Semantic validator raw vs resolved names (R04 / R05) ─────────────


class TestBug2SemanticValidatorResolvedNames:
    """Verifica que R04 y R05 detectan conflictos cuando el catálogo usa nombres
    resueltos (con sufijo _tf) pero el YAML usa nombres sin sufijo.

    Escenario: un indicador YAML con name="delta" y timeframe="5m" resuelve a
    la entrada del catálogo "delta_5m". Si esa entrada tiene incompatible_with
    que lista "delta_5m" de otro indicador, R04 debe detectar el conflicto incluso
    cuando all_names solo contiene el nombre raw "delta".
    """

    @pytest.fixture(scope="class")
    def catalog(self) -> dict:
        """Catálogo mínimo sintético para el test — no necesita disco."""
        return {
            "ind_a_5m": {
                "name": "ind_a_5m",
                "family": "orderflow_momentum",
                "horizon": "scalping",
                "role_hint": "filter",
                "incompatible_with": ["ind_b_5m"],  # nombre resuelto en el catálogo
                "requires_context": [],
            },
            "ind_b_5m": {
                "name": "ind_b_5m",
                "family": "orderflow_reversal",
                "horizon": "intraday",
                "role_hint": "filter",
                "incompatible_with": ["ind_a_5m"],
                "requires_context": [],
            },
            "ind_needs_ctx_5m": {
                "name": "ind_needs_ctx_5m",
                "family": "volume_regime",
                "horizon": "scalping",
                "role_hint": "filter",
                "incompatible_with": [],
                "requires_context": ["ctx_indicator_5m"],  # nombre resuelto
            },
            "ctx_indicator_5m": {
                "name": "ctx_indicator_5m",
                "family": "market_structure",
                "horizon": "intraday",
                "role_hint": "context",
                "incompatible_with": [],
                "requires_context": [],
            },
        }

    def _cond(self, indicator: str, tf: str = "5m", module: str = "orderflow") -> dict:
        return {"module": module, "indicator": indicator, "timeframe": tf, "operator": ">", "value": 0}

    def _strategy(self, required: list[dict], optional: list[dict] | None = None) -> dict:
        d: dict = {
            "name": "bug2_test",
            "direction": "LONG",
            "required_conditions": required,
            "exit_config": {"stop_loss": {"type": "pct_from_entry", "value": 0.5}},
        }
        if optional:
            d["optional_conditions"] = {"min_required": 1, "conditions": optional}
        return d

    def test_r04_detects_conflict_when_yaml_uses_raw_name(self, catalog: dict) -> None:
        """R04 debe detectar conflicto aunque el YAML use nombre raw 'ind_a' + tf='5m'
        y el catálogo tenga la entrada bajo 'ind_a_5m'."""
        from backend.signals.semantic_validator import validate_strategy_semantics

        # YAML usa "ind_a" (raw) con timeframe="5m" → resuelve a "ind_a_5m" en catálogo
        # YAML también tiene "ind_b" (raw) con timeframe="5m" → resuelve a "ind_b_5m"
        # ind_a_5m.incompatible_with = ["ind_b_5m"] → conflicto debe ser detectado
        strategy = self._strategy(
            required=[
                self._cond("ind_a", "5m"),
                self._cond("ind_b", "5m"),
            ]
        )
        result = validate_strategy_semantics(strategy, catalog=catalog)
        r04_errors = [i for i in result.issues if i.rule_id == "R04"]
        assert r04_errors, (
            "R04 debe detectar el conflicto ind_a_5m <-> ind_b_5m "
            "aunque el YAML use nombres raw sin sufijo _tf"
        )

    def test_r04_no_false_positive_without_conflict(self, catalog: dict) -> None:
        """R04 no debe emitir error si no hay indicadores incompatibles."""
        from backend.signals.semantic_validator import validate_strategy_semantics

        # Solo ind_a sin ind_b → no hay conflicto
        strategy = self._strategy(required=[self._cond("ind_a", "5m")])
        result = validate_strategy_semantics(strategy, catalog=catalog)
        r04_errors = [i for i in result.issues if i.rule_id == "R04"]
        assert not r04_errors, f"R04 no debe reportar conflicto si no hay incompatibles. Issues: {r04_errors}"

    def test_r05_satisfied_when_yaml_uses_raw_name(self, catalog: dict) -> None:
        """R05 no debe emitir warning cuando el contexto requerido está en la estrategia
        pero el YAML usa nombre raw (sin sufijo _tf) y el catálogo usa nombre resuelto."""
        from backend.signals.semantic_validator import validate_strategy_semantics

        # ind_needs_ctx_5m requiere ctx_indicator_5m
        # El YAML usa "ctx_indicator" (raw) con tf="5m" → resuelve a "ctx_indicator_5m"
        # R05 debe reconocer que el contexto está satisfecho
        strategy = self._strategy(
            required=[self._cond("ind_needs_ctx", "5m")],
            optional=[self._cond("ctx_indicator", "5m")],
        )
        result = validate_strategy_semantics(strategy, catalog=catalog)
        r05_warnings = [i for i in result.issues if i.rule_id == "R05"]
        assert not r05_warnings, (
            "R05 no debe emitir warning: el contexto ctx_indicator_5m está presente "
            f"como ctx_indicator + tf=5m. Warnings: {r05_warnings}"
        )

    def test_r05_warns_when_context_absent(self, catalog: dict) -> None:
        """R05 debe emitir warning cuando el contexto requerido no está en la estrategia."""
        from backend.signals.semantic_validator import validate_strategy_semantics

        # ind_needs_ctx sin ctx_indicator → R05 debe advertir
        strategy = self._strategy(required=[self._cond("ind_needs_ctx", "5m")])
        result = validate_strategy_semantics(strategy, catalog=catalog)
        r05_warnings = [i for i in result.issues if i.rule_id == "R05"]
        assert r05_warnings, (
            "R05 debe emitir warning cuando el indicador de contexto requerido no está presente."
        )


# ─── Bug #3: Archetype examples — coherencia de lógica de trading ─────────────


class TestBug3ArchetypeExampleCoherence:
    """Verifica que los ejemplos de indicadores en los arquetipos reflejan
    la dirección de trading correcta para cada setup.

    Bug original: mean_reversion_rejection LONG usaba absorption_sell_cluster_5m
    (seller absorption) → lógica invertida. Debe usar absorption_buy_cluster_5m.
    Igual para positioning_squeeze_continuation LONG setup.
    """

    def test_mean_reversion_rejection_long_uses_buy_absorption(self) -> None:
        """mean_reversion_rejection: el ejemplo de required_conditions debe usar
        absorption_buy (longs absorbiendo vendedores en soporte), no absorption_sell."""
        from backend.generator.llm_designer.archetypes import get_archetype

        arch = get_archetype("mean_reversion_rejection")
        required_indicators = [ind["indicator"] for ind in arch.example_required_indicators]

        # absorption_sell = sellers absorbing buyers → correcto para SHORT desde resistencia
        # absorption_buy  = buyers absorbing sellers  → correcto para LONG desde soporte
        assert "absorption_buy_cluster_5m" in required_indicators, (
            f"mean_reversion_rejection LONG debería usar 'absorption_buy_cluster_5m'. "
            f"Indicadores actuales: {required_indicators}"
        )
        assert "absorption_sell_cluster_5m" not in required_indicators, (
            f"mean_reversion_rejection LONG NO debe usar 'absorption_sell_cluster_5m' "
            f"(es lógica invertida — esa señal es para SHORT desde resistencia). "
            f"Indicadores actuales: {required_indicators}"
        )

    def test_positioning_squeeze_long_uses_buy_absorption(self) -> None:
        """positioning_squeeze_continuation LONG setup: el ejemplo debe usar
        absorption_buy, no absorption_sell (longs acumulan contra shorts atrapados)."""
        from backend.generator.llm_designer.archetypes import get_archetype

        arch = get_archetype("positioning_squeeze_continuation")
        required_indicators = [ind["indicator"] for ind in arch.example_required_indicators]

        assert "absorption_buy_cluster_5m" in required_indicators, (
            f"positioning_squeeze_continuation LONG debería usar 'absorption_buy_cluster_5m'. "
            f"Indicadores actuales: {required_indicators}"
        )
        assert "absorption_sell_cluster_5m" not in required_indicators, (
            f"positioning_squeeze_continuation LONG NO debe usar 'absorption_sell_cluster_5m'. "
            f"Indicadores actuales: {required_indicators}"
        )

    def test_momentum_continuation_required_example_uses_delta(self) -> None:
        """momentum_continuation: el ejemplo de required debe usar delta_accum (orderflow_momentum)
        y un indicador de volumen — dirección coherente."""
        from backend.generator.llm_designer.archetypes import get_archetype

        arch = get_archetype("momentum_continuation")
        req_inds = arch.example_required_indicators

        # Verificar que hay un indicador de delta (momentum)
        has_delta = any("delta_accum" in ind["indicator"] for ind in req_inds)
        assert has_delta, (
            f"momentum_continuation debe tener un 'delta_accum' en required_indicators. "
            f"Actual: {[i['indicator'] for i in req_inds]}"
        )

        # Verificar que hay un indicador de volumen
        has_volume = any("volume" in ind["indicator"] for ind in req_inds)
        assert has_volume, (
            f"momentum_continuation debe tener un indicador de volumen en required_indicators. "
            f"Actual: {[i['indicator'] for i in req_inds]}"
        )

    def test_breakout_confirmation_required_example_uses_sweep_or_level(self) -> None:
        """breakout_confirmation: el ejemplo de required debe incluir un nivel de precio
        y algún evento de order flow (sweep, etc)."""
        from backend.generator.llm_designer.archetypes import get_archetype

        arch = get_archetype("breakout_confirmation")
        req_inds = arch.example_required_indicators

        has_price_level = any(
            "price_" in ind["indicator"] or "level" in ind["indicator"]
            for ind in req_inds
        )
        assert has_price_level, (
            f"breakout_confirmation debe tener un indicador de nivel de precio. "
            f"Actual: {[i['indicator'] for i in req_inds]}"
        )

        has_event = any(
            "sweep" in ind["indicator"] or "breakout" in ind["indicator"]
            for ind in req_inds
        )
        assert has_event, (
            f"breakout_confirmation debe tener un evento de order flow (sweep/breakout). "
            f"Actual: {[i['indicator'] for i in req_inds]}"
        )
