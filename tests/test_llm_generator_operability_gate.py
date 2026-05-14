"""Tests para el gate de operabilidad del LLM Generator.

Cubre:
  1. Estrategia con módulo 'depth' + modo 'fast'    → rechazada por el gate
  2. Estrategia con módulo 'depth' + modo 'full'    → pasa el gate
  3. Estrategia solo 'general'/'orderflow' + 'fast' → pasa el gate
  4. Estrategia con módulo 'depth' en required_conditions + modo 'precise' → rechazada
  5. Estrategia con módulo 'depth' en optional_conditions + modo 'fast'    → rechazada
  6. Estrategia con módulo 'depth' en exit_conditions + modo 'fast'        → rechazada
  7. Módulo desconocido → pasa (no bloqueamos; el catálogo lo valida)
"""
from __future__ import annotations

import sys
import os

# El script está en scripts/ y no es un paquete instalado; necesitamos
# que el path incluya la raíz del proyecto Y el directorio scripts/ para
# poder importar _validate_module_operability directamente.
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "scripts"))

from llm_generator import _validate_module_operability  # noqa: E402


# ── Helpers ───────────────────────────────────────────────────────────────────


def _yaml_with_depth_required() -> dict:
    """YAML mínimo con módulo depth en required_conditions."""
    return {
        "name": "test_depth_strategy",
        "required_conditions": [
            {"module": "depth", "indicator": "dom_imbalance", "operator": ">", "value": 0.5},
        ],
    }


def _yaml_with_depth_optional() -> dict:
    """YAML mínimo con módulo depth en optional_conditions."""
    return {
        "name": "test_depth_optional",
        "required_conditions": [
            {"module": "general", "indicator": "price", "operator": ">", "value": 0},
        ],
        "optional_conditions": {
            "min_required": 1,
            "conditions": [
                {"module": "depth", "indicator": "wall_bid", "operator": "==", "value": True},
            ],
        },
    }


def _yaml_with_depth_exit() -> dict:
    """YAML mínimo con módulo depth en exit_conditions."""
    return {
        "name": "test_depth_exit",
        "required_conditions": [
            {"module": "general", "indicator": "price", "operator": ">", "value": 0},
        ],
        "exit_conditions": [
            {"module": "depth", "indicator": "dom_imbalance", "operator": "<", "value": 0.0},
        ],
    }


def _yaml_only_general_orderflow() -> dict:
    """YAML que usa solo módulos general y orderflow."""
    return {
        "name": "test_general_only",
        "required_conditions": [
            {"module": "general", "indicator": "vwap_distance_pct", "operator": "<", "value": 0.5},
            {"module": "orderflow", "indicator": "delta_5m", "operator": ">", "value": 0},
        ],
    }


# ── Tests ─────────────────────────────────────────────────────────────────────


class TestDepthEnModoFast:
    """Módulo depth + modo fast → rechazado."""

    def test_depth_en_required_fast_es_rechazado(self) -> None:
        errors = _validate_module_operability(_yaml_with_depth_required(), "fast")
        assert len(errors) > 0, "Debe haber al menos un error de operabilidad"
        assert any("depth" in e for e in errors)
        assert any("fast" in e for e in errors)

    def test_depth_en_optional_fast_es_rechazado(self) -> None:
        errors = _validate_module_operability(_yaml_with_depth_optional(), "fast")
        assert len(errors) > 0
        assert any("depth" in e for e in errors)

    def test_depth_en_exit_fast_es_rechazado(self) -> None:
        errors = _validate_module_operability(_yaml_with_depth_exit(), "fast")
        assert len(errors) > 0
        assert any("depth" in e for e in errors)

    def test_depth_en_required_precise_es_rechazado(self) -> None:
        errors = _validate_module_operability(_yaml_with_depth_required(), "precise")
        assert len(errors) > 0
        assert any("depth" in e for e in errors)
        assert any("precise" in e for e in errors)


class TestDepthEnModoFull:
    """Módulo depth + modo full → permitido."""

    def test_depth_en_required_full_pasa(self) -> None:
        errors = _validate_module_operability(_yaml_with_depth_required(), "full")
        assert errors == [], f"No debería haber errores, pero hubo: {errors}"

    def test_depth_en_optional_full_pasa(self) -> None:
        errors = _validate_module_operability(_yaml_with_depth_optional(), "full")
        assert errors == []

    def test_depth_en_exit_full_pasa(self) -> None:
        errors = _validate_module_operability(_yaml_with_depth_exit(), "full")
        assert errors == []


class TestSoloGeneralOrderflow:
    """Módulos general/orderflow + cualquier modo → permitido."""

    def test_general_orderflow_fast_pasa(self) -> None:
        errors = _validate_module_operability(_yaml_only_general_orderflow(), "fast")
        assert errors == []

    def test_general_orderflow_precise_pasa(self) -> None:
        errors = _validate_module_operability(_yaml_only_general_orderflow(), "precise")
        assert errors == []

    def test_general_orderflow_full_pasa(self) -> None:
        errors = _validate_module_operability(_yaml_only_general_orderflow(), "full")
        assert errors == []


class TestModuloDesconocido:
    """Módulo no registrado en _MODULE_MODES → no bloqueamos (el catálogo lo valida)."""

    def test_modulo_desconocido_pasa(self) -> None:
        yaml_data = {
            "required_conditions": [
                {"module": "custom_module_xyz", "indicator": "foo", "operator": ">", "value": 0},
            ],
        }
        errors = _validate_module_operability(yaml_data, "fast")
        assert errors == []


class TestYamlVacio:
    """YAML sin condiciones → pasa sin errores."""

    def test_yaml_sin_condiciones(self) -> None:
        errors = _validate_module_operability({}, "fast")
        assert errors == []

    def test_yaml_con_listas_vacias(self) -> None:
        yaml_data = {
            "required_conditions": [],
            "optional_conditions": {"min_required": 1, "conditions": []},
            "exit_conditions": [],
        }
        errors = _validate_module_operability(yaml_data, "fast")
        assert errors == []
