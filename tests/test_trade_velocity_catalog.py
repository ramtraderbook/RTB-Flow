"""
Tests para la exposición de las claves `trade_velocity_*` en el catálogo
semántico del LLM Generator — RTB-Flow v1.0 (change: trade-velocity-zscore,
PR2).

Estas claves las publica el actor Nautilus `TradeVelocityActor`
(backend_nautilus/indicators/orderflow/trade_velocity_actor.py) y son
EXCLUSIVAS del motor Nautilus — no existen en el IndicatorRegistry legacy
(backend/indicators/orderflow/). Por eso la validación de estrategias que
las usan debe pasar por el catálogo semántico (semantic_catalog.yaml vía
load_semantic_catalog() / validate_strategy_dict_with_catalog), igual que
VPIN y flow_ema (ver tests/test_vpin_catalog.py, tests/test_flow_ema_catalog.py
— precedentes de este mismo mecanismo).
"""
from __future__ import annotations

import pytest

from backend.signals.semantic_validator import load_semantic_catalog
from backend.signals.strategy_validator import (
    validate_strategy_dict_strict,
    validate_strategy_dict_with_catalog,
)

TRADE_VELOCITY_KEYS = [
    "trade_velocity_rate",
    "trade_velocity_z",
    "trade_velocity_bucket_count",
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
        "name": "test_trade_velocity_strategy",
        "direction": "LONG",
        "required_conditions": [_cond(indicator, **cond_kwargs)],
        "exit_config": {"stop_loss": {"type": "pct_from_entry", "value": 0.5}},
    }


# ═══════════════════════════════════════════════════════════════════════════════
# Catalog discoverability
# ═══════════════════════════════════════════════════════════════════════════════


class TestTradeVelocityKeysDiscoverable:
    """Las 3 claves trade_velocity_* deben estar en el catálogo semántico bajo
    family=orderflow_event (mismo family que las claves VPIN)."""

    @pytest.mark.parametrize("key", TRADE_VELOCITY_KEYS)
    def test_key_present_in_catalog(self, catalog_names: set, key: str) -> None:
        assert key in catalog_names, (
            f"'{key}' debe estar en get_allowed_names_set-equivalente "
            f"(load_semantic_catalog().keys()) — falta en semantic_catalog.yaml."
        )

    @pytest.mark.parametrize("key", TRADE_VELOCITY_KEYS)
    def test_key_family_is_orderflow_event(self, catalog: dict, key: str) -> None:
        entry = catalog[key]
        assert entry.get("family") == "orderflow_event", (
            f"'{key}' debe reusar family=orderflow_event (mismo family que "
            f"vpin_*) — got family={entry.get('family')!r}."
        )

    def test_rate_and_z_data_type_is_float(self, catalog: dict) -> None:
        assert catalog["trade_velocity_rate"].get("data_type") == "float"
        assert catalog["trade_velocity_z"].get("data_type") == "float"

    def test_bucket_count_data_type_is_int(self, catalog: dict) -> None:
        assert catalog["trade_velocity_bucket_count"].get("data_type") == "int"


# ═══════════════════════════════════════════════════════════════════════════════
# Validation path clarity — manual YAML path (catalog-based)
# ═══════════════════════════════════════════════════════════════════════════════


class TestTradeVelocityValidationPath:
    """trade_velocity_* keys se validan vía el catálogo semántico, NO vía el
    registry legacy (mismo mecanismo que VPIN/flow_ema)."""

    @pytest.mark.parametrize("key", TRADE_VELOCITY_KEYS)
    def test_all_trade_velocity_keys_pass_catalog_validation(
        self, catalog: dict, catalog_names: set, key: str
    ) -> None:
        yaml_dict = _minimal_strategy(key)
        errors = validate_strategy_dict_with_catalog(
            yaml_dict, allowed_names=catalog_names, catalog=catalog,
        )
        name_errors = [e for e in errors if key in e and "no existe" in e]
        assert not name_errors, f"'{key}' debe pasar validate_strategy_dict_with_catalog. Errores: {errors}"

    def test_trade_velocity_absent_from_legacy_orderflow_module_source(self) -> None:
        """Guardrail documental: trade_velocity es exclusivo del actor Nautilus,
        no del módulo legacy backend/indicators/orderflow/. Si esto empieza a
        fallar, alguien agregó trade_velocity_* al motor legacy y la nota de
        este test quedó obsoleta.

        NOTA: deliberadamente NO importa el paquete backend.indicators.orderflow
        (dispara backend.config.Settings, que requiere BINANCE_API_KEY/SECRET en
        entorno). En su lugar lee el código fuente por path, evitando el import.
        """
        import os

        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        pkg_dir = os.path.join(repo_root, "backend", "indicators", "orderflow")
        assert os.path.isdir(pkg_dir), f"Expected legacy package dir at {pkg_dir}"

        trade_velocity_found = False
        for root, _dirs, files in os.walk(pkg_dir):
            for fname in files:
                if not fname.endswith(".py"):
                    continue
                with open(os.path.join(root, fname), encoding="utf-8") as fh:
                    if "trade_velocity" in fh.read():
                        trade_velocity_found = True
                        break
            if trade_velocity_found:
                break

        assert not trade_velocity_found, (
            "trade_velocity keys found in legacy backend/indicators/orderflow/ — "
            "this test's assumption (trade_velocity is Nautilus-only) is now stale."
        )

    def test_legacy_strict_validator_without_registry_is_not_the_path_used(self) -> None:
        """Sin IndicatorRegistry, validate_strategy_dict_strict no puede
        pronunciarse sobre existencia — documenta que esa NO es la ruta real
        (ver tests/test_trade_velocity_bridge.py para el caso con registry
        real, precedente idéntico a test_vpin_catalog.py/test_flow_ema_catalog.py)."""
        yaml_dict = _minimal_strategy("trade_velocity_rate")
        errors = validate_strategy_dict_strict(
            yaml_dict, allowed_modules=["orderflow"], indicator_registry=None,
        )
        name_errors = [e for e in errors if "trade_velocity_rate" in e and "no existe" in e]
        assert not name_errors, (
            "Sin registry, validate_strategy_dict_strict no debe pronunciarse sobre "
            "trade_velocity por nombre (confirma que no es la ruta de validación real usada)."
        )
