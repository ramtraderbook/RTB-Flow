"""
Tests para el bridge PR2 de flow-ema-indicator: hace que el catálogo de
prompt del LLM/Auto Generator OFREZCA las claves flow_ema_{tf} (Nautilus-only)
y que el validador estricto basado en el IndicatorRegistry legacy las ACEPTE
— SOLO cuando use_nautilus=True (mismo mecanismo engine-aware que VPIN, ver
sdd/nautilus-vpin-indicator/llm-bridge-design + fix JD F-A/F-B en engram).

Contexto:
- `build_allowed_catalog_from_registry()` construye el catálogo EXCLUSIVAMENTE
  desde el IndicatorRegistry legacy. flow_ema nunca se registra ahí (es
  exclusivo del actor Nautilus FlowEmaActor) → nunca aparecería en el menú
  del LLM sin este bridge.
- `validate_strategy_dict_strict()` (usado en el path de PRODUCCIÓN del LLM
  Designer, cuando `indicator_registry is not None`) rechaza por defecto
  cualquier nombre ausente del registry legacy; el fallback al catálogo
  semántico (con gate module+engine-aware) debe aceptar flow_ema_{tf}.
"""
from __future__ import annotations

import os
from typing import Any

# `build_allowed_catalog_from_registry()` warms up el módulo orderflow, lo que
# importa perezosamente `backend.config` (pydantic-settings, requiere
# BINANCE_API_KEY/SECRET). Este worktree aislado no tiene `.env` — sembrar
# valores dummy si no están seteados (no pisa un entorno real ya configurado).
os.environ.setdefault("BINANCE_API_KEY", "test_dummy_key")
os.environ.setdefault("BINANCE_API_SECRET", "test_dummy_secret")

import pytest

from backend.generator.llm_designer.indicator_catalog import (
    build_allowed_catalog_from_registry,
)
from backend.indicators.base import BaseIndicatorModule, IndicatorRegistry
from backend.signals.semantic_validator import load_semantic_catalog
from backend.signals.strategy_validator import validate_strategy_dict_strict

FLOW_EMA_KEYS = [
    "flow_ema_5m",
    "flow_ema_15m",
    "flow_ema_1h",
    "flow_ema_4h",
    "flow_ema_1D",
]


# ─── Fixtures ────────────────────────────────────────────────────────────────


class StubModule(BaseIndicatorModule):
    """Módulo stub con indicadores pre-cargados — SIN ninguna clave flow_ema_*."""

    def __init__(self, module_name: str, indicators: dict[str, Any] | None = None) -> None:
        super().__init__(module_name)
        for name, value in (indicators or {}).items():
            self._set(name, value)

    async def initialize(self) -> None:
        pass

    def get_metadata(self) -> dict[str, dict]:
        return {}


@pytest.fixture
def registry_without_flow_ema() -> IndicatorRegistry:
    """Registry real (no None, no vacío) con orderflow+general poblados,
    exactamente como en producción (backend/generator/worker.py vía
    BacktestReplay()._setup_modules()), pero SIN ninguna clave flow_ema_* —
    reproduce el estado real del legacy IndicatorRegistry."""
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


def _cond(indicator: str, module: str = "orderflow", operator: str = ">", value: object = 0) -> dict:
    return {
        "module": module,
        "indicator": indicator,
        "operator": operator,
        "value": value,
        "description": f"test {indicator}",
    }


def _minimal_strategy(indicator: str, **cond_kwargs) -> dict:
    return {
        "name": "test_flow_ema_bridge_strategy",
        "direction": "LONG",
        "required_conditions": [_cond(indicator, **cond_kwargs)],
        "exit_config": {"stop_loss": {"type": "pct_from_entry", "value": 0.5}},
    }


# ═══════════════════════════════════════════════════════════════════════════════
# 1. Catalog discoverability (LLM prompt menu) — engine-aware
# ═══════════════════════════════════════════════════════════════════════════════


class TestFlowEmaInPromptCatalog:
    """flow_ema debe aparecer en el catálogo que arma el prompt, aunque el
    registry legacy no lo tenga — sin esto el LLM nunca lo propone. Solo
    cuando use_nautilus=True (el motor Legacy nunca computa flow_ema)."""

    def test_flow_ema_keys_present_in_orderflow_catalog(
        self, registry_without_flow_ema: IndicatorRegistry
    ) -> None:
        result = build_allowed_catalog_from_registry(
            registry_without_flow_ema, modules=["orderflow", "general"], backtest_mode="precise",
        )
        names_in_orderflow = {e["name"] for e in result.get("orderflow", [])}
        for key in FLOW_EMA_KEYS:
            assert key in names_in_orderflow, (
                f"'{key}' debe aparecer en el catálogo de prompt (módulo orderflow) "
                f"aunque el registry legacy no lo registre. Presentes: {sorted(names_in_orderflow)}"
            )

    def test_flow_ema_absent_when_orderflow_module_not_requested(
        self, registry_without_flow_ema: IndicatorRegistry
    ) -> None:
        result = build_allowed_catalog_from_registry(
            registry_without_flow_ema, modules=["general"], backtest_mode="precise",
        )
        all_names = {e["name"] for bucket in result.values() for e in bucket}
        for key in FLOW_EMA_KEYS:
            assert key not in all_names, (
                f"'{key}' no debe aparecer si 'orderflow' no está en modules. "
                f"Presentes: {sorted(all_names)}"
            )

    def test_flow_ema_entries_have_usable_metadata(
        self, registry_without_flow_ema: IndicatorRegistry
    ) -> None:
        result = build_allowed_catalog_from_registry(
            registry_without_flow_ema, modules=["orderflow", "general"], backtest_mode="precise",
        )
        by_name = {e["name"]: e for e in result.get("orderflow", [])}
        entry = by_name["flow_ema_5m"]
        assert entry["type"] == "float"
        assert entry["description"].strip(), "description no debe estar vacía"

    def test_flow_ema_absent_from_catalog_when_legacy_engine(
        self, registry_without_flow_ema: IndicatorRegistry
    ) -> None:
        result = build_allowed_catalog_from_registry(
            registry_without_flow_ema,
            modules=["orderflow", "general"],
            backtest_mode="fast",
            use_nautilus=False,
        )
        all_names = {e["name"] for bucket in result.values() for e in bucket}
        for key in FLOW_EMA_KEYS:
            assert key not in all_names, (
                f"'{key}' NO debe ofrecerse en el catálogo cuando use_nautilus=False "
                f"(motor Legacy nunca computa flow_ema). Presentes: {sorted(all_names)}"
            )

    def test_flow_ema_present_in_catalog_when_nautilus_engine_default(
        self, registry_without_flow_ema: IndicatorRegistry
    ) -> None:
        """Default use_nautilus=True — comportamiento pre-existente sin cambios."""
        result = build_allowed_catalog_from_registry(
            registry_without_flow_ema,
            modules=["orderflow", "general"],
            backtest_mode="precise",
        )
        all_names = {e["name"] for bucket in result.values() for e in bucket}
        assert "flow_ema_5m" in all_names


# ═══════════════════════════════════════════════════════════════════════════════
# 2. Strict validator fallback (PRODUCTION validation path, registry NOT None)
# ═══════════════════════════════════════════════════════════════════════════════


class TestFlowEmaStrictValidatorFallback:
    """validate_strategy_dict_strict es la ruta REAL usada en producción cuando
    indicator_registry no es None (backend/generator/worker.py siempre
    construye uno real). Debe aceptar flow_ema cayendo al catálogo semántico
    cuando el nombre no está en el registry legacy — SOLO si use_nautilus."""

    @pytest.mark.parametrize("key", FLOW_EMA_KEYS)
    def test_flow_ema_key_accepted_with_real_registry(
        self, registry_without_flow_ema: IndicatorRegistry, key: str
    ) -> None:
        yaml_dict = _minimal_strategy(key)
        errors = validate_strategy_dict_strict(
            yaml_dict,
            allowed_modules=["orderflow", "general"],
            indicator_registry=registry_without_flow_ema,
        )
        name_errors = [e for e in errors if key in e and "no existe" in e]
        assert not name_errors, (
            f"'{key}' debe pasar validate_strategy_dict_strict con un registry real "
            f"(sin flow_ema_*) vía fallback al catálogo semántico. Errores: {errors}"
        )

    def test_registry_backed_indicator_still_validated_normally(
        self, registry_without_flow_ema: IndicatorRegistry
    ) -> None:
        """Regresión — indicadores que SÍ están en el registry legacy siguen
        validando por esa vía (el fallback no interfiere con el camino feliz)."""
        yaml_dict = _minimal_strategy("delta_5m")
        errors = validate_strategy_dict_strict(
            yaml_dict,
            allowed_modules=["orderflow", "general"],
            indicator_registry=registry_without_flow_ema,
        )
        name_errors = [e for e in errors if "delta_5m" in e and "no existe" in e]
        assert not name_errors

    def test_flow_ema_rejected_by_strict_validator_when_legacy_engine(
        self, registry_without_flow_ema: IndicatorRegistry
    ) -> None:
        yaml_dict = _minimal_strategy("flow_ema_5m")
        errors = validate_strategy_dict_strict(
            yaml_dict,
            allowed_modules=["orderflow", "general"],
            indicator_registry=registry_without_flow_ema,
            use_nautilus=False,
        )
        name_errors = [e for e in errors if "flow_ema_5m" in e and "no existe" in e]
        assert name_errors, (
            "flow_ema_5m debe ser rechazado cuando use_nautilus=False — el motor "
            f"Legacy nunca lo computa. Errores: {errors}"
        )

    def test_flow_ema_accepted_by_strict_validator_when_nautilus_engine_default(
        self, registry_without_flow_ema: IndicatorRegistry
    ) -> None:
        """Default use_nautilus=True — comportamiento pre-existente sin cambios."""
        yaml_dict = _minimal_strategy("flow_ema_5m")
        errors = validate_strategy_dict_strict(
            yaml_dict,
            allowed_modules=["orderflow", "general"],
            indicator_registry=registry_without_flow_ema,
        )
        name_errors = [e for e in errors if "flow_ema_5m" in e and "no existe" in e]
        assert not name_errors

    def test_wrong_module_for_flow_ema_is_rejected(
        self, registry_without_flow_ema: IndicatorRegistry
    ) -> None:
        """flow_ema_5m es orderflow, no general — el fallback module-aware NO
        debe aceptarlo silenciosamente cuando la condición lo tagea mal
        (mismo fix F-B que VPIN)."""
        yaml_dict = _minimal_strategy("flow_ema_5m", module="general")
        errors = validate_strategy_dict_strict(
            yaml_dict,
            allowed_modules=["orderflow", "general"],
            indicator_registry=registry_without_flow_ema,
        )
        name_errors = [e for e in errors if "flow_ema_5m" in e and "no existe" in e]
        assert name_errors, (
            "flow_ema_5m taggeado con module='general' (incorrecto — es orderflow) "
            f"debe ser rechazado por el fallback module-aware. Errores: {errors}"
        )


# ═══════════════════════════════════════════════════════════════════════════════
# 3. Consistency with the semantic catalog (single source of truth)
# ═══════════════════════════════════════════════════════════════════════════════


def test_bridged_flow_ema_names_are_a_subset_of_semantic_catalog() -> None:
    """Guardrail: cualquier nombre expuesto por el bridge del catálogo de
    prompt debe existir en semantic_catalog.yaml (no se inventan entradas)."""
    catalog_names = set(load_semantic_catalog().keys())
    for key in FLOW_EMA_KEYS:
        assert key in catalog_names
