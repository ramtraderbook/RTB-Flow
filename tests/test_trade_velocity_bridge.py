"""
Tests para el bridge PR2 de trade-velocity-zscore: hace que el catálogo de
prompt del LLM/Auto Generator OFREZCA las claves trade_velocity_*
(Nautilus-only) y que el validador estricto basado en el IndicatorRegistry
legacy las ACEPTE — SOLO cuando use_nautilus=True (mismo mecanismo
engine-aware que VPIN/flow_ema, ver
sdd/nautilus-vpin-indicator/llm-bridge-design + fix JD F-A/F-B en engram).

Contexto:
- `build_allowed_catalog_from_registry()` construye el catálogo EXCLUSIVAMENTE
  desde el IndicatorRegistry legacy. trade_velocity nunca se registra ahí (es
  exclusivo del actor Nautilus TradeVelocityActor) → nunca aparecería en el
  menú del LLM sin este bridge.
- `validate_strategy_dict_strict()` (usado en el path de PRODUCCIÓN del LLM
  Designer, cuando `indicator_registry is not None`) rechaza por defecto
  cualquier nombre ausente del registry legacy; el fallback al catálogo
  semántico (con gate module+engine-aware) debe aceptar trade_velocity_*.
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

TRADE_VELOCITY_KEYS = [
    "trade_velocity_rate",
    "trade_velocity_z",
    "trade_velocity_bucket_count",
]


# ─── Fixtures ────────────────────────────────────────────────────────────────


class StubModule(BaseIndicatorModule):
    """Módulo stub con indicadores pre-cargados — SIN ninguna clave
    trade_velocity_*."""

    def __init__(self, module_name: str, indicators: dict[str, Any] | None = None) -> None:
        super().__init__(module_name)
        for name, value in (indicators or {}).items():
            self._set(name, value)

    async def initialize(self) -> None:
        pass

    def get_metadata(self) -> dict[str, dict]:
        return {}


@pytest.fixture
def registry_without_trade_velocity() -> IndicatorRegistry:
    """Registry real (no None, no vacío) con orderflow+general poblados,
    exactamente como en producción (backend/generator/worker.py vía
    BacktestReplay()._setup_modules()), pero SIN ninguna clave
    trade_velocity_* — reproduce el estado real del legacy IndicatorRegistry."""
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
        "name": "test_trade_velocity_bridge_strategy",
        "direction": "LONG",
        "required_conditions": [_cond(indicator, **cond_kwargs)],
        "exit_config": {"stop_loss": {"type": "pct_from_entry", "value": 0.5}},
    }


# ═══════════════════════════════════════════════════════════════════════════════
# 1. Catalog discoverability (LLM prompt menu) — engine-aware
# ═══════════════════════════════════════════════════════════════════════════════


class TestTradeVelocityInPromptCatalog:
    """trade_velocity debe aparecer en el catálogo que arma el prompt, aunque
    el registry legacy no lo tenga — sin esto el LLM nunca lo propone. Solo
    cuando use_nautilus=True (el motor Legacy nunca computa trade_velocity)."""

    def test_trade_velocity_keys_present_in_orderflow_catalog(
        self, registry_without_trade_velocity: IndicatorRegistry
    ) -> None:
        result = build_allowed_catalog_from_registry(
            registry_without_trade_velocity, modules=["orderflow", "general"], backtest_mode="precise",
        )
        names_in_orderflow = {e["name"] for e in result.get("orderflow", [])}
        for key in TRADE_VELOCITY_KEYS:
            assert key in names_in_orderflow, (
                f"'{key}' debe aparecer en el catálogo de prompt (módulo orderflow) "
                f"aunque el registry legacy no lo registre. Presentes: {sorted(names_in_orderflow)}"
            )

    def test_trade_velocity_absent_when_orderflow_module_not_requested(
        self, registry_without_trade_velocity: IndicatorRegistry
    ) -> None:
        result = build_allowed_catalog_from_registry(
            registry_without_trade_velocity, modules=["general"], backtest_mode="precise",
        )
        all_names = {e["name"] for bucket in result.values() for e in bucket}
        for key in TRADE_VELOCITY_KEYS:
            assert key not in all_names, (
                f"'{key}' no debe aparecer si 'orderflow' no está en modules. "
                f"Presentes: {sorted(all_names)}"
            )

    def test_trade_velocity_entries_have_usable_metadata(
        self, registry_without_trade_velocity: IndicatorRegistry
    ) -> None:
        result = build_allowed_catalog_from_registry(
            registry_without_trade_velocity, modules=["orderflow", "general"], backtest_mode="precise",
        )
        by_name = {e["name"]: e for e in result.get("orderflow", [])}
        entry = by_name["trade_velocity_rate"]
        assert entry["type"] == "float"
        assert entry["description"].strip(), "description no debe estar vacía"

    def test_trade_velocity_absent_from_catalog_when_legacy_engine(
        self, registry_without_trade_velocity: IndicatorRegistry
    ) -> None:
        result = build_allowed_catalog_from_registry(
            registry_without_trade_velocity,
            modules=["orderflow", "general"],
            backtest_mode="fast",
            use_nautilus=False,
        )
        all_names = {e["name"] for bucket in result.values() for e in bucket}
        for key in TRADE_VELOCITY_KEYS:
            assert key not in all_names, (
                f"'{key}' NO debe ofrecerse en el catálogo cuando use_nautilus=False "
                f"(motor Legacy nunca computa trade_velocity). Presentes: {sorted(all_names)}"
            )

    def test_trade_velocity_present_in_catalog_when_nautilus_engine_default(
        self, registry_without_trade_velocity: IndicatorRegistry
    ) -> None:
        """Default use_nautilus=True — comportamiento pre-existente sin cambios."""
        result = build_allowed_catalog_from_registry(
            registry_without_trade_velocity,
            modules=["orderflow", "general"],
            backtest_mode="precise",
        )
        all_names = {e["name"] for bucket in result.values() for e in bucket}
        assert "trade_velocity_rate" in all_names


# ═══════════════════════════════════════════════════════════════════════════════
# 2. Strict validator fallback (PRODUCTION validation path, registry NOT None)
# ═══════════════════════════════════════════════════════════════════════════════


class TestTradeVelocityStrictValidatorFallback:
    """validate_strategy_dict_strict es la ruta REAL usada en producción cuando
    indicator_registry no es None (backend/generator/worker.py siempre
    construye uno real). Debe aceptar trade_velocity cayendo al catálogo
    semántico cuando el nombre no está en el registry legacy — SOLO si
    use_nautilus."""

    @pytest.mark.parametrize("key", TRADE_VELOCITY_KEYS)
    def test_trade_velocity_key_accepted_with_real_registry(
        self, registry_without_trade_velocity: IndicatorRegistry, key: str
    ) -> None:
        yaml_dict = _minimal_strategy(key)
        errors = validate_strategy_dict_strict(
            yaml_dict,
            allowed_modules=["orderflow", "general"],
            indicator_registry=registry_without_trade_velocity,
        )
        name_errors = [e for e in errors if key in e and "no existe" in e]
        assert not name_errors, (
            f"'{key}' debe pasar validate_strategy_dict_strict con un registry real "
            f"(sin trade_velocity_*) vía fallback al catálogo semántico. Errores: {errors}"
        )

    def test_registry_backed_indicator_still_validated_normally(
        self, registry_without_trade_velocity: IndicatorRegistry
    ) -> None:
        """Regresión — indicadores que SÍ están en el registry legacy siguen
        validando por esa vía (el fallback no interfiere con el camino feliz)."""
        yaml_dict = _minimal_strategy("delta_5m")
        errors = validate_strategy_dict_strict(
            yaml_dict,
            allowed_modules=["orderflow", "general"],
            indicator_registry=registry_without_trade_velocity,
        )
        name_errors = [e for e in errors if "delta_5m" in e and "no existe" in e]
        assert not name_errors

    def test_trade_velocity_rejected_by_strict_validator_when_legacy_engine(
        self, registry_without_trade_velocity: IndicatorRegistry
    ) -> None:
        yaml_dict = _minimal_strategy("trade_velocity_rate")
        errors = validate_strategy_dict_strict(
            yaml_dict,
            allowed_modules=["orderflow", "general"],
            indicator_registry=registry_without_trade_velocity,
            use_nautilus=False,
        )
        name_errors = [e for e in errors if "trade_velocity_rate" in e and "no existe" in e]
        assert name_errors, (
            "trade_velocity_rate debe ser rechazado cuando use_nautilus=False — el motor "
            f"Legacy nunca lo computa. Errores: {errors}"
        )

    def test_trade_velocity_accepted_by_strict_validator_when_nautilus_engine_default(
        self, registry_without_trade_velocity: IndicatorRegistry
    ) -> None:
        """Default use_nautilus=True — comportamiento pre-existente sin cambios."""
        yaml_dict = _minimal_strategy("trade_velocity_rate")
        errors = validate_strategy_dict_strict(
            yaml_dict,
            allowed_modules=["orderflow", "general"],
            indicator_registry=registry_without_trade_velocity,
        )
        name_errors = [e for e in errors if "trade_velocity_rate" in e and "no existe" in e]
        assert not name_errors

    def test_wrong_module_for_trade_velocity_is_rejected(
        self, registry_without_trade_velocity: IndicatorRegistry
    ) -> None:
        """trade_velocity_rate es orderflow, no general — el fallback
        module-aware NO debe aceptarlo silenciosamente cuando la condición lo
        tagea mal (mismo fix F-B que VPIN/flow_ema)."""
        yaml_dict = _minimal_strategy("trade_velocity_rate", module="general")
        errors = validate_strategy_dict_strict(
            yaml_dict,
            allowed_modules=["orderflow", "general"],
            indicator_registry=registry_without_trade_velocity,
        )
        name_errors = [e for e in errors if "trade_velocity_rate" in e and "no existe" in e]
        assert name_errors, (
            "trade_velocity_rate taggeado con module='general' (incorrecto — es "
            f"orderflow) debe ser rechazado por el fallback module-aware. Errores: {errors}"
        )


# ═══════════════════════════════════════════════════════════════════════════════
# 3. Consistency with the semantic catalog (single source of truth)
# ═══════════════════════════════════════════════════════════════════════════════


def test_bridged_trade_velocity_names_are_a_subset_of_semantic_catalog() -> None:
    """Guardrail: cualquier nombre expuesto por el bridge del catálogo de
    prompt debe existir en semantic_catalog.yaml (no se inventan entradas)."""
    catalog_names = set(load_semantic_catalog().keys())
    for key in TRADE_VELOCITY_KEYS:
        assert key in catalog_names
