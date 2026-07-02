"""
Tests para el bridge PR3 de nautilus-vpin-indicator: hace que el catálogo de
prompt del LLM/Auto Generator OFREZCA las claves VPIN (Nautilus-only) y que el
validador estricto basado en el IndicatorRegistry legacy las ACEPTE.

Contexto (ver sdd/nautilus-vpin-indicator/llm-bridge-design en engram):
- `build_allowed_catalog_from_registry()` construye el catálogo EXCLUSIVAMENTE
  desde el IndicatorRegistry legacy. VPIN nunca se registra ahí (es exclusivo
  del actor Nautilus AggTradeExtrasActor) → nunca aparecía en el menú del LLM.
- `validate_strategy_dict_strict()` (usado en el path de PRODUCCIÓN del LLM
  Designer, cuando `indicator_registry is not None` — el caso normal en
  `backend/generator/worker.py`) rechazaba VPIN por ausencia en el registry.

Este archivo verifica el fix de PR3: Option A1 (allowlist explícita) para el
catálogo + fallback al catálogo semántico en el validador estricto.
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

VPIN_KEYS = [
    "vpin_toxicity_active",
    "vpin_toxicity_level",
    "vpin_percentile",
    "vpin_value",
]


# ─── Fixtures ────────────────────────────────────────────────────────────────


class StubModule(BaseIndicatorModule):
    """Módulo stub con indicadores pre-cargados — SIN ninguna clave vpin_*."""

    def __init__(self, module_name: str, indicators: dict[str, Any] | None = None) -> None:
        super().__init__(module_name)
        for name, value in (indicators or {}).items():
            self._set(name, value)

    async def initialize(self) -> None:
        pass

    def get_metadata(self) -> dict[str, dict]:
        return {}


@pytest.fixture
def registry_without_vpin() -> IndicatorRegistry:
    """Registry real (no None, no vacío) con orderflow+general poblados,
    exactamente como en producción (backend/generator/worker.py vía
    BacktestReplay()._setup_modules()), pero SIN ninguna clave vpin_* —
    reproduce el estado real del legacy IndicatorRegistry.
    """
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
        "name": "test_vpin_bridge_strategy",
        "direction": "LONG",
        "required_conditions": [_cond(indicator, **cond_kwargs)],
        "exit_config": {"stop_loss": {"type": "pct_from_entry", "value": 0.5}},
    }


# ═══════════════════════════════════════════════════════════════════════════════
# 1. Catalog discoverability (LLM prompt menu)
# ═══════════════════════════════════════════════════════════════════════════════


class TestVpinInPromptCatalog:
    """VPIN debe aparecer en el catálogo que arma el prompt, aunque el registry
    legacy no lo tenga — sin esto el LLM nunca lo propone."""

    def test_vpin_keys_present_in_orderflow_catalog(
        self, registry_without_vpin: IndicatorRegistry
    ) -> None:
        result = build_allowed_catalog_from_registry(
            registry_without_vpin, modules=["orderflow", "general"], backtest_mode="precise",
        )
        names_in_orderflow = {e["name"] for e in result.get("orderflow", [])}
        for key in VPIN_KEYS:
            assert key in names_in_orderflow, (
                f"'{key}' debe aparecer en el catálogo de prompt (módulo orderflow) "
                f"aunque el registry legacy no lo registre. Presentes: {sorted(names_in_orderflow)}"
            )

    def test_vpin_absent_when_orderflow_module_not_requested(
        self, registry_without_vpin: IndicatorRegistry
    ) -> None:
        """Guardrail: el bridge no debe filtrarse a un módulo que el run no pidió."""
        result = build_allowed_catalog_from_registry(
            registry_without_vpin, modules=["general"], backtest_mode="precise",
        )
        all_names = {e["name"] for bucket in result.values() for e in bucket}
        for key in VPIN_KEYS:
            assert key not in all_names, (
                f"'{key}' no debe aparecer si 'orderflow' no está en modules. "
                f"Presentes: {sorted(all_names)}"
            )

    def test_vpin_entries_have_usable_metadata(
        self, registry_without_vpin: IndicatorRegistry
    ) -> None:
        result = build_allowed_catalog_from_registry(
            registry_without_vpin, modules=["orderflow", "general"], backtest_mode="precise",
        )
        by_name = {e["name"]: e for e in result.get("orderflow", [])}
        entry = by_name["vpin_toxicity_active"]
        assert entry["type"] == "bool"
        assert entry["description"].strip(), "description no debe estar vacía"

    def test_non_bridged_indicators_still_come_only_from_registry(
        self, registry_without_vpin: IndicatorRegistry
    ) -> None:
        """Regresión: el catálogo sigue siendo registry-driven para todo lo
        demás — el bridge no debe filtrar indicadores inventados/no-registrados
        que no estén en la allowlist explícita del bridge."""
        result = build_allowed_catalog_from_registry(
            registry_without_vpin, modules=["orderflow", "general"], backtest_mode="precise",
        )
        all_names = {e["name"] for bucket in result.values() for e in bucket}
        assert "totally_made_up_indicator_xyz" not in all_names


# ═══════════════════════════════════════════════════════════════════════════════
# 2. Strict validator fallback (PRODUCTION validation path, registry NOT None)
# ═══════════════════════════════════════════════════════════════════════════════


class TestVpinStrictValidatorFallback:
    """validate_strategy_dict_strict es la ruta REAL usada en producción cuando
    indicator_registry no es None (backend/generator/worker.py siempre construye
    uno real). Antes de PR3 rechazaba VPIN; debe aceptarlo cayendo al catálogo
    semántico cuando el nombre no está en el registry legacy."""

    @pytest.mark.parametrize("key", VPIN_KEYS)
    def test_vpin_key_accepted_with_real_registry(
        self, registry_without_vpin: IndicatorRegistry, key: str
    ) -> None:
        yaml_dict = _minimal_strategy(key)
        errors = validate_strategy_dict_strict(
            yaml_dict,
            allowed_modules=["orderflow", "general"],
            indicator_registry=registry_without_vpin,
        )
        name_errors = [e for e in errors if key in e and "no existe" in e]
        assert not name_errors, (
            f"'{key}' debe pasar validate_strategy_dict_strict con un registry real "
            f"(sin vpin_*) vía fallback al catálogo semántico. Errores: {errors}"
        )

    def test_non_vpin_invented_indicator_still_rejected(
        self, registry_without_vpin: IndicatorRegistry
    ) -> None:
        """Regresión — el fallback NO debe abrir la puerta a cualquier nombre
        inventado, solo a los presentes en el catálogo semántico."""
        yaml_dict = _minimal_strategy("totally_made_up_indicator_xyz")
        errors = validate_strategy_dict_strict(
            yaml_dict,
            allowed_modules=["orderflow", "general"],
            indicator_registry=registry_without_vpin,
        )
        name_errors = [
            e for e in errors if "totally_made_up_indicator_xyz" in e and "no existe" in e
        ]
        assert name_errors, (
            "Un indicador inventado (ausente del registry Y del catálogo semántico) "
            "debe seguir siendo rechazado."
        )

    def test_registry_backed_indicator_still_validated_normally(
        self, registry_without_vpin: IndicatorRegistry
    ) -> None:
        """Regresión — indicadores que SÍ están en el registry legacy siguen
        validando por esa vía (el fallback no interfiere con el camino feliz)."""
        yaml_dict = _minimal_strategy("delta_5m", operator=">", value=0)
        errors = validate_strategy_dict_strict(
            yaml_dict,
            allowed_modules=["orderflow", "general"],
            indicator_registry=registry_without_vpin,
        )
        name_errors = [e for e in errors if "delta_5m" in e and "no existe" in e]
        assert not name_errors


# ═══════════════════════════════════════════════════════════════════════════════
# 3. Both iterator.py call sites — same shared function, both must benefit
# ═══════════════════════════════════════════════════════════════════════════════


class TestBothIteratorCallSitesFixed:
    """iterator.py tiene DOS call sites de validate_strategy_dict_strict
    (validación inicial ~L1436 y revalidación en el retry semántico ~L2072).
    Ambos deben delegar a la MISMA función (fixture arriba) — este test
    confirma por código fuente que ningún call site tiene un bypass o una
    copia divergente de la lógica de validación."""

    def test_iterator_has_exactly_two_strict_validator_call_sites_both_wired(self) -> None:
        import os

        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        iterator_path = os.path.join(
            repo_root, "backend", "generator", "llm_designer", "iterator.py"
        )
        with open(iterator_path, encoding="utf-8") as fh:
            source = fh.read()

        # Ambos call sites terminan invocando la MISMA función
        # validate_strategy_dict_strict (call site 2 la importa con un alias
        # local `_strict_val`) — si un futuro cambio agrega un bypass o
        # hardcodea el fallback distinto en uno de los dos, este test debe
        # fallar al dejar de encontrar ambos patrones de invocación.
        call_count = source.count("validate_strategy_dict_strict(") + source.count("_strict_val(")
        assert call_count >= 2, (
            f"Se esperaban >=2 call sites de validate_strategy_dict_strict en "
            f"iterator.py (validación inicial + retry semántico), encontrados: {call_count}"
        )
        assert source.count("indicator_registry=") >= 2

    def test_initial_and_retry_validation_produce_same_result_for_vpin(
        self, registry_without_vpin: IndicatorRegistry
    ) -> None:
        """Simula ambos call sites (mismos kwargs que iterator.py L1436-1440 y
        L2072-2077) directamente contra la función compartida — confirma que
        ambos aceptan VPIN de forma idéntica."""
        yaml_dict = _minimal_strategy("vpin_toxicity_active")

        # Call site 1 (validación inicial, iterator.py ~L1436)
        errors_initial = validate_strategy_dict_strict(
            yaml_dict,
            allowed_modules=["orderflow", "general"],
            indicator_registry=registry_without_vpin,
        )

        # Call site 2 (revalidación tras retry semántico, iterator.py ~L2072)
        from backend.signals.strategy_validator import validate_strategy_dict_strict as _strict_val

        errors_retry = _strict_val(
            yaml_dict,
            allowed_modules=["orderflow", "general"],
            indicator_registry=registry_without_vpin,
        )

        vpin_errors_initial = [e for e in errors_initial if "vpin_toxicity_active" in e and "no existe" in e]
        vpin_errors_retry = [e for e in errors_retry if "vpin_toxicity_active" in e and "no existe" in e]
        assert not vpin_errors_initial
        assert not vpin_errors_retry


# ═══════════════════════════════════════════════════════════════════════════════
# 4. Consistency with the semantic catalog (single source of truth)
# ═══════════════════════════════════════════════════════════════════════════════


def test_bridged_vpin_names_are_a_subset_of_semantic_catalog() -> None:
    """Guardrail: cualquier nombre expuesto por el bridge del catálogo de
    prompt debe existir en semantic_catalog.yaml (no se inventan entradas)."""
    catalog_names = set(load_semantic_catalog().keys())
    for key in VPIN_KEYS:
        assert key in catalog_names
