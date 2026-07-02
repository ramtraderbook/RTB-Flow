"""
Tests para el FIX ROUND de Judgment Day sobre el bridge PR3 de
nautilus-vpin-indicator (ver sdd/nautilus-vpin-indicator/jd-verdict en engram,
observation #2336).

Dos hallazgos CONFIRMADOS (multi-judge, reproducidos empíricamente):

- **F-B** (`backend/signals/strategy_validator.py` ~L392-418): el fallback al
  catálogo semántico en `validate_strategy_dict_strict()` chequeaba
  `indicator in semantic_names` (nombre plano, `load_semantic_catalog()`
  descarta el módulo real de origen) SIN volver a comparar contra
  `cond["module"]`. Una condición mal-tageada (ej: `module: "general"` para
  `vpin_toxicity_active`, que es orderflow) pasaba validación silenciosa y
  luego resolvía a `None` en runtime → HOLD permanente sin error visible.

- **F-A** (`backend/generator/llm_designer/indicator_catalog.py` ~L78-118 +
  `backend/signals/strategy_validator.py` fallback): el bridge Nautilus-only
  hereda `_MODULE_MODES["orderflow"] = ["fast", "precise", "full"]`
  (terminología legacy) y ofrece/acepta VPIN también en modos legacy, donde
  el actor Nautilus `AggTradeExtrasActor` NUNCA computa → estrategia
  validada pero MUERTA (0 señales silenciosas) si corre contra el motor
  Legacy (`use_nautilus=False`).

Fix: ambos seams se vuelven engine-aware (`use_nautilus`) y module-aware.
"""
from __future__ import annotations

import os

os.environ.setdefault("BINANCE_API_KEY", "test_dummy_key")
os.environ.setdefault("BINANCE_API_SECRET", "test_dummy_secret")

import pytest

from backend.generator.llm_designer.indicator_catalog import (
    build_allowed_catalog_from_registry,
)
from backend.indicators.base import BaseIndicatorModule, IndicatorRegistry
from backend.signals.strategy_validator import validate_strategy_dict_strict


class StubModule(BaseIndicatorModule):
    """Módulo stub con indicadores pre-cargados — SIN ninguna clave vpin_*."""

    def __init__(self, module_name: str, indicators: dict | None = None) -> None:
        super().__init__(module_name)
        for name, value in (indicators or {}).items():
            self._set(name, value)

    async def initialize(self) -> None:
        pass

    def get_metadata(self) -> dict[str, dict]:
        return {}


@pytest.fixture
def registry_without_vpin() -> IndicatorRegistry:
    registry = IndicatorRegistry()
    of_mod = StubModule(
        "orderflow",
        {
            "delta_5m": 100.0,
            "cvd_5m": 1200.0,
            "absorption_sell_cluster_5m": True,
        },
    )
    registry.register_module(of_mod)
    gen_mod = StubModule(
        "general",
        {
            "vwap_session": 84000.0,
            "price_above_vwap_session": True,
        },
    )
    registry.register_module(gen_mod)
    return registry


def _cond(indicator: str, module: str = "orderflow", operator: str = "==", value: object = False) -> dict:
    return {
        "module": module,
        "indicator": indicator,
        "operator": operator,
        "value": value,
        "description": f"test {indicator}",
    }


def _minimal_strategy(indicator: str, **cond_kwargs) -> dict:
    return {
        "name": "test_vpin_jd_fix_strategy",
        "direction": "LONG",
        "required_conditions": [_cond(indicator, **cond_kwargs)],
        "exit_config": {"stop_loss": {"type": "pct_from_entry", "value": 0.5}},
    }


# ═══════════════════════════════════════════════════════════════════════════
# F-B — module-coherence in the strict-validator semantic-catalog fallback
# ═══════════════════════════════════════════════════════════════════════════


class TestFBModuleCoherence:
    def test_wrong_module_for_vpin_is_rejected(
        self, registry_without_vpin: IndicatorRegistry
    ) -> None:
        """vpin_toxicity_active es orderflow, no general — el fallback NO debe
        aceptarlo silenciosamente cuando la condición lo tagea mal."""
        yaml_dict = _minimal_strategy("vpin_toxicity_active", module="general")
        errors = validate_strategy_dict_strict(
            yaml_dict,
            allowed_modules=["orderflow", "general"],
            indicator_registry=registry_without_vpin,
        )
        name_errors = [
            e for e in errors if "vpin_toxicity_active" in e and "no existe" in e
        ]
        assert name_errors, (
            "vpin_toxicity_active taggeado con module='general' (incorrecto — es "
            "orderflow) debe ser rechazado por el fallback module-aware. "
            f"Errores: {errors}"
        )

    def test_correct_module_for_vpin_still_accepted(
        self, registry_without_vpin: IndicatorRegistry
    ) -> None:
        """Regresión: el fix module-aware no debe romper el caso correcto."""
        yaml_dict = _minimal_strategy("vpin_toxicity_active", module="orderflow")
        errors = validate_strategy_dict_strict(
            yaml_dict,
            allowed_modules=["orderflow", "general"],
            indicator_registry=registry_without_vpin,
        )
        name_errors = [
            e for e in errors if "vpin_toxicity_active" in e and "no existe" in e
        ]
        assert not name_errors, (
            f"vpin_toxicity_active con module='orderflow' (correcto) debe seguir "
            f"pasando. Errores: {errors}"
        )


# ═══════════════════════════════════════════════════════════════════════════
# F-A — engine-awareness of the VPIN bridge (catalog + validator fallback)
# ═══════════════════════════════════════════════════════════════════════════


class TestFAEngineAwareCatalog:
    def test_vpin_absent_from_catalog_when_legacy_engine(
        self, registry_without_vpin: IndicatorRegistry
    ) -> None:
        result = build_allowed_catalog_from_registry(
            registry_without_vpin,
            modules=["orderflow", "general"],
            backtest_mode="fast",
            use_nautilus=False,
        )
        all_names = {e["name"] for bucket in result.values() for e in bucket}
        for key in ("vpin_toxicity_active", "vpin_toxicity_level", "vpin_percentile", "vpin_value"):
            assert key not in all_names, (
                f"'{key}' NO debe ofrecerse en el catálogo cuando use_nautilus=False "
                f"(motor Legacy nunca computa VPIN). Presentes: {sorted(all_names)}"
            )

    def test_vpin_present_in_catalog_when_nautilus_engine_default(
        self, registry_without_vpin: IndicatorRegistry
    ) -> None:
        """Default use_nautilus=True — comportamiento pre-existente sin cambios."""
        result = build_allowed_catalog_from_registry(
            registry_without_vpin,
            modules=["orderflow", "general"],
            backtest_mode="precise",
        )
        all_names = {e["name"] for bucket in result.values() for e in bucket}
        assert "vpin_toxicity_active" in all_names

    def test_vpin_present_in_catalog_when_nautilus_engine_explicit(
        self, registry_without_vpin: IndicatorRegistry
    ) -> None:
        result = build_allowed_catalog_from_registry(
            registry_without_vpin,
            modules=["orderflow", "general"],
            backtest_mode="fast",
            use_nautilus=True,
        )
        all_names = {e["name"] for bucket in result.values() for e in bucket}
        assert "vpin_toxicity_active" in all_names


class TestFAEngineAwareValidatorFallback:
    def test_vpin_rejected_by_strict_validator_when_legacy_engine(
        self, registry_without_vpin: IndicatorRegistry
    ) -> None:
        yaml_dict = _minimal_strategy("vpin_toxicity_active")
        errors = validate_strategy_dict_strict(
            yaml_dict,
            allowed_modules=["orderflow", "general"],
            indicator_registry=registry_without_vpin,
            use_nautilus=False,
        )
        name_errors = [
            e for e in errors if "vpin_toxicity_active" in e and "no existe" in e
        ]
        assert name_errors, (
            "vpin_toxicity_active debe ser rechazado cuando use_nautilus=False — "
            f"el motor Legacy nunca lo computa. Errores: {errors}"
        )

    def test_vpin_accepted_by_strict_validator_when_nautilus_engine_default(
        self, registry_without_vpin: IndicatorRegistry
    ) -> None:
        """Default use_nautilus=True — comportamiento pre-existente sin cambios."""
        yaml_dict = _minimal_strategy("vpin_toxicity_active")
        errors = validate_strategy_dict_strict(
            yaml_dict,
            allowed_modules=["orderflow", "general"],
            indicator_registry=registry_without_vpin,
        )
        name_errors = [
            e for e in errors if "vpin_toxicity_active" in e and "no existe" in e
        ]
        assert not name_errors
