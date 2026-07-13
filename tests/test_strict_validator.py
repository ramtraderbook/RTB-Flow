"""
Tests para validate_strategy_dict_strict() — RTB-Flow v1.0

Verifica que los errores reportados en el issue (rsi inventado, módulo depth no permitido,
stop_loss top-level, exit_config sin SL) sean detectados con paths correctos.
"""

from typing import Any

import pytest

from backend.indicators.base import BaseIndicatorModule, IndicatorRegistry
from backend.signals.strategy_validator import validate_strategy_dict_strict


# ─── Fixtures ─────────────────────────────────────────────────────────────────


class StubModule(BaseIndicatorModule):
    """Módulo stub con indicadores pre-cargados para tests."""

    def __init__(self, module_name: str, indicators: dict[str, Any] | None = None) -> None:
        super().__init__(module_name)
        for name, value in (indicators or {}).items():
            self._set(name, value)

    async def initialize(self) -> None:
        pass

    def get_metadata(self) -> dict[str, dict]:
        return {}


@pytest.fixture
def registry_with_indicators() -> IndicatorRegistry:
    """Registry con módulos general y orderflow poblados con indicadores reales."""
    registry = IndicatorRegistry()

    # Módulo orderflow con indicadores básicos
    of_mod = StubModule(
        "orderflow",
        {
            "delta_5m": 100.0,
            "delta_15m": 50.0,
            "delta_accum_24bars_5m": 500.0,
            "cvd_5m": 1200.0,
            "absorption_sell_cluster_5m": True,
        },
    )
    registry.register_module(of_mod)

    # Módulo general con indicadores básicos
    gen_mod = StubModule(
        "general",
        {
            "vwap_session": 84000.0,
            "price_above_vwap_session": True,
            "volume_5m": 50.0,
        },
    )
    registry.register_module(gen_mod)

    return registry


# ─── YAML de prueba con todos los errores del issue ───────────────────────────

BAD_YAML_ALL_ERRORS = {
    "name": "bad_strategy_test",
    "direction": "LONG",
    # top-level stop_loss — ERROR
    "stop_loss": 0.5,
    "required_conditions": [
        {
            # indicator 'rsi' no existe en el registry — ERROR
            "module": "orderflow",
            "indicator": "rsi",
            "timeframe": "5m",
            "operator": ">",
            "value": 60,
            "description": "RSI inventado",
        },
        {
            # módulo 'depth' no está en allowed_modules — ERROR
            "module": "depth",
            "indicator": "dom_imbalance",
            "timeframe": "5m",
            "operator": ">",
            "value": 0.3,
            "description": "depth no permitido",
        },
        {
            # indicador válido — no debe fallar
            "module": "orderflow",
            "indicator": "delta",
            "timeframe": "5m",
            "operator": ">",
            "value": 0,
            "description": "delta válido",
        },
    ],
    "exit_config": {
        # Sin sl_pct, sl_range, ni sl_atr_multiple — ERROR
        "max_hold_seconds": 900,
        "trailing": "fixed",
    },
    "position_size": {
        "mode": "convergence",
        "base_pct": 1.0,
        "max_pct": 2.5,
    },
}

ALLOWED_MODULES = ["general", "orderflow"]  # depth NO permitido


# ─── Test principal: detecta los 4 errores del issue ─────────────────────────


def test_bad_yaml_all_errors_detected(registry_with_indicators: IndicatorRegistry) -> None:
    """Verifica que el YAML del issue sea rechazado con todos los errores esperados."""
    errors = validate_strategy_dict_strict(
        BAD_YAML_ALL_ERRORS,
        allowed_modules=ALLOWED_MODULES,
        indicator_registry=registry_with_indicators,
    )

    assert errors, "Se esperaban errores pero la validación pasó"

    errors_joined = "\n".join(errors)
    print("\n=== Errores detectados ===")
    for e in errors:
        print(f"  - {e}")

    # 1. stop_loss top-level rechazado con mensaje exacto
    assert any("stop_loss must be inside exit_config" in e for e in errors), (
        f"Expected stop_loss top-level error. Got:\n{errors_joined}"
    )

    # 2. indicator 'rsi' no existe en registry → path debe incluir required_conditions[0]
    assert any("required_conditions[0]" in e and "rsi" in e for e in errors), (
        f"Expected rsi not-in-registry error at required_conditions[0]. Got:\n{errors_joined}"
    )

    # 3. módulo 'depth' no en allowed_modules → path debe incluir required_conditions[1]
    assert any("required_conditions[1]" in e and "depth" in e for e in errors), (
        f"Expected depth not-allowed error at required_conditions[1]. Got:\n{errors_joined}"
    )

    # 4. exit_config sin campos de SL
    assert any("sl_pct" in e or "sl_range" in e or "sl_atr_multiple" in e for e in errors), (
        f"Expected exit_config missing SL error. Got:\n{errors_joined}"
    )


def test_valid_yaml_passes(registry_with_indicators: IndicatorRegistry) -> None:
    """Verifica que un YAML correcto NO sea rechazado."""
    good_yaml = {
        "name": "good_strategy",
        "direction": "LONG",
        "required_conditions": [
            {
                "module": "orderflow",
                "indicator": "delta_5m",
                "timeframe": "5m",
                "operator": ">",
                "value": 0,
                "description": "delta positivo",
            },
        ],
        "exit_config": {
            "sl_pct": 0.5,
            "max_hold_seconds": 900,
        },
        "position_size": {
            # Campo canónico del schema (StrategyConfig.position_size.sizing_mode).
            # El test usaba "mode" (stale) y el validador — correctamente — exige
            # "sizing_mode", igual que los YAML reales (ej: momentum_long.yaml).
            "sizing_mode": "convergence",
            "base_pct": 1.0,
            "max_pct": 2.5,
        },
    }
    errors = validate_strategy_dict_strict(
        good_yaml,
        allowed_modules=ALLOWED_MODULES,
        indicator_registry=registry_with_indicators,
    )
    assert not errors, f"Good YAML should pass but got errors:\n{chr(10).join(errors)}"


def test_stop_loss_top_level_explicit_message(registry_with_indicators: IndicatorRegistry) -> None:
    """El mensaje de error para stop_loss top-level es exactamente el especificado."""
    yaml_with_top_sl = {
        "name": "top_sl_test",
        "direction": "LONG",
        "stop_loss": 0.5,  # top-level — INCORRECTO
        "required_conditions": [
            {
                "module": "orderflow",
                "indicator": "delta",
                "timeframe": "5m",
                "operator": ">",
                "value": 0,
                "description": "d",
            }
        ],
        "exit_config": {
            "sl_pct": 0.5,
        },
    }
    errors = validate_strategy_dict_strict(
        yaml_with_top_sl,
        allowed_modules=ALLOWED_MODULES,
        indicator_registry=registry_with_indicators,
    )
    assert any(
        e == "stop_loss must be inside exit_config, not top-level" for e in errors
    ), f"Expected exact message but got: {errors}"


def test_module_not_in_allowed_detected(registry_with_indicators: IndicatorRegistry) -> None:
    """Módulo válido (depth) pero no permitido en este run es rechazado."""
    # depth no está en registry_with_indicators, pero igual debe fallar por allowed_modules
    yaml_with_depth = {
        "name": "depth_test",
        "direction": "LONG",
        "required_conditions": [
            {
                "module": "depth",
                "indicator": "dom_imbalance",
                "timeframe": "5m",
                "operator": ">",
                "value": 0.3,
                "description": "depth condition",
            }
        ],
        "exit_config": {
            "sl_pct": 0.5,
        },
    }
    errors = validate_strategy_dict_strict(
        yaml_with_depth,
        allowed_modules=["general", "orderflow"],  # depth excluido
        indicator_registry=registry_with_indicators,
    )
    assert any("depth" in e and "módulos permitidos" in e for e in errors), (
        f"Expected depth not-allowed error. Got: {errors}"
    )


def test_exit_config_missing_sl(registry_with_indicators: IndicatorRegistry) -> None:
    """exit_config sin ningún campo de SL es rechazado."""
    yaml_no_sl = {
        "name": "no_sl_test",
        "direction": "LONG",
        "required_conditions": [
            {
                "module": "orderflow",
                "indicator": "delta",
                "timeframe": "5m",
                "operator": ">",
                "value": 0,
                "description": "d",
            }
        ],
        "exit_config": {
            "max_hold_seconds": 1800,
            "trailing": "fixed",
        },
    }
    errors = validate_strategy_dict_strict(
        yaml_no_sl,
        allowed_modules=ALLOWED_MODULES,
        indicator_registry=registry_with_indicators,
    )
    assert any("sl_pct" in e for e in errors), f"Expected SL missing error. Got: {errors}"


# ─── Nuevos tests: exit_config.stop_loss anidado ──────────────────────────────


def test_nested_stop_loss_passes(registry_with_indicators: IndicatorRegistry) -> None:
    """exit_config.stop_loss: {type, value} debe pasar la validación (contrato LLM actual)."""
    yaml_nested_sl = {
        "name": "nested_sl_test",
        "direction": "LONG",
        "required_conditions": [
            {
                "module": "orderflow",
                "indicator": "delta_5m",
                "timeframe": "5m",
                "operator": ">",
                "value": 0,
                "description": "delta positivo",
            }
        ],
        "exit_config": {
            "stop_loss": {
                "type": "pct_from_entry",
                "value": 0.5,
            },
            "max_hold_seconds": 1800,
        },
    }
    errors = validate_strategy_dict_strict(
        yaml_nested_sl,
        allowed_modules=ALLOWED_MODULES,
        indicator_registry=registry_with_indicators,
    )
    sl_errors = [e for e in errors if "stop_loss" in e.lower() or "sl_" in e]
    assert not sl_errors, (
        f"Nested stop_loss válido no debería producir errores de SL. Got:\n{chr(10).join(sl_errors)}"
    )


def test_nested_stop_loss_missing_type_fails(registry_with_indicators: IndicatorRegistry) -> None:
    """exit_config.stop_loss sin 'type' debe fallar con mensaje claro."""
    yaml_bad_nested = {
        "name": "bad_nested_sl_no_type",
        "direction": "LONG",
        "required_conditions": [
            {
                "module": "orderflow",
                "indicator": "delta_5m",
                "timeframe": "5m",
                "operator": ">",
                "value": 0,
                "description": "d",
            }
        ],
        "exit_config": {
            "stop_loss": {
                "value": 0.5,
                # falta 'type'
            }
        },
    }
    errors = validate_strategy_dict_strict(
        yaml_bad_nested,
        allowed_modules=ALLOWED_MODULES,
        indicator_registry=registry_with_indicators,
    )
    assert any("exit_config.stop_loss.type" in e for e in errors), (
        f"Expected error about missing stop_loss.type. Got: {errors}"
    )


def test_nested_stop_loss_missing_value_fails(registry_with_indicators: IndicatorRegistry) -> None:
    """exit_config.stop_loss con type pct pero sin 'value' debe fallar."""
    yaml_bad_nested = {
        "name": "bad_nested_sl_no_value",
        "direction": "LONG",
        "required_conditions": [
            {
                "module": "orderflow",
                "indicator": "delta_5m",
                "timeframe": "5m",
                "operator": ">",
                "value": 0,
                "description": "d",
            }
        ],
        "exit_config": {
            "stop_loss": {
                "type": "pct_from_entry",
                # falta 'value'
            }
        },
    }
    errors = validate_strategy_dict_strict(
        yaml_bad_nested,
        allowed_modules=ALLOWED_MODULES,
        indicator_registry=registry_with_indicators,
    )
    assert any("exit_config.stop_loss.value" in e for e in errors), (
        f"Expected error about missing stop_loss.value. Got: {errors}"
    )


def test_nested_stop_loss_not_a_dict_fails(registry_with_indicators: IndicatorRegistry) -> None:
    """exit_config.stop_loss como string (no dict) no cuenta como SL válido."""
    yaml_bad_nested = {
        "name": "bad_nested_sl_string",
        "direction": "LONG",
        "required_conditions": [
            {
                "module": "orderflow",
                "indicator": "delta_5m",
                "timeframe": "5m",
                "operator": ">",
                "value": 0,
                "description": "d",
            }
        ],
        "exit_config": {
            "stop_loss": "0.5",  # string, no dict — inválido
        },
    }
    errors = validate_strategy_dict_strict(
        yaml_bad_nested,
        allowed_modules=ALLOWED_MODULES,
        indicator_registry=registry_with_indicators,
    )
    # Un string no es un dict, así que has_sl_nested=False y has_sl_flat=False → debe fallar
    assert any("sl_pct" in e or "stop_loss" in e for e in errors), (
        f"Expected SL missing/malformed error. Got: {errors}"
    )


def test_llm_run_1776715323_iteration1_passes(registry_with_indicators: IndicatorRegistry) -> None:
    """Fixture representativo de la iteración 1 del run llm_1776715323.

    El run generó un YAML con exit_config.stop_loss: {type, value} —
    este test verifica que YA NO falla la validación de SL.
    """
    yaml_run = {
        "name": "momentum_delta_flow",
        "direction": "LONG",
        "required_conditions": [
            {
                "module": "orderflow",
                "indicator": "delta_5m",
                "timeframe": "5m",
                "operator": ">",
                "value": 0,
                "description": "Delta 5m positivo",
            },
            {
                "module": "general",
                "indicator": "volume_5m_regime",
                "timeframe": "5m",
                "operator": "!=",
                "value": "DEAD",
                "description": "Volumen no muerto",
            },
        ],
        "exit_config": {
            "stop_loss": {
                "type": "pct_from_entry",
                "value": 0.5,
            },
            "max_hold_seconds": 1800,
        },
        "position_size": {
            "mode": "convergence",
            "base_pct": 1.0,
            "max_pct": 2.5,
        },
    }
    # registry no tiene volume_5m_regime, así que habrá un error de indicador no encontrado,
    # pero el error de SL NO debe estar presente
    errors = validate_strategy_dict_strict(
        yaml_run,
        allowed_modules=ALLOWED_MODULES,
        indicator_registry=registry_with_indicators,
    )
    sl_errors = [
        e for e in errors
        if "sl_pct" in e or "sl_range" in e or "sl_atr_multiple" in e or "stop_loss" in e.lower()
    ]
    assert not sl_errors, (
        f"La iteración 1 del run llm_1776715323 NO debería fallar por SL. "
        f"Errores de SL: {sl_errors}\nTodos los errores: {errors}"
    )


def test_invented_indicator_name_rejected(registry_with_indicators: IndicatorRegistry) -> None:
    """Indicador inventado (rsi) en módulo real debe ser rechazado con path correcto."""
    yaml_invented = {
        "name": "rsi_test",
        "direction": "SHORT",
        "required_conditions": [
            {
                "module": "orderflow",
                "indicator": "rsi",  # no existe
                "timeframe": "5m",
                "operator": "<",
                "value": 30,
                "description": "rsi inventado",
            }
        ],
        "exit_config": {
            "sl_pct": 0.4,
        },
    }
    errors = validate_strategy_dict_strict(
        yaml_invented,
        allowed_modules=ALLOWED_MODULES,
        indicator_registry=registry_with_indicators,
    )
    assert any("required_conditions[0]" in e and "rsi" in e for e in errors), (
        f"Expected rsi not-found at required_conditions[0]. Got: {errors}"
    )


def test_take_profit_malformed(registry_with_indicators: IndicatorRegistry) -> None:
    """take_profit mal estructurado (string en lugar de dict) es rechazado."""
    yaml_bad_tp = {
        "name": "tp_test",
        "direction": "LONG",
        "required_conditions": [
            {
                "module": "orderflow",
                "indicator": "delta",
                "timeframe": "5m",
                "operator": ">",
                "value": 0,
                "description": "d",
            }
        ],
        "exit_config": {
            "sl_pct": 0.5,
            "take_profit": "bad_value",  # debe ser dict o list
        },
    }
    errors = validate_strategy_dict_strict(
        yaml_bad_tp,
        allowed_modules=ALLOWED_MODULES,
        indicator_registry=registry_with_indicators,
    )
    assert any("take_profit" in e for e in errors), (
        f"Expected take_profit malformed error. Got: {errors}"
    )
