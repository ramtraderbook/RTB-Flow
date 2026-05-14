"""Tests para el gate de operabilidad del LLM Generator.

Cubre:
  1. Estrategia con módulo 'depth' + modo 'fast'    → rechazada por el gate
  2. Estrategia con módulo 'depth' + modo 'full'    → pasa el gate
  3. Estrategia solo 'general'/'orderflow' + 'fast' → pasa el gate
  4. Estrategia con módulo 'depth' en required_conditions + modo 'precise' → rechazada
  5. Estrategia con módulo 'depth' en optional_conditions + modo 'fast'    → rechazada
  6. Estrategia con módulo 'depth' en exit_conditions + modo 'fast'        → rechazada
  7. Módulo desconocido → pasa (no bloqueamos; el catálogo lo valida)
  8. Gate de indicadores trade-only: vah_1D_position rechazada (ningún modo)
  9. Gate de indicadores trade-only: estrategia válida pasa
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
from backend.backtest.indicator_availability import check_indicators_available  # noqa: E402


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


# ── Gate de indicadores trade-only (nivel indicador, mode-independent) ────────


def _build_indicator_refs(yaml_data: dict) -> dict[str, set[str]]:
    """Replica la lógica de _collect_refs de cmd_submit para construir el dict de refs."""
    refs: dict[str, set[str]] = {}

    def _collect(conditions: list[dict]) -> None:
        for cond in conditions:
            mod = cond.get("module", "")
            ind = cond.get("indicator", "")
            tf = cond.get("timeframe")
            if not mod or not ind:
                continue
            key = ind.split(".", 1)[0]
            if tf and not key.endswith(f"_{tf}"):
                key = f"{key}_{tf}"
            refs.setdefault(mod, set()).add(key)

    req = yaml_data.get("required_conditions") or yaml_data.get("entry_conditions", [])
    _collect(req)
    opt_block = yaml_data.get("optional_conditions")
    if isinstance(opt_block, dict):
        _collect(opt_block.get("conditions", []))
    _collect(yaml_data.get("exit_conditions") or [])
    return refs


class TestGateIndicadoresTradeOnly:
    """Indicadores que requieren process_trade() → rechazados en cualquier modo."""

    def test_vah_1D_position_es_rechazado(self) -> None:
        """vah_1D_position es trade-only — rechazado siempre."""
        yaml_data = {
            "required_conditions": [
                {"module": "general", "indicator": "vah_1D_position", "operator": ">", "value": 0},
            ],
        }
        refs = _build_indicator_refs(yaml_data)
        errors = check_indicators_available(refs)
        assert len(errors) > 0
        assert "general.vah_1D_position" in errors

    def test_sweep_detected_es_rechazado(self) -> None:
        yaml_data = {
            "required_conditions": [
                {"module": "orderflow", "indicator": "sweep_detected", "operator": "==", "value": True},
            ],
        }
        refs = _build_indicator_refs(yaml_data)
        errors = check_indicators_available(refs)
        assert "orderflow.sweep_detected" in errors

    def test_liq_cascade_active_es_rechazado(self) -> None:
        yaml_data = {
            "optional_conditions": {
                "min_required": 1,
                "conditions": [
                    {"module": "orderflow", "indicator": "liq_cascade_active", "operator": "==", "value": True},
                ],
            },
        }
        refs = _build_indicator_refs(yaml_data)
        errors = check_indicators_available(refs)
        assert "orderflow.liq_cascade_active" in errors

    def test_estrategia_solo_indicadores_validos_pasa(self) -> None:
        """Estrategia con indicadores computables en backtest → pasa el gate."""
        yaml_data = {
            "required_conditions": [
                {"module": "general", "indicator": "ohlcv_close", "operator": ">", "value": 90000},
                {"module": "general", "indicator": "vwap_session", "operator": "<", "value": 95000},
                {"module": "orderflow", "indicator": "delta", "timeframe": "5m", "operator": ">", "value": 0},
            ],
            "optional_conditions": {
                "min_required": 1,
                "conditions": [
                    {"module": "orderflow", "indicator": "cvd", "timeframe": "15m", "operator": ">", "value": 0},
                    {"module": "orderflow", "indicator": "absorption_active", "timeframe": "4h", "operator": "==", "value": True},
                    {"module": "general", "indicator": "naked_vpoc_count", "timeframe": "4h", "operator": ">", "value": 2},
                ],
            },
        }
        refs = _build_indicator_refs(yaml_data)
        errors = check_indicators_available(refs)
        assert errors == [], f"No debería haber errores, pero hubo: {errors}"

    def test_footprint_vah_no_es_falso_positivo(self) -> None:
        """footprint_vah_* comparte 'vah' pero SÍ funciona en backtest — no debe ser rechazado."""
        yaml_data = {
            "required_conditions": [
                {"module": "orderflow", "indicator": "footprint_vah", "timeframe": "4h",
                 "operator": ">", "value": 0},
            ],
        }
        refs = _build_indicator_refs(yaml_data)
        errors = check_indicators_available(refs)
        assert errors == [], f"footprint_vah_4h no debería ser rechazado: {errors}"
