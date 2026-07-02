"""
Tests para la exposición de las claves VPIN/POI/UA en el catálogo semántico
del LLM Generator — RTB-Flow v1.0 (change: nautilus-vpin-indicator, PR1).

Estas claves las publica el actor Nautilus `AggTradeExtrasActor`
(backend_nautilus/indicators/orderflow/aggtrade_extras.py) y son EXCLUSIVAS
del motor Nautilus — no existen en el IndicatorRegistry legacy
(backend/indicators/orderflow/). Por eso la validación de estrategias que
las usan debe pasar por el catálogo semántico (semantic_catalog.yaml vía
load_semantic_catalog() / validate_strategy_dict_with_catalog), NUNCA por el
validador estricto legacy basado en IndicatorRegistry
(validate_strategy_dict_strict).
"""
from __future__ import annotations

import pytest

from backend.signals.semantic_validator import load_semantic_catalog
from backend.signals.strategy_validator import (
    validate_strategy_dict_strict,
    validate_strategy_dict_with_catalog,
)

VPIN_KEYS = [
    "vpin_toxicity_active",
    "vpin_toxicity_level",
    "vpin_percentile",
    "vpin_value",
]


# ─── Fixtures ────────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def catalog() -> dict:
    return load_semantic_catalog()


@pytest.fixture(scope="module")
def catalog_names(catalog) -> set:
    return set(catalog.keys())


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
        "name": "test_vpin_strategy",
        "direction": "LONG",
        "required_conditions": [_cond(indicator, **cond_kwargs)],
        "exit_config": {"stop_loss": {"type": "pct_from_entry", "value": 0.5}},
    }


# ═══════════════════════════════════════════════════════════════════════════════
# Catalog discoverability (spec: "VPIN/POI/UA keys MUST be catalog-discoverable")
# ═══════════════════════════════════════════════════════════════════════════════


class TestVpinKeysDiscoverable:
    """Las 4 claves VPIN deben estar en el catálogo semántico bajo family=orderflow_event."""

    @pytest.mark.parametrize("key", VPIN_KEYS)
    def test_key_present_in_catalog(self, catalog_names: set, key: str) -> None:
        assert key in catalog_names, (
            f"'{key}' debe estar en get_allowed_names_set-equivalente "
            f"(load_semantic_catalog().keys()) — falta en semantic_catalog.yaml."
        )

    @pytest.mark.parametrize("key", VPIN_KEYS)
    def test_key_family_is_orderflow_event(self, catalog: dict, key: str) -> None:
        entry = catalog[key]
        assert entry.get("family") == "orderflow_event", (
            f"'{key}' debe reusar family=orderflow_event (design decision) — "
            f"got family={entry.get('family')!r}."
        )


# ═══════════════════════════════════════════════════════════════════════════════
# Validation path clarity (spec: "Validation path clarity")
# ═══════════════════════════════════════════════════════════════════════════════


class TestVpinValidationPath:
    """VPIN keys se validan vía el catálogo semántico, NO vía el registry legacy."""

    def test_vpin_toxicity_active_passes_catalog_validation(self, catalog: dict, catalog_names: set) -> None:
        yaml_dict = _minimal_strategy("vpin_toxicity_active")
        errors = validate_strategy_dict_with_catalog(
            yaml_dict, allowed_names=catalog_names, catalog=catalog,
        )
        name_errors = [e for e in errors if "vpin_toxicity_active" in e and "no existe" in e]
        assert not name_errors, (
            f"vpin_toxicity_active debe pasar validate_strategy_dict_with_catalog. Errores: {errors}"
        )

    @pytest.mark.parametrize("key", VPIN_KEYS)
    def test_all_vpin_keys_pass_catalog_validation(self, catalog: dict, catalog_names: set, key: str) -> None:
        yaml_dict = _minimal_strategy(key)
        errors = validate_strategy_dict_with_catalog(
            yaml_dict, allowed_names=catalog_names, catalog=catalog,
        )
        name_errors = [e for e in errors if key in e and "no existe" in e]
        assert not name_errors, f"'{key}' debe pasar validate_strategy_dict_with_catalog. Errores: {errors}"

    def test_vpin_absent_from_legacy_orderflow_module_source(self) -> None:
        """Guardrail documental: VPIN es exclusivo del actor Nautilus, no del módulo
        legacy backend/indicators/orderflow/. Si esto empieza a fallar, alguien
        agregó vpin_* al motor legacy y la nota de este test quedó obsoleta —
        revisar si validate_strategy_dict_strict debería usarse en su lugar.

        NOTA: deliberadamente NO importa el paquete backend.indicators.orderflow
        (dispara backend.config.Settings, que requiere BINANCE_API_KEY/SECRET en
        entorno). En su lugar lee el código fuente por path, evitando el import.
        """
        import os

        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        pkg_dir = os.path.join(repo_root, "backend", "indicators", "orderflow")
        assert os.path.isdir(pkg_dir), f"Expected legacy package dir at {pkg_dir}"

        vpin_found = False
        for root, _dirs, files in os.walk(pkg_dir):
            for fname in files:
                if not fname.endswith(".py"):
                    continue
                with open(os.path.join(root, fname), encoding="utf-8") as fh:
                    if "vpin" in fh.read():
                        vpin_found = True
                        break
            if vpin_found:
                break

        assert not vpin_found, (
            "VPIN keys found in legacy backend/indicators/orderflow/ — this test's "
            "assumption (VPIN is Nautilus-only) is now stale."
        )

    def test_legacy_strict_validator_is_not_the_path_used_for_vpin(self) -> None:
        """validate_strategy_dict_strict requiere un IndicatorRegistry legacy con el
        módulo 'orderflow' registrado; sin uno, la función simplemente omite la
        verificación de existencia (no puede afirmar nada sobre VPIN). Esto documenta
        que, SIN registry, NO es la ruta usada para validar VPIN — esa ruta es
        validate_strategy_dict_with_catalog (ver _validate_manual_yaml_or_raise en
        backend/api/generator_routes.py e iterator.py fallback sin registry).

        NOTA (PR3, change: nautilus-vpin-indicator): en producción
        (backend/generator/worker.py) indicator_registry NUNCA es None —
        siempre se construye un IndicatorRegistry legacy real. Ese es el
        branch que efectivamente se ejecuta, y desde PR3
        validate_strategy_dict_strict() SÍ acepta VPIN ahí (fallback al
        catálogo semántico cuando el indicador no está en el registry legacy).
        Ver tests/test_vpin_llm_bridge.py::TestVpinStrictValidatorFallback
        para el caso con registry real (NO None) — la cobertura completa del
        camino de producción vive ahí, no en este test.
        """
        yaml_dict = _minimal_strategy("vpin_toxicity_active")
        # indicator_registry=None → validate_strategy_dict_strict no puede confirmar
        # ni rechazar por existencia; no debe usarse como fuente de verdad para VPIN.
        errors = validate_strategy_dict_strict(
            yaml_dict, allowed_modules=["orderflow"], indicator_registry=None,
        )
        name_errors = [e for e in errors if "vpin_toxicity_active" in e and "no existe" in e]
        assert not name_errors, (
            "Sin registry, validate_strategy_dict_strict no debe pronunciarse sobre "
            "VPIN por nombre (confirma que no es la ruta de validación real usada)."
        )
