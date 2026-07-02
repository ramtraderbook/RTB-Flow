"""
Tests para la exposición de las claves `flow_ema_{tf}` en el catálogo
semántico del LLM Generator — RTB-Flow v1.0 (change: flow-ema-indicator, PR2).

Estas claves las publica el actor Nautilus `FlowEmaActor`
(backend_nautilus/indicators/orderflow/flow_ema_actor.py) y son EXCLUSIVAS
del motor Nautilus — no existen en el IndicatorRegistry legacy
(backend/indicators/orderflow/). Por eso la validación de estrategias que
las usan debe pasar por el catálogo semántico (semantic_catalog.yaml vía
load_semantic_catalog() / validate_strategy_dict_with_catalog), igual que
VPIN (ver tests/test_vpin_catalog.py, precedente de este mismo mecanismo).
"""
from __future__ import annotations

import pytest

from backend.signals.semantic_validator import load_semantic_catalog
from backend.signals.strategy_validator import (
    validate_strategy_dict_strict,
    validate_strategy_dict_with_catalog,
)

FLOW_EMA_KEYS = [
    "flow_ema_5m",
    "flow_ema_15m",
    "flow_ema_1h",
    "flow_ema_4h",
    "flow_ema_1D",
]


# ─── Fixtures ────────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def catalog() -> dict:
    return load_semantic_catalog()


@pytest.fixture(scope="module")
def catalog_names(catalog) -> set:
    return set(catalog.keys())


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
        "name": "test_flow_ema_strategy",
        "direction": "LONG",
        "required_conditions": [_cond(indicator, **cond_kwargs)],
        "exit_config": {"stop_loss": {"type": "pct_from_entry", "value": 0.5}},
    }


# ═══════════════════════════════════════════════════════════════════════════════
# Catalog discoverability
# ═══════════════════════════════════════════════════════════════════════════════


class TestFlowEmaKeysDiscoverable:
    """Las 5 claves flow_ema_{tf} deben estar en el catálogo semántico bajo
    family=orderflow_momentum (mismo family que delta_{tf}, del que derivan)."""

    @pytest.mark.parametrize("key", FLOW_EMA_KEYS)
    def test_key_present_in_catalog(self, catalog_names: set, key: str) -> None:
        assert key in catalog_names, (
            f"'{key}' debe estar en get_allowed_names_set-equivalente "
            f"(load_semantic_catalog().keys()) — falta en semantic_catalog.yaml."
        )

    @pytest.mark.parametrize("key", FLOW_EMA_KEYS)
    def test_key_family_is_orderflow_momentum(self, catalog: dict, key: str) -> None:
        entry = catalog[key]
        assert entry.get("family") == "orderflow_momentum", (
            f"'{key}' debe reusar family=orderflow_momentum (mismo family que "
            f"delta_{{tf}}, del cual deriva) — got family={entry.get('family')!r}."
        )

    @pytest.mark.parametrize("key", FLOW_EMA_KEYS)
    def test_key_data_type_is_float(self, catalog: dict, key: str) -> None:
        entry = catalog[key]
        assert entry.get("data_type") == "float"


# ═══════════════════════════════════════════════════════════════════════════════
# Validation path clarity — manual YAML path (catalog-based)
# ═══════════════════════════════════════════════════════════════════════════════


class TestFlowEmaValidationPath:
    """flow_ema_{tf} keys se validan vía el catálogo semántico, NO vía el
    registry legacy (mismo mecanismo que VPIN)."""

    @pytest.mark.parametrize("key", FLOW_EMA_KEYS)
    def test_all_flow_ema_keys_pass_catalog_validation(
        self, catalog: dict, catalog_names: set, key: str
    ) -> None:
        yaml_dict = _minimal_strategy(key)
        errors = validate_strategy_dict_with_catalog(
            yaml_dict, allowed_names=catalog_names, catalog=catalog,
        )
        name_errors = [e for e in errors if key in e and "no existe" in e]
        assert not name_errors, f"'{key}' debe pasar validate_strategy_dict_with_catalog. Errores: {errors}"

    def test_flow_ema_absent_from_legacy_orderflow_module_source(self) -> None:
        """Guardrail documental: flow_ema es exclusivo del actor Nautilus, no
        del módulo legacy backend/indicators/orderflow/. Si esto empieza a
        fallar, alguien agregó flow_ema_* al motor legacy y la nota de este
        test quedó obsoleta.

        NOTA: deliberadamente NO importa el paquete backend.indicators.orderflow
        (dispara backend.config.Settings, que requiere BINANCE_API_KEY/SECRET en
        entorno). En su lugar lee el código fuente por path, evitando el import.
        """
        import os

        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        pkg_dir = os.path.join(repo_root, "backend", "indicators", "orderflow")
        assert os.path.isdir(pkg_dir), f"Expected legacy package dir at {pkg_dir}"

        flow_ema_found = False
        for root, _dirs, files in os.walk(pkg_dir):
            for fname in files:
                if not fname.endswith(".py"):
                    continue
                with open(os.path.join(root, fname), encoding="utf-8") as fh:
                    if "flow_ema" in fh.read():
                        flow_ema_found = True
                        break
            if flow_ema_found:
                break

        assert not flow_ema_found, (
            "flow_ema keys found in legacy backend/indicators/orderflow/ — this "
            "test's assumption (flow_ema is Nautilus-only) is now stale."
        )

    def test_legacy_strict_validator_without_registry_is_not_the_path_used(self) -> None:
        """Sin IndicatorRegistry, validate_strategy_dict_strict no puede
        pronunciarse sobre existencia — documenta que esa NO es la ruta real
        (ver tests/test_flow_ema_bridge.py para el caso con registry real,
        precedente idéntico a test_vpin_catalog.py)."""
        yaml_dict = _minimal_strategy("flow_ema_5m")
        errors = validate_strategy_dict_strict(
            yaml_dict, allowed_modules=["orderflow"], indicator_registry=None,
        )
        name_errors = [e for e in errors if "flow_ema_5m" in e and "no existe" in e]
        assert not name_errors, (
            "Sin registry, validate_strategy_dict_strict no debe pronunciarse sobre "
            "flow_ema por nombre (confirma que no es la ruta de validación real usada)."
        )
