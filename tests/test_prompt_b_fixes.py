"""
Tests para los dos fixes HIGH-priority de Prompt B — RTB-Flow v1.0

Fix #1: validate_strategy_dict_with_catalog reemplaza fallback cuando no hay registry.
Fix #2: breakout indicators reclasificados de trigger → filter (opción B).
"""
from __future__ import annotations

import pytest

from backend.signals.strategy_validator import (
    validate_strategy_dict,
    validate_strategy_dict_with_catalog,
)
from backend.signals.semantic_validator import load_semantic_catalog, SemanticValidationResult, Severity
from backend.generator.llm_designer.archetypes import validate_strategy_for_archetype


# ─── Fixtures ────────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def catalog() -> dict:
    return load_semantic_catalog()


@pytest.fixture(scope="module")
def catalog_names(catalog) -> set:
    return set(catalog.keys())


# ─── helpers ────────────────────────────────────────────────────────────────

def _breakout_strat(required: list[dict], optional: list[dict] | None = None) -> dict:
    d: dict = {
        "name": "breakout_test_strategy",
        "direction": "LONG",
        "required_conditions": required,
        "exit_config": {"stop_loss": {"type": "pct_from_entry", "value": 0.5}},
    }
    if optional:
        d["optional_conditions"] = {"min_required": 1, "conditions": optional}
    return d


def _cond(indicator: str, module: str = "general", tf: str | None = None,
          operator: str = "==", value: object = True) -> dict:
    c: dict = {
        "module": module,
        "indicator": indicator,
        "operator": operator,
        "value": value,
        "description": f"test {indicator}",
    }
    if tf:
        c["timeframe"] = tf
    return c


# ═══════════════════════════════════════════════════════════════════════════════
# Fix #1: validate_strategy_dict_with_catalog
# ═══════════════════════════════════════════════════════════════════════════════


class TestValidateStrategyDictWithCatalog:
    """Fix #1 — cuando no hay IndicatorRegistry, usar catálogo semántico para validación estricta."""

    def test_invented_indicator_rejected(self, catalog_names: set) -> None:
        """Un indicador inventado (fake_indicator_xyz_5m) debe ser rechazado."""
        yaml_dict = {
            "name": "test_fake",
            "direction": "LONG",
            "required_conditions": [
                {
                    "module": "general",
                    "indicator": "fake_indicator_xyz_5m",
                    "operator": ">",
                    "value": 0,
                    "description": "indicador inventado",
                }
            ],
            "exit_config": {"stop_loss": {"type": "pct_from_entry", "value": 0.5}},
        }
        errors = validate_strategy_dict_with_catalog(yaml_dict, allowed_names=catalog_names)
        assert any("fake_indicator_xyz_5m" in e for e in errors), (
            f"El indicador inventado debió generar error. Errores: {errors}"
        )

    def test_real_indicator_accepted(self, catalog_names: set) -> None:
        """Un indicador real del catálogo no genera error de nombre."""
        yaml_dict = {
            "name": "test_real",
            "direction": "LONG",
            "required_conditions": [
                {
                    "module": "orderflow",
                    "indicator": "delta_ratio_5m",
                    "timeframe": "5m",
                    "operator": ">",
                    "value": 0,
                    "description": "delta ratio real",
                }
            ],
            "exit_config": {"stop_loss": {"type": "pct_from_entry", "value": 0.5}},
        }
        errors = validate_strategy_dict_with_catalog(yaml_dict, allowed_names=catalog_names)
        name_errors = [e for e in errors if "delta_ratio_5m" in e and "no existe" in e]
        assert not name_errors, (
            f"Indicador real delta_ratio_5m no debe generar error de nombre. Errores: {errors}"
        )

    def test_indicator_with_tf_suffix_accepted(self, catalog_names: set) -> None:
        """Un indicador sin TF en campo pero con nombre que incluye TF es aceptado."""
        # volume_5m_regime existe directamente en el catálogo
        yaml_dict = {
            "name": "test_volume",
            "direction": "LONG",
            "required_conditions": [
                {
                    "module": "general",
                    "indicator": "volume_5m_regime",
                    "operator": "!=",
                    "value": "DEAD",
                    "description": "volumen no muerto",
                }
            ],
            "exit_config": {"stop_loss": {"type": "pct_from_entry", "value": 0.5}},
        }
        errors = validate_strategy_dict_with_catalog(yaml_dict, allowed_names=catalog_names)
        name_errors = [e for e in errors if "volume_5m_regime" in e and "no existe" in e]
        assert not name_errors, f"volume_5m_regime no debe generar error. Errores: {errors}"

    def test_empty_catalog_falls_back_to_structural(self) -> None:
        """Con catálogo vacío, solo se hace validación estructural (sin rechazar por nombre)."""
        yaml_dict = {
            "name": "test_empty_cat",
            "direction": "LONG",
            "required_conditions": [
                {
                    "module": "general",
                    "indicator": "totally_fake_indicator",
                    "operator": ">",
                    "value": 0,
                    "description": "inventado pero catálogo vacío",
                }
            ],
            "exit_config": {"stop_loss": {"type": "pct_from_entry", "value": 0.5}},
        }
        # Con conjunto vacío no debe rechazar por nombre
        errors = validate_strategy_dict_with_catalog(yaml_dict, allowed_names=set())
        name_errors = [e for e in errors if "no existe en el catálogo" in e]
        assert not name_errors, "Con catálogo vacío no debe rechazar por nombre."

    def test_optional_conditions_invented_indicator_rejected(self, catalog_names: set) -> None:
        """Indicador inventado en optional_conditions también debe ser rechazado."""
        yaml_dict = {
            "name": "test_opt_fake",
            "direction": "LONG",
            "required_conditions": [
                {
                    "module": "orderflow",
                    "indicator": "delta_ratio_5m",
                    "timeframe": "5m",
                    "operator": ">",
                    "value": 0,
                    "description": "real",
                }
            ],
            "optional_conditions": {
                "min_required": 1,
                "conditions": [
                    {
                        "module": "general",
                        "indicator": "invented_optional_abc_99x",
                        "operator": ">",
                        "value": 0,
                        "description": "inventado en optional",
                    }
                ],
            },
            "exit_config": {"stop_loss": {"type": "pct_from_entry", "value": 0.5}},
        }
        errors = validate_strategy_dict_with_catalog(yaml_dict, allowed_names=catalog_names)
        assert any("invented_optional_abc_99x" in e for e in errors), (
            f"Indicador inventado en optional debe ser rechazado. Errores: {errors}"
        )

    def test_catalog_rejects_string_value_for_float_indicator(self, catalog: dict, catalog_names: set) -> None:
        """delta_strength_* no puede compararse con strings tipo 'STRONG'."""
        yaml_dict = {
            "name": "test_delta_strength_type",
            "direction": "LONG",
            "required_conditions": [
                {
                    "module": "orderflow",
                    "indicator": "delta_strength",
                    "timeframe": "15m",
                    "operator": "==",
                    "value": "STRONG",
                    "description": "contrato inválido",
                }
            ],
            "exit_config": {"stop_loss": {"type": "pct_from_entry", "value": 0.5}},
        }
        errors = validate_strategy_dict_with_catalog(
            yaml_dict,
            allowed_names=catalog_names,
            catalog=catalog,
        )
        assert any("delta_strength" in e and "debe ser numérico" in e for e in errors), (
            f"delta_strength con value string debe ser rechazado. Errores: {errors}"
        )

    def test_catalog_accepts_numeric_value_for_float_indicator(self, catalog: dict, catalog_names: set) -> None:
        """delta_strength_* acepta valores numéricos cuando el tipo coincide."""
        yaml_dict = {
            "name": "test_delta_strength_numeric",
            "direction": "LONG",
            "required_conditions": [
                {
                    "module": "orderflow",
                    "indicator": "delta_strength",
                    "timeframe": "15m",
                    "operator": ">",
                    "value": 0,
                    "description": "contrato válido por tipo",
                }
            ],
            "exit_config": {"stop_loss": {"type": "pct_from_entry", "value": 0.5}},
        }
        errors = validate_strategy_dict_with_catalog(
            yaml_dict,
            allowed_names=catalog_names,
            catalog=catalog,
        )
        type_errors = [e for e in errors if "delta_strength" in e and "debe ser" in e]
        assert not type_errors, (
            f"delta_strength con value numérico no debe fallar por tipo. Errores: {errors}"
        )


# ═══════════════════════════════════════════════════════════════════════════════
# Fix #2: breakout_confirmation — role_hint=filter permite usar en required
# ═══════════════════════════════════════════════════════════════════════════════


class TestBreakoutConfirmationArchetype:
    """Fix #2 — estrategia ideal de breakout_confirmation pasa sin R01/R02/R06/RA01."""

    def test_breakout_indicators_are_filter_in_catalog(self, catalog: dict) -> None:
        """Los indicadores _breakout (no _tap) deben tener role_hint=filter en el catálogo."""
        breakout_entries = [
            e for e in catalog.values()
            if "_breakout" in e.get("name", "") and "_tap" not in e.get("name", "")
        ]
        assert len(breakout_entries) == 24, (
            f"Debería haber 24 indicadores _breakout. Encontrado: {len(breakout_entries)}"
        )
        non_filter = [e["name"] for e in breakout_entries if e.get("role_hint") != "filter"]
        assert not non_filter, (
            f"Todos los _breakout deben ser role_hint=filter. No-filter: {non_filter}"
        )

    def test_price_tap_indicators_are_either_after_i2(self, catalog: dict) -> None:
        """Tras auditoría I2, los price_*_tap pasaron de trigger → either.

        Why: un tap a previous high/low no decide entrada por sí solo. Puede
        usarse como filter de proximidad o como trigger combinado con
        confirmación de order flow. Scope acotado a price_*_tap (12 entries):
        otros taps (vwap_*, vpoc/vah/val_*, naked_vpoc_*) no fueron parte de I2.
        """
        price_tap_entries = [
            e for e in catalog.values()
            if e.get("name", "").startswith("price_") and e.get("name", "").endswith("_tap")
        ]
        assert len(price_tap_entries) == 12, (
            f"Debería haber 12 price_*_tap. Encontrado: {len(price_tap_entries)}"
        )
        non_either = [e["name"] for e in price_tap_entries if e.get("role_hint") != "either"]
        assert not non_either, (
            f"Tras I2, todos los price_*_tap deben ser role_hint=either. No-either: {non_either}"
        )

    def test_ideal_breakout_strategy_passes_no_r01_r02_r06(self, catalog: dict) -> None:
        """Estrategia ideal de breakout con _breakout en required NO dispara R01/R02/R06."""
        strategy = _breakout_strat(
            required=[
                # price_high_daily_breakout: price_level/scalping/filter ✓
                _cond("price_high_daily_breakout", module="general", operator="==", value=True),
                # sweep_direction: orderflow_event/scalping/filter ✓
                _cond("sweep_direction", module="orderflow", operator="==", value="UP"),
            ],
            optional=[
                _cond("volume_5m_regime", module="general", operator="!=", value="DEAD"),
            ]
        )
        result = validate_strategy_for_archetype(
            strategy, "breakout_confirmation", catalog=catalog
        )
        r01_errors = [i for i in result.issues if i.rule_id == "R01" and i.severity == Severity.ERROR]
        r02_errors = [i for i in result.issues if i.rule_id == "R02" and i.severity == Severity.ERROR]
        r06_errors = [i for i in result.issues if i.rule_id == "R06" and i.severity == Severity.ERROR]
        ra01_errors = [i for i in result.issues if i.rule_id == "RA01" and i.severity == Severity.ERROR]

        assert not r01_errors, f"No debe haber R01. Issues: {r01_errors}"
        assert not r02_errors, f"No debe haber R02. Issues: {r02_errors}"
        assert not r06_errors, f"No debe haber R06. Issues: {r06_errors}"
        assert not ra01_errors, f"No debe haber RA01. Issues: {ra01_errors}"
        assert result.is_valid, (
            f"Estrategia ideal breakout_confirmation debe ser válida. "
            f"Issues: {result.issues}"
        )

    def test_breakout_false_as_optional_filter_is_valid(self, catalog: dict) -> None:
        """Usar _breakout_false en optional_conditions (como negación) también pasa."""
        strategy = _breakout_strat(
            required=[
                _cond("price_high_daily_breakout", module="general", operator="==", value=True),
                _cond("sweep_direction", module="orderflow", operator="==", value="UP"),
            ],
            optional=[
                # false_breakout como filtro negativo en opcional
                _cond("price_high_daily_breakout_false", module="general", operator="==", value=False),
            ]
        )
        result = validate_strategy_for_archetype(
            strategy, "breakout_confirmation", catalog=catalog
        )
        errors = result.errors
        assert not errors, (
            f"Estrategia con _breakout_false en optional no debe tener errores. "
            f"Issues: {errors}"
        )

    def test_breakout_ra01_still_fails_without_orderflow_event(self, catalog: dict) -> None:
        """Sin orderflow_event en required, RA01 sigue detectando el problema."""
        strategy = _breakout_strat(
            required=[
                # solo price_level, falta orderflow_event
                _cond("price_high_daily_breakout", module="general", operator="==", value=True),
            ]
        )
        result = validate_strategy_for_archetype(
            strategy, "breakout_confirmation", catalog=catalog
        )
        ra01_errors = [i for i in result.issues if i.rule_id == "RA01" and i.severity == Severity.ERROR]
        assert ra01_errors, "Sin orderflow_event debe seguir fallando con RA01."
        assert not result.is_valid
