"""
Tests de comportamiento (F3) — exit-policy coercion end-to-end.

`backend/tests/test_exit_policy_enforcement.py::test_run_iteration_enforces_exit_policy_on_both_paths`
solo cuenta call-sites vía `ast.walk` — prueba sintaxis, no efecto: pasaría igual
si `apply_exit_policy` fuera un no-op. Estos tests ejercitan `StrategyIterator._run_iteration`
de punta a punta (provider LLM mockeado, siguiendo el patrón de
`tests/test_semantic_pipeline_integration.py` y `tests/test_llm_nautilus_dispatch.py`)
y verifican que la coerción de `apply_exit_policy` efectivamente llega a
`result.yaml_content` — el string que se persiste/retorna.

`test_dry_run_persists_coerced_context_invalidation` FALLA contra el código
pre-F1 (donde `dry_run=True` reasignaba `result.yaml_content =
parse_result.yaml_content`, el YAML ORIGINAL pre-coerción) y PASA post-fix.
Verificado manualmente revirtiendo F1 y confirmando el fallo (ver reporte del
agente que escribió este archivo).

`test_second_enforce_call_coerces_yaml_replaced_by_semantic_retry` ejercita el
retry semántico (rama donde `yaml_dict` es REEMPLAZADO por un YAML nuevo del
LLM que nunca pasó por el primer chequeo pre-semantic) — cubre el invariante de
"2 llamadas" de forma behavioral, no solo estructural. Por eso el AST test de
`test_exit_policy_enforcement.py` se eliminó: este archivo cubre el mismo
invariante con una prueba real de efecto.
"""
from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import patch, AsyncMock

import pytest
import yaml

# ─── Fixtures YAML: SIN context_invalidation en exit_config a propósito ───────
# El punto de estos tests es verificar la COERCIÓN de una key ausente bajo
# policy='deny' — si el fixture ya la trajera, no probaría nada.

_YAML_MISSING_CI = """\
name: test_deny_coercion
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
    sl_pct: 0.5
  take_profit:
    tp1_pct: 0.8
  max_hold_seconds: 1800
"""

_YAML_EXPLICIT_TRUE_CI = """\
name: test_deny_explicit_true_rejection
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
exit_config:
  stop_loss:
    sl_pct: 0.5
  take_profit:
    tp1_pct: 0.8
  context_invalidation: true
  max_hold_seconds: 1800
"""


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
            content = self._responses[-1]
        self._call_count += 1
        return _FakeResponse(content=content, usage=_FakeUsage())

    def count_tokens(self, text: str) -> int:
        return len(text) // 4


def _make_run_config(exit_constraints: dict, archetype: str = "momentum_continuation") -> Any:
    from backend.generator.models import LLMRunConfig
    return LLMRunConfig(
        run_id="test-exit-policy-behavioral",
        direction="LONG",
        trigger_timeframes=["5m"],
        context_timeframes=["4h"],
        backtest_mode="fast",
        date_from="2025-01-01",
        date_to="2025-01-10",
        max_iterations=1,
        indicator_filters={"modules": ["orderflow", "general"]},
        archetype=archetype,
        exit_constraints=exit_constraints,
    )


def _make_designer_config(dry_run: bool = True) -> Any:
    from backend.generator.llm_designer.models import DesignerConfig
    return DesignerConfig(provider="mock", model="mock-model", dry_run=dry_run)


def _make_storage() -> Any:
    storage = AsyncMock()
    storage.save_llm_iteration = AsyncMock()
    storage.upsert_llm_iteration_early = AsyncMock()
    storage.update_run_stats = AsyncMock()
    storage.mark_run_completed = AsyncMock()
    return storage


@contextlib.contextmanager
def _iterator_with_mocks(run_config, designer_config, provider):
    """Corre `_run_iteration` con los mismos parches boilerplate de
    `tests/test_semantic_pipeline_integration.py` (catálogo + validate_strategy_dict).
    `validate_strategy_for_archetype` NO se parchea acá — cada test decide su
    propio comportamiento semántico."""
    from backend.generator.llm_designer.iterator import StrategyIterator

    storage = _make_storage()
    with patch(
        "backend.generator.llm_designer.prompt_builder.PromptBuilder._ensure_catalog_snapshot"
    ), patch(
        "backend.generator.llm_designer.prompt_builder.PromptBuilder._get_allowed_catalog",
        return_value={"orderflow": [], "general": []},
    ), patch(
        "backend.generator.llm_designer.prompt_builder.PromptBuilder._get_filtered_catalog_for_archetype",
        return_value={"orderflow": [], "general": []},
    ), patch(
        "backend.generator.llm_designer.iterator.validate_strategy_dict",
        return_value=[],
    ):
        iterator = StrategyIterator(
            run_config=run_config,
            designer_config=designer_config,
            storage=storage,
            provider=provider,
        )
        yield iterator, storage


# ─── Test principal F3: dry_run persiste la coerción ───────────────────────


def test_dry_run_persists_coerced_context_invalidation():
    """El YAML del LLM OMITE context_invalidation; el run pide policy='deny'.
    `result.yaml_content` (lo que se persiste/retorna con dry_run=True) debe
    contener `exit_config.context_invalidation: false` — NO debe faltar la key
    (lo que dejaría al loader defaultearla a `true`, exactamente el bug F1)."""
    from backend.generator.llm_designer.models import IterationOutcome
    from backend.signals.semantic_validator import SemanticValidationResult

    run_config = _make_run_config(exit_constraints={"context_invalidation": "deny"})
    designer_config = _make_designer_config(dry_run=True)
    provider = _MockProvider(responses=["---\n" + _YAML_MISSING_CI])

    with _iterator_with_mocks(run_config, designer_config, provider) as (iterator, storage):
        with patch(
            "backend.generator.llm_designer.iterator.validate_strategy_for_archetype",
            return_value=SemanticValidationResult(is_valid=True, issues=[]),
        ):
            result = asyncio.run(
                iterator._run_iteration(iteration=1, last_result=None, data_dir="data", output_dir="results")
            )

    assert result.outcome == IterationOutcome.SKIPPED, (
        f"esperado SKIPPED (dry_run), got {result.outcome}: {result.error_msg}"
    )
    assert result.yaml_content, "result.yaml_content vacío"
    parsed = yaml.safe_load(result.yaml_content)
    assert parsed["exit_config"]["context_invalidation"] is False, (
        f"context_invalidation debía estar coercionado a False en el YAML persistido; "
        f"exit_config={parsed.get('exit_config')}"
    )


# ─── Test F3 rama retry: yaml_dict reemplazado por el retry semántico ─────


def test_second_enforce_call_coerces_yaml_replaced_by_semantic_retry():
    """El primer intento del LLM falla semánticamente (retry semántico se
    dispara); el YAML del RETRY también omite context_invalidation y NUNCA pasó
    por el primer `_enforce_exit_policy` (pre_semantic) — solo por el segundo
    (post_semantic, tras el retry). Si esa segunda llamada no coercionara, el
    YAML final tendría context_invalidation ausente pese a policy='deny'."""
    from backend.generator.llm_designer.models import IterationOutcome
    from backend.signals.semantic_validator import SemanticValidationResult, SemanticIssue, Severity

    run_config = _make_run_config(exit_constraints={"context_invalidation": "deny"})
    designer_config = _make_designer_config(dry_run=True)
    provider = _MockProvider(responses=[
        "---\n" + _YAML_MISSING_CI,  # intento 1: rechazado semánticamente (mock)
        "---\n" + _YAML_MISSING_CI,  # retry: aceptado (mock) — sigue sin CI
    ])

    invalid_result = SemanticValidationResult(
        is_valid=False,
        issues=[
            SemanticIssue(
                rule_id="R01",
                message="forzado para disparar retry semántico",
                offending_indicators=["delta_accum_24bars_5m"],
                severity=Severity.ERROR,
            )
        ],
    )
    valid_result = SemanticValidationResult(is_valid=True, issues=[])
    call_count = {"n": 0}

    def _mock_validate(*args, **kwargs):
        call_count["n"] += 1
        return invalid_result if call_count["n"] == 1 else valid_result

    with _iterator_with_mocks(run_config, designer_config, provider) as (iterator, storage):
        with patch(
            "backend.generator.llm_designer.iterator.validate_strategy_for_archetype",
            side_effect=_mock_validate,
        ):
            result = asyncio.run(
                iterator._run_iteration(iteration=1, last_result=None, data_dir="data", output_dir="results")
            )

    assert call_count["n"] == 2, "el retry semántico debía dispararse (2 llamadas)"
    assert result.outcome == IterationOutcome.SKIPPED, (
        f"esperado SKIPPED (dry_run), got {result.outcome}: {result.error_msg}"
    )
    parsed = yaml.safe_load(result.yaml_content)
    assert parsed["exit_config"]["context_invalidation"] is False, (
        "el YAML del retry (que nunca pasó por el pre_semantic enforce) debía "
        "quedar coercionado por el post_semantic enforce"
    )


# ─── Test F3: rechazo por valor explícito contrario a la política ─────────


def test_deny_explicit_true_rejects_with_fail_validate():
    """`context_invalidation: true` explícito bajo policy='deny' debe rechazar
    la iteración ANTES del backtest, con el error llegando a filter_failures."""
    from backend.generator.llm_designer.models import IterationOutcome

    run_config = _make_run_config(exit_constraints={"context_invalidation": "deny"})
    designer_config = _make_designer_config(dry_run=True)
    provider = _MockProvider(responses=["---\n" + _YAML_EXPLICIT_TRUE_CI])

    with _iterator_with_mocks(run_config, designer_config, provider) as (iterator, storage):
        # No hace falta parchear validate_strategy_for_archetype: el rechazo pasa en
        # el enforce PRE-semantic, antes de llegar a la validación semántica.
        result = asyncio.run(
            iterator._run_iteration(iteration=1, last_result=None, data_dir="data", output_dir="results")
        )

    assert result.outcome == IterationOutcome.FAIL_VALIDATE
    assert result.filter_failures, "filter_failures vacío"
    assert any("context_invalidation" in e for e in result.filter_failures)
    assert any("EXIT_POLICY" in e for e in result.filter_failures)
    storage.save_llm_iteration.assert_called()
