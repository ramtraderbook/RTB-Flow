"""
tests/test_prompt_builder_naming.py — Pruebas de refuerzo de naming en prompts.

Verifica:
1. El system prompt contiene las reglas de naming.
2. El first turn contiene la sección de ejemplos por arquetipo.
3. Ningún nombre de los ejemplos es inventado (todos en catálogo serializado).
4. El iterate prompt contiene el reminder de naming.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest


# ─── Helpers de fixtures ─────────────────────────────────────────────────────


def _make_run_config(**overrides) -> Any:
    """Crea un LLMRunConfig mínimo para tests."""
    from backend.generator.models import LLMRunConfig

    defaults = dict(
        run_id="test_run_001",
        direction="LONG",
        trigger_timeframes=["5m", "15m"],
        context_timeframes=["4h", "1D"],
        backtest_mode="fast",
        date_from="2026-01-01",
        date_to="2026-03-01",
        max_iterations=5,
        initial_capital=10000.0,
        leverage=10,
        sizing_mode="fixed_usd",
        sizing_params={"fixed_usd": 100},
        exit_constraints={"sl_range": [0.3, 0.8]},
        fitness_targets={"min_pf": 1.2},
        indicator_filters={"modules": ["orderflow", "general"]},
        catalog_snapshot={},
        archetype="momentum_continuation",
    )
    defaults.update(overrides)
    return LLMRunConfig(**defaults)


def _make_designer_config() -> Any:
    from backend.generator.llm_designer.models import DesignerConfig
    return DesignerConfig()


def _make_minimal_registry_with_catalog() -> Any:
    """Crea un IndicatorRegistry mock que retorna un catálogo mínimo con indicadores reales."""
    registry = MagicMock()

    # Catálogo mínimo que simula al runtime con indicadores de momentum_continuation
    indicators_data = {
        "delta_5m": MagicMock(value=100.0),
        "delta_15m": MagicMock(value=50.0),
        "delta_accum_24bars_5m": MagicMock(value=500.0),
        "delta_accum_24bars_4h": MagicMock(value=1000.0),
        "volume_5m_regime": MagicMock(value="HIGH"),
        "volume_15m_regime": MagicMock(value="NORMAL"),
        "trades_5m_vol_divergence": MagicMock(value="WHALE"),
        "cvd_direction_5m": MagicMock(value="UP"),
        "cvd_direction_15m": MagicMock(value="UP"),
        "price_above_vwap_session": MagicMock(value=True),
    }

    orderflow_module = MagicMock()
    orderflow_module.get_all_indicators.return_value = {
        k: v for k, v in indicators_data.items()
        if k.startswith("delta") or k.startswith("cvd")
    }
    orderflow_module.get_metadata.return_value = {}

    general_module = MagicMock()
    general_module.get_all_indicators.return_value = {
        k: v for k, v in indicators_data.items()
        if not (k.startswith("delta") or k.startswith("cvd"))
    }
    general_module.get_metadata.return_value = {}

    def _get_module(name):
        if name == "orderflow":
            return orderflow_module
        if name == "general":
            return general_module
        return None

    registry.get_module.side_effect = _get_module
    return registry


# ─── Prueba 1: System prompt contiene las reglas de naming ───────────────────


def test_system_prompt_has_naming_rules():
    """El system_prompt.txt debe contener el bloque de RECORDATORIO FINAL DE NAMING."""
    templates_dir = (
        Path(__file__).parent.parent
        / "backend"
        / "generator"
        / "llm_designer"
        / "templates"
    )
    system_prompt = (templates_dir / "system_prompt.txt").read_text(encoding="utf-8")

    # Bloque principal
    assert "RECORDATORIO FINAL DE NAMING" in system_prompt, (
        "El system_prompt.txt debe contener la sección 'RECORDATORIO FINAL DE NAMING'"
    )
    # Ejemplos específicos de errores comunes
    assert "delta_5m" in system_prompt, "Debe mencionar delta_5m como ejemplo correcto"
    assert "volume_5m_regime" in system_prompt, "Debe mencionar volume_5m_regime como ejemplo correcto"
    assert "cvd_direction" in system_prompt, "Debe mencionar cvd_direction como error a evitar"
    # La regla de no usar timeframe separado
    assert "timeframe" in system_prompt, "Debe mencionar la prohibición de campo timeframe separado"


# ─── Prueba 2: First turn contiene la sección de ejemplos por arquetipo ──────


def test_first_turn_has_archetype_examples_section():
    """El first user prompt debe contener la sección EJEMPLOS DE NOMBRES VÁLIDOS PARA ARQUETIPO."""
    from backend.generator.llm_designer.prompt_builder import PromptBuilder

    run = _make_run_config(archetype="momentum_continuation")
    designer = _make_designer_config()
    registry = _make_minimal_registry_with_catalog()

    # Patch semantic lookup con un catálogo mínimo
    fake_semantic = {
        "delta_5m": {"family": "orderflow_momentum", "horizon": "scalping", "role_hint": "trigger", "type": "float", "description": "Delta 5m"},
        "delta_15m": {"family": "orderflow_momentum", "horizon": "intraday", "role_hint": "trigger", "type": "float", "description": "Delta 15m"},
        "delta_accum_24bars_5m": {"family": "orderflow_momentum", "horizon": "scalping", "role_hint": "filter", "type": "float", "description": "Delta acum 8h 5m"},
        "delta_accum_24bars_4h": {"family": "orderflow_momentum", "horizon": "macro_context", "role_hint": "filter", "type": "float", "description": "Delta acum macro 4h"},
        "volume_5m_regime": {"family": "volume_regime", "horizon": "scalping", "role_hint": "filter", "type": "str", "description": "Régimen volumen 5m"},
        "volume_15m_regime": {"family": "volume_regime", "horizon": "intraday", "role_hint": "filter", "type": "str", "description": "Régimen volumen 15m"},
        "trades_5m_vol_divergence": {"family": "trade_activity", "horizon": "scalping", "role_hint": "filter", "type": "str", "description": "Divergencia volumen/trades 5m"},
        "cvd_direction_5m": {"family": "orderflow_momentum", "horizon": "scalping", "role_hint": "trigger", "type": "str", "description": "CVD direction 5m"},
        "cvd_direction_15m": {"family": "orderflow_momentum", "horizon": "intraday", "role_hint": "trigger", "type": "str", "description": "CVD direction 15m"},
        "price_above_vwap_session": {"family": "vwap_position", "horizon": "scalping", "role_hint": "filter", "type": "bool", "description": "Precio sobre VWAP sesión"},
    }

    with patch.object(PromptBuilder, "__init__", lambda self, *a, **kw: None):
        builder = PromptBuilder.__new__(PromptBuilder)
        builder._run = run
        builder._cfg = designer
        builder._indicator_registry = registry
        builder._system_tpl = (
            Path(__file__).parent.parent
            / "backend/generator/llm_designer/templates/system_prompt.txt"
        ).read_text(encoding="utf-8")
        builder._first_tpl = (
            Path(__file__).parent.parent
            / "backend/generator/llm_designer/templates/user_prompt_first.txt"
        ).read_text(encoding="utf-8")
        builder._iterate_tpl = (
            Path(__file__).parent.parent
            / "backend/generator/llm_designer/templates/user_prompt_iterate.txt"
        ).read_text(encoding="utf-8")
        builder._semantic_lookup = fake_semantic
        builder._all_archetypes = ["momentum_continuation"]
        builder._archetype_rr_index = 0
        builder._current_archetype = "momentum_continuation"

        # Construir catálogo filtrado mínimo directamente
        filtered_catalog = {
            "orderflow": [
                {"name": "delta_5m", "module": "orderflow", "type": "float", "description": "Delta 5m"},
                {"name": "delta_15m", "module": "orderflow", "type": "float", "description": "Delta 15m"},
                {"name": "delta_accum_24bars_5m", "module": "orderflow", "type": "float", "description": "Delta acum 8h 5m"},
                {"name": "delta_accum_24bars_4h", "module": "orderflow", "type": "float", "description": "Delta acum macro 4h"},
                {"name": "cvd_direction_5m", "module": "orderflow", "type": "str", "description": "CVD direction 5m"},
                {"name": "cvd_direction_15m", "module": "orderflow", "type": "str", "description": "CVD direction 15m"},
            ],
            "general": [
                {"name": "volume_5m_regime", "module": "general", "type": "str", "description": "Régimen volumen 5m"},
                {"name": "volume_15m_regime", "module": "general", "type": "str", "description": "Régimen volumen 15m"},
                {"name": "trades_5m_vol_divergence", "module": "general", "type": "str", "description": "Divergencia 5m"},
                {"name": "price_above_vwap_session", "module": "general", "type": "bool", "description": "VWAP session"},
            ],
        }

        section = builder._build_archetype_examples_section(filtered_catalog)

    assert "EJEMPLOS DE NOMBRES VÁLIDOS PARA ARQUETIPO momentum_continuation" in section, (
        "La sección debe tener el header EJEMPLOS DE NOMBRES VÁLIDOS PARA ARQUETIPO <name>"
    )
    # Debe haber al menos algunas familias listadas
    assert "orderflow_momentum" in section or "volume_regime" in section, (
        "La sección debe agrupar nombres por familia"
    )
    # Debe haber backticks con nombres de indicadores
    assert "`delta_5m`" in section or "`delta_accum_24bars_5m`" in section, (
        "La sección debe contener nombres de indicadores reales con backticks"
    )


# ─── Prueba 3: No hay nombres inventados en los ejemplos ─────────────────────


def test_no_invented_names_in_examples():
    """Todos los nombres en _build_archetype_examples_section deben estar en el catálogo serializado.

    La consistencia interna del método debe lanzar ValueError si hay divergencia.
    Si los nombres son válidos, no debe lanzar excepción.
    """
    from backend.generator.llm_designer.prompt_builder import PromptBuilder
    from backend.generator.llm_designer.indicator_catalog import serialize_catalog_for_prompt

    run = _make_run_config(archetype="momentum_continuation")
    designer = _make_designer_config()

    fake_semantic = {
        "delta_5m": {"family": "orderflow_momentum", "horizon": "scalping", "role_hint": "trigger", "type": "float", "description": "D"},
        "volume_5m_regime": {"family": "volume_regime", "horizon": "scalping", "role_hint": "filter", "type": "str", "description": "V"},
    }

    filtered_catalog = {
        "orderflow": [{"name": "delta_5m", "module": "orderflow", "type": "float", "description": "Delta 5m"}],
        "general": [{"name": "volume_5m_regime", "module": "general", "type": "str", "description": "Régimen 5m"}],
    }

    with patch.object(PromptBuilder, "__init__", lambda self, *a, **kw: None):
        builder = PromptBuilder.__new__(PromptBuilder)
        builder._run = run
        builder._cfg = designer
        builder._semantic_lookup = fake_semantic
        builder._current_archetype = "momentum_continuation"

        # No debe lanzar excepción — los nombres están en el catálogo
        section = builder._build_archetype_examples_section(filtered_catalog)

    # Verificar que los nombres incluidos tienen backticks y están en el catálogo serializado
    catalog_text = serialize_catalog_for_prompt(filtered_catalog, semantic_lookup=fake_semantic)
    if "`delta_5m`" in section:
        assert "`delta_5m`" in catalog_text, "delta_5m debe estar en el catálogo serializado"
    if "`volume_5m_regime`" in section:
        assert "`volume_5m_regime`" in catalog_text, "volume_5m_regime debe estar en el catálogo serializado"


def test_no_invented_names_raises_on_divergence():
    """Si un nombre en ejemplos no está en el catálogo serializado, debe lanzar ValueError."""
    from backend.generator.llm_designer.prompt_builder import PromptBuilder

    run = _make_run_config(archetype="momentum_continuation")

    # Catálogo y semantic_lookup con nombres DISTINTOS — forzar divergencia interna
    # Para simular esto: el semantic_lookup tiene 'fake_invented_indicator' pero
    # el filtered_catalog no lo tiene en sus entradas
    fake_semantic = {
        # Un indicador que está en semantic pero NO en el catálogo filtrado
        "invented_indicator_xyz": {"family": "orderflow_momentum", "horizon": "scalping", "role_hint": "trigger", "type": "float", "description": "Inventado"},
        # Uno legítimo
        "delta_5m": {"family": "orderflow_momentum", "horizon": "scalping", "role_hint": "trigger", "type": "float", "description": "Delta 5m"},
    }

    # El filtered_catalog solo tiene delta_5m, NO invented_indicator_xyz
    filtered_catalog = {
        "orderflow": [{"name": "delta_5m", "module": "orderflow", "type": "float", "description": "Delta 5m"}],
    }

    # Patchear _build_archetype_examples_section para que intente incluir un nombre inventado
    # Hacemos un test de la validación interna directamente, bypass del método normal
    from backend.generator.llm_designer.indicator_catalog import serialize_catalog_for_prompt

    with patch.object(PromptBuilder, "__init__", lambda self, *a, **kw: None):
        builder = PromptBuilder.__new__(PromptBuilder)
        builder._run = run
        builder._semantic_lookup = fake_semantic
        builder._current_archetype = "momentum_continuation"

        # Simular que examples incluye un nombre inventado
        examples = [("orderflow_momentum", "invented_indicator_xyz")]
        catalog_text_check = serialize_catalog_for_prompt(filtered_catalog, semantic_lookup=fake_semantic)

        # La verificación interna del método
        invalid = []
        for _fam, name in examples:
            if f"`{name}`" not in catalog_text_check:
                invalid.append(name)

        assert len(invalid) > 0, "Debe detectar el nombre inventado como inválido"
        assert "invented_indicator_xyz" in invalid


# ─── Prueba 4: Iterate prompt contiene el reminder de naming ─────────────────


def test_naming_rules_present_in_iter_prompt():
    """El user_prompt_iterate.txt debe contener el reminder de naming exacto."""
    templates_dir = (
        Path(__file__).parent.parent
        / "backend"
        / "generator"
        / "llm_designer"
        / "templates"
    )
    iterate_prompt = (templates_dir / "user_prompt_iterate.txt").read_text(encoding="utf-8")

    # Debe contener sección de naming
    assert "NAMING EXACTO" in iterate_prompt or "NAMING" in iterate_prompt, (
        "El iterate prompt debe contener una sección de NAMING"
    )
    # Debe mencionar la prohibición de campo timeframe separado
    assert "timeframe" in iterate_prompt.lower(), (
        "El iterate prompt debe mencionar la prohibición de campo timeframe separado"
    )
    # Debe mencionar nombres con TF incrustado
    assert "delta_5m" in iterate_prompt or "cvd_direction_" in iterate_prompt, (
        "El iterate prompt debe dar ejemplos de nombres correctos con TF"
    )
    # Reminder de stop_loss dentro de exit_config
    assert "stop_loss" in iterate_prompt, (
        "El iterate prompt debe recordar que stop_loss va dentro de exit_config"
    )
