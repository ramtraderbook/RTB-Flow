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
    """Exercise both stages through the iterator with the real strict validator."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("initial,retry", [
        ("totally_made_up_indicator_xyz", None),
        ("vpin_toxicity_active", "totally_made_up_indicator_xyz"),
        ("vpin_toxicity_active", "vpin_toxicity_active"),
    ])
    async def test_initial_and_retry_validation(
        self, registry_without_vpin, tmp_path, monkeypatch, initial, retry
    ) -> None:
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        from backend.generator.llm_designer.hypothesis_planner import PlannerResult
        from backend.tests.generator.test_hypothesis_planner_iterator import setup_iterator
        import backend.generator.llm_designer.iterator as module
        import backend.signals.strategy_validator as validator

        iterator, provider, _, storage = setup_iterator(False, 'off', PlannerResult())
        iterator._indicator_registry = registry_without_vpin
        iterator._run.indicator_filters['modules'] = ['orderflow', 'general']
        iterator._use_nautilus = True
        original = _minimal_strategy(initial)
        repaired = _minimal_strategy(retry or initial)
        repaired['name'] = 'retry'
        def parsed(strategy, label):
            return SimpleNamespace(success=True, yaml_dict=strategy, yaml_content=label,
                                   yaml_raw=label + ' raw', reasoning='', audit_blob='')
        iterator._parser.parse = MagicMock(side_effect=[parsed(original, 'original'),
                                                        parsed(repaired, 'retry')])
        iterator._get_semantic_catalog = MagicMock(return_value={'vpin_toxicity_active': {}})
        monkeypatch.setattr(validator, 'autocorrect_modules_from_catalog', lambda data: ([], []))
        issue = SimpleNamespace(rule_id='R02', message='bad', offending_indicators=[], details={})
        semantic = MagicMock(return_value=SimpleNamespace(is_valid=False, errors=[issue]))
        monkeypatch.setattr(module, 'validate_strategy_for_archetype', semantic)

        result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
        assert result.outcome.value == 'fail_validate'
        assert storage.save_rejected_strategy.await_count == 1
        assert iterator._eval_via_nautilus_subprocess.await_count == 0
        if retry is None:
            assert 'totally_made_up_indicator_xyz' in result.error_msg
            assert 'no existe' in result.error_msg
            assert provider.generate.await_count == 1
            assert semantic.call_count == 0
        elif retry == 'totally_made_up_indicator_xyz':
            assert provider.generate.await_count == 2
            assert semantic.call_count == 1
            assert result.strategy_name == original['name']
            assert result.yaml_content == 'original'
            assert result.yaml_raw == 'original raw'
        else:
            assert provider.generate.await_count == 2
            assert semantic.call_count == 2
            assert result.strategy_name == 'retry'
            assert result.yaml_content == 'retry'
            assert result.yaml_raw == 'retry raw'


# ═══════════════════════════════════════════════════════════════════════════════
# 4. Consistency with the semantic catalog (single source of truth)
# ═══════════════════════════════════════════════════════════════════════════════


def test_bridged_vpin_names_are_a_subset_of_semantic_catalog() -> None:
    """Guardrail: cualquier nombre expuesto por el bridge del catálogo de
    prompt debe existir en semantic_catalog.yaml (no se inventan entradas)."""
    catalog_names = set(load_semantic_catalog().keys())
    for key in VPIN_KEYS:
        assert key in catalog_names
