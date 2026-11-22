"""
Tests de integración — Pipeline semántico en el generador LLM.

Verifica que:
  1. Pipeline acepta estrategia semánticamente válida (LLM mock retorna YAML válido).
  2. Pipeline reintenta si el LLM retorna YAML inválido semánticamente, y acepta al retry.
  3. Pipeline rechaza definitivamente tras 3 fallos semánticos (2 reintentos agotados).

Todos los tests usan providers mock: no hacen llamadas LLM reales.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml

# ─── YAML de estrategia válida para momentum_continuation ─────────────────────
# Usamos nombres de indicadores del catálogo semántico real.
# Para los tests no necesitamos que los indicadores existan en el IndicatorRegistry
# (usamos validate_strategy_dict sin registry en los mocks).

# `context_invalidation: false` en los fixtures no es incidental: LLMRunConfig defaultea
# esa key a política "deny" (models.py::default_llm_exit_constraints), y el iterator la
# enforcea (exit_policy.apply_exit_policy). Un fixture con `true` sería rechazado con
# FAIL_VALIDATE antes de llegar a la validación semántica que estos tests ejercitan.
_VALID_YAML_MOMENTUM = """\
name: test_momentum_valid
direction: LONG
required_conditions:
  - module: orderflow
    indicator: delta_accum_24bars_5m
    operator: ">"
    value: 0
    description: Delta acum 8h 5m positivo
  - module: general
    indicator: price_above_vwap_session
    operator: "=="
    value: true
    description: Precio sobre VWAP sesion (ancla estructural selectiva)
optional_conditions:
  min_required: 1
  conditions:
    - module: general
      indicator: volume_5m_regime
      operator: "=="
      value: "HIGH"
      description: Volumen alto (soporte, no required)
exit_config:
  stop_loss:
    type: pct_from_entry
    value: 0.5
  take_profit:
    tp1_pct: 0.8
  tp1_close_pct: 100
  context_invalidation: false
  max_hold_seconds: 7200
"""

# YAML semánticamente inválido: usa role_hint=trigger en required_conditions
# y no tiene horizon scalping/intraday (simulamos el fallo R01)
# En la práctica usamos indicadores que el validador marcará como inválidos.
# Para el test, parcheamos el validador.

_INVALID_YAML_SEMANTIC = """\
name: test_momentum_invalid
direction: LONG
required_conditions:
  - module: orderflow
    indicator: delta_accum_24bars_5m
    operator: ">"
    value: 0
    description: Placeholder para forzar fallo semantico
exit_config:
  stop_loss:
    sl_pct: 0.5
  context_invalidation: false
  max_hold_seconds: 1800
"""


# ─── Mock de LLMProvider ──────────────────────────────────────────────────────


@dataclass
class _FakeUsage:
    prompt_tokens: int = 100
    completion_tokens: int = 200
    estimated_cost_usd: float = 0.001


@dataclass
class _FakeResponse:
    content: str
    usage: _FakeUsage = field(default_factory=_FakeUsage)
    latency_ms: float = 50.0
    # Mirrors LLMResponse.reasoning (chain-of-thought trace); the iterator reads
    # response.reasoning, so the fake must carry it to match the real contract.
    reasoning: str = ""


class _MockProvider:
    """Provider mock que retorna respuestas predefinidas en secuencia."""

    default_model = "mock-model"

    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self._call_count = 0

    async def generate(self, request: Any) -> _FakeResponse:
        if self._call_count < len(self._responses):
            content = self._responses[self._call_count]
        else:
            content = self._responses[-1]  # repetir última
        self._call_count += 1
        return _FakeResponse(content=content, usage=_FakeUsage())

    def count_tokens(self, text: str) -> int:
        return len(text) // 4


# ─── Helpers ──────────────────────────────────────────────────────────────────


def _make_run_config(archetype: str = "momentum_continuation") -> Any:
    from backend.generator.models import LLMRunConfig
    cfg = LLMRunConfig(
        run_id="test-run-001",
        direction="LONG",
        trigger_timeframes=["5m"],
        context_timeframes=["4h"],
        backtest_mode="fast",
        date_from="2025-01-01",
        date_to="2025-01-10",
        max_iterations=1,
        indicator_filters={"modules": ["orderflow", "general"]},
        archetype=archetype,
    )
    return cfg


def _make_designer_config() -> Any:
    from backend.generator.llm_designer.models import DesignerConfig
    return DesignerConfig(
        provider="mock",
        model="mock-model",
        dry_run=True,  # Dry run para no necesitar backtest real
    )


def _make_storage() -> Any:
    """Retorna un storage mock que absorbe todas las llamadas."""
    storage = AsyncMock()
    storage.save_llm_iteration = AsyncMock()
    storage.upsert_llm_iteration_early = AsyncMock()
    storage.update_run_stats = AsyncMock()
    storage.mark_run_completed = AsyncMock()
    return storage


# ─── Test 1: Pipeline acepta estrategia semánticamente válida ──────────────────


class TestSemanticPipelineAcceptsValidStrategy:
    """El pipeline acepta una estrategia semánticamente válida sin reintentos."""

    def test_valid_strategy_accepted(self) -> None:
        """LLM retorna YAML válido → pipeline lo acepta sin rechazos semánticos."""
        from backend.generator.llm_designer.iterator import StrategyIterator
        from backend.generator.llm_designer.models import IterationOutcome

        run_config = _make_run_config(archetype="momentum_continuation")
        designer_config = _make_designer_config()
        storage = _make_storage()

        provider = _MockProvider(responses=["---\n" + _VALID_YAML_MOMENTUM])

        # Parcheamos PromptBuilder._ensure_catalog_snapshot para evitar que
        # necesite IndicatorRegistry real
        with patch(
            "backend.generator.llm_designer.prompt_builder.PromptBuilder._ensure_catalog_snapshot"
        ):
            with patch(
                "backend.generator.llm_designer.prompt_builder.PromptBuilder._get_allowed_catalog",
                return_value={"orderflow": [], "general": []},
            ):
                with patch(
                    "backend.generator.llm_designer.prompt_builder.PromptBuilder._get_filtered_catalog_for_archetype",
                    return_value={"orderflow": [], "general": []},
                ):
                    iterator = StrategyIterator(
                        run_config=run_config,
                        designer_config=designer_config,
                        storage=storage,
                        provider=provider,
                    )

                    # Parcheamos validate_strategy_dict para que no falle por indicadores no reales
                    with patch(
                        "backend.generator.llm_designer.iterator.validate_strategy_dict",
                        return_value=[],
                    ):
                        # Parcheamos validate_strategy_for_archetype para retornar válido
                        from backend.signals.semantic_validator import SemanticValidationResult
                        with patch(
                            "backend.generator.llm_designer.iterator.validate_strategy_for_archetype",
                            return_value=SemanticValidationResult(is_valid=True, issues=[]),
                        ):
                            result = asyncio.run(
                                iterator._run_iteration(
                                    iteration=1,
                                    last_result=None,
                                    data_dir="data",
                                    output_dir="results",
                                )
                            )

        # dry_run=True → SKIPPED, pero no FAIL_VALIDATE
        assert result.outcome == IterationOutcome.SKIPPED
        assert result.error_msg is None or "semántica" not in (result.error_msg or "")


# ─── Test 2: Pipeline reintenta con YAML inválido semánticamente, acepta al retry ─


class TestSemanticPipelineRetriesAndAccepts:
    """Si el LLM retorna YAML semánticamente inválido, el pipeline reintenta y acepta al 2do intento."""

    def test_invalid_then_valid_on_retry(self) -> None:
        from backend.generator.llm_designer.iterator import StrategyIterator
        from backend.generator.llm_designer.models import IterationOutcome
        from backend.signals.semantic_validator import SemanticValidationResult, SemanticIssue, Severity

        run_config = _make_run_config(archetype="momentum_continuation")
        designer_config = _make_designer_config()
        storage = _make_storage()

        # Primera respuesta: inválida; segunda (retry semántico): válida
        provider = _MockProvider(responses=[
            "---\n" + _INVALID_YAML_SEMANTIC,
            "---\n" + _VALID_YAML_MOMENTUM,
        ])

        invalid_result = SemanticValidationResult(
            is_valid=False,
            issues=[
                SemanticIssue(
                    rule_id="R01",
                    message="Indicador con role_hint=trigger en required_conditions",
                    offending_indicators=["delta_accum_24bars_5m"],
                    severity=Severity.ERROR,
                )
            ],
        )
        valid_result = SemanticValidationResult(is_valid=True, issues=[])

        sem_call_count = {"n": 0}

        def _mock_validate(*args, **kwargs):
            sem_call_count["n"] += 1
            if sem_call_count["n"] == 1:
                return invalid_result
            return valid_result

        with patch(
            "backend.generator.llm_designer.prompt_builder.PromptBuilder._ensure_catalog_snapshot"
        ):
            with patch(
                "backend.generator.llm_designer.prompt_builder.PromptBuilder._get_allowed_catalog",
                return_value={"orderflow": [], "general": []},
            ):
                with patch(
                    "backend.generator.llm_designer.prompt_builder.PromptBuilder._get_filtered_catalog_for_archetype",
                    return_value={"orderflow": [], "general": []},
                ):
                    iterator = StrategyIterator(
                        run_config=run_config,
                        designer_config=designer_config,
                        storage=storage,
                        provider=provider,
                    )

                    with patch(
                        "backend.generator.llm_designer.iterator.validate_strategy_dict",
                        return_value=[],
                    ):
                        with patch(
                            "backend.generator.llm_designer.iterator.validate_strategy_for_archetype",
                            side_effect=_mock_validate,
                        ):
                            result = asyncio.run(
                                iterator._run_iteration(
                                    iteration=1,
                                    last_result=None,
                                    data_dir="data",
                                    output_dir="results",
                                )
                            )

        # Debe haber pasado la validación semántica en el 2do intento
        assert result.outcome == IterationOutcome.SKIPPED, (
            f"Se esperaba SKIPPED (dry_run), got {result.outcome}. "
            f"Error: {result.error_msg}"
        )
        assert sem_call_count["n"] == 2, "validate_strategy_for_archetype debe llamarse 2 veces"


# ─── Test 3: Pipeline rechaza definitivamente tras 3 fallos semánticos ────────


class TestSemanticPipelineRejectsAfterMaxRetries:
    """Si el LLM falla semánticamente 3 veces (1 original + 2 reintentos), rechaza con motivo."""

    def test_rejects_after_max_retries(self) -> None:
        from backend.generator.llm_designer.iterator import StrategyIterator
        from backend.generator.llm_designer.models import IterationOutcome
        from backend.signals.semantic_validator import SemanticValidationResult, SemanticIssue, Severity

        run_config = _make_run_config(archetype="momentum_continuation")
        designer_config = _make_designer_config()
        storage = _make_storage()

        # Todas las respuestas son semánticamente inválidas
        provider = _MockProvider(responses=[
            "---\n" + _INVALID_YAML_SEMANTIC,
            "---\n" + _INVALID_YAML_SEMANTIC,
            "---\n" + _INVALID_YAML_SEMANTIC,
        ])

        invalid_result = SemanticValidationResult(
            is_valid=False,
            issues=[
                SemanticIssue(
                    rule_id="R03",
                    message="Ninguna required_condition tiene horizon scalping o intraday",
                    offending_indicators=["some_indicator"],
                    severity=Severity.ERROR,
                )
            ],
        )

        with patch(
            "backend.generator.llm_designer.prompt_builder.PromptBuilder._ensure_catalog_snapshot"
        ):
            with patch(
                "backend.generator.llm_designer.prompt_builder.PromptBuilder._get_allowed_catalog",
                return_value={"orderflow": [], "general": []},
            ):
                with patch(
                    "backend.generator.llm_designer.prompt_builder.PromptBuilder._get_filtered_catalog_for_archetype",
                    return_value={"orderflow": [], "general": []},
                ):
                    iterator = StrategyIterator(
                        run_config=run_config,
                        designer_config=designer_config,
                        storage=storage,
                        provider=provider,
                    )

                    with patch(
                        "backend.generator.llm_designer.iterator.validate_strategy_dict",
                        return_value=[],
                    ):
                        with patch(
                            "backend.generator.llm_designer.iterator.validate_strategy_for_archetype",
                            return_value=invalid_result,
                        ):
                            result = asyncio.run(
                                iterator._run_iteration(
                                    iteration=1,
                                    last_result=None,
                                    data_dir="data",
                                    output_dir="results",
                                )
                            )

        assert result.outcome == IterationOutcome.FAIL_VALIDATE, (
            f"Se esperaba FAIL_VALIDATE, got {result.outcome}"
        )
        assert result.error_msg is not None
        assert "semántica" in result.error_msg, (
            f"El mensaje de error debe mencionar 'semántica'. Got: {result.error_msg}"
        )
        assert "momentum_continuation" in result.error_msg, (
            f"El mensaje debe incluir el arquetipo. Got: {result.error_msg}"
        )
        # Verificar que se llamó a persist con el resultado rechazado
        storage.save_llm_iteration.assert_called_once()
