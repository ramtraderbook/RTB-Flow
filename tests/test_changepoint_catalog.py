"""
Tests para la exposición de las claves `changepoint_{prob,detected,run_length}_{tf}`
en el catálogo semántico del LLM Generator — RTB-Flow v1.0
(change: changepoint-bocpd-orderflow).

Estas claves las publica el actor Nautilus `ChangepointActor`
(backend_nautilus/indicators/orderflow/changepoint_actor.py) y son EXCLUSIVAS
del motor Nautilus — no existen en el IndicatorRegistry legacy
(backend/indicators/orderflow/). Mismo mecanismo de validación que VPIN /
flow_ema (ver tests/test_vpin_catalog.py, tests/test_flow_ema_catalog.py).
"""
from __future__ import annotations

import pytest

from backend.signals.semantic_validator import load_semantic_catalog
from backend.signals.strategy_validator import (
    validate_strategy_dict_strict,
    validate_strategy_dict_with_catalog,
)

CHANGEPOINT_TFS = ["5m", "15m", "1h", "4h", "1D"]
CHANGEPOINT_PROB_KEYS = [f"changepoint_prob_{tf}" for tf in CHANGEPOINT_TFS]
CHANGEPOINT_DETECTED_KEYS = [f"changepoint_detected_{tf}" for tf in CHANGEPOINT_TFS]
CHANGEPOINT_RUN_LENGTH_KEYS = [f"changepoint_run_length_{tf}" for tf in CHANGEPOINT_TFS]
CHANGEPOINT_KEYS = CHANGEPOINT_PROB_KEYS + CHANGEPOINT_DETECTED_KEYS + CHANGEPOINT_RUN_LENGTH_KEYS


# ─── Fixtures ────────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def catalog() -> dict:
    return load_semantic_catalog()


@pytest.fixture(scope="module")
def catalog_names(catalog) -> set:
    return set(catalog.keys())


def _cond(indicator: str, module: str = "orderflow", operator: str = "==", value: object = True) -> dict:
    return {
        "module": module,
        "indicator": indicator,
        "operator": operator,
        "value": value,
        "description": f"test {indicator}",
    }


def _minimal_strategy(indicator: str, **cond_kwargs) -> dict:
    return {
        "name": "test_changepoint_strategy",
        "direction": "LONG",
        "required_conditions": [_cond(indicator, **cond_kwargs)],
        "exit_config": {"stop_loss": {"type": "pct_from_entry", "value": 0.5}},
    }


# ═══════════════════════════════════════════════════════════════════════════════
# Catalog discoverability
# ═══════════════════════════════════════════════════════════════════════════════


class TestChangepointKeysDiscoverable:
    """Las 15 claves changepoint_{prob,detected,run_length}_{tf} deben estar
    en el catálogo semántico bajo family=orderflow_event."""

    @pytest.mark.parametrize("key", CHANGEPOINT_KEYS)
    def test_key_present_in_catalog(self, catalog_names: set, key: str) -> None:
        assert key in catalog_names, (
            f"'{key}' debe estar en load_semantic_catalog().keys() — "
            f"falta en semantic_catalog.yaml."
        )

    @pytest.mark.parametrize("key", CHANGEPOINT_KEYS)
    def test_key_family_is_orderflow_event(self, catalog: dict, key: str) -> None:
        entry = catalog[key]
        assert entry.get("family") == "orderflow_event", (
            f"'{key}' debe usar family=orderflow_event — got family={entry.get('family')!r}."
        )

    @pytest.mark.parametrize("key", CHANGEPOINT_PROB_KEYS)
    def test_prob_key_data_type_is_float(self, catalog: dict, key: str) -> None:
        entry = catalog[key]
        assert entry.get("data_type") == "float"

    @pytest.mark.parametrize("key", CHANGEPOINT_DETECTED_KEYS)
    def test_detected_key_data_type_is_bool(self, catalog: dict, key: str) -> None:
        entry = catalog[key]
        assert entry.get("data_type") == "bool"

    @pytest.mark.parametrize("key", CHANGEPOINT_RUN_LENGTH_KEYS)
    def test_run_length_key_data_type_is_int(self, catalog: dict, key: str) -> None:
        entry = catalog[key]
        assert entry.get("data_type") == "int"


# ═══════════════════════════════════════════════════════════════════════════════
# Validation path — LLM-authored condition passes R01-R08 + RA01
# ═══════════════════════════════════════════════════════════════════════════════


class TestChangepointValidationPath:
    """changepoint_* keys se validan vía el catálogo semántico, NO vía el
    registry legacy (mismo mecanismo que VPIN / flow_ema)."""

    def test_changepoint_detected_condition_passes_catalog_validation(
        self, catalog: dict, catalog_names: set,
    ) -> None:
        """LLM-authored YAML referencing indicator=changepoint_detected,
        timeframe=5m, operator=='==', value=true passes indicator-existence
        validation (spec 'LLM-authored YAML resolves a changepoint condition')."""
        yaml_dict = _minimal_strategy("changepoint_detected_5m", operator="==", value=True)
        errors = validate_strategy_dict_with_catalog(
            yaml_dict, allowed_names=catalog_names, catalog=catalog,
        )
        name_errors = [e for e in errors if "changepoint_detected_5m" in e and "no existe" in e]
        assert not name_errors, (
            f"'changepoint_detected_5m' debe pasar validate_strategy_dict_with_catalog. "
            f"Errores: {errors}"
        )

    @pytest.mark.parametrize("key", CHANGEPOINT_KEYS)
    def test_all_changepoint_keys_pass_catalog_validation(
        self, catalog: dict, catalog_names: set, key: str,
    ) -> None:
        yaml_dict = _minimal_strategy(key)
        errors = validate_strategy_dict_with_catalog(
            yaml_dict, allowed_names=catalog_names, catalog=catalog,
        )
        name_errors = [e for e in errors if key in e and "no existe" in e]
        assert not name_errors, f"'{key}' debe pasar validate_strategy_dict_with_catalog. Errores: {errors}"

    def test_changepoint_absent_from_legacy_orderflow_module_source(self) -> None:
        """Guardrail documental: changepoint_* es exclusivo del actor Nautilus,
        no del módulo legacy backend/indicators/orderflow/.

        NOTA: deliberadamente NO importa el paquete backend.indicators.orderflow
        (dispara backend.config.Settings, que requiere BINANCE_API_KEY/SECRET en
        entorno). En su lugar lee el código fuente por path, evitando el import.
        """
        import os

        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        pkg_dir = os.path.join(repo_root, "backend", "indicators", "orderflow")
        assert os.path.isdir(pkg_dir), f"Expected legacy package dir at {pkg_dir}"

        changepoint_found = False
        for root, _dirs, files in os.walk(pkg_dir):
            for fname in files:
                if not fname.endswith(".py"):
                    continue
                with open(os.path.join(root, fname), encoding="utf-8") as fh:
                    if "changepoint" in fh.read():
                        changepoint_found = True
                        break
            if changepoint_found:
                break

        assert not changepoint_found, (
            "changepoint keys found in legacy backend/indicators/orderflow/ — this "
            "test's assumption (changepoint is Nautilus-only) is now stale."
        )

    def test_legacy_strict_validator_without_registry_is_not_the_path_used(self) -> None:
        """Sin IndicatorRegistry, validate_strategy_dict_strict no puede
        pronunciarse sobre existencia — documenta que esa NO es la ruta real."""
        yaml_dict = _minimal_strategy("changepoint_detected_5m")
        errors = validate_strategy_dict_strict(
            yaml_dict, allowed_modules=["orderflow"], indicator_registry=None,
        )
        name_errors = [e for e in errors if "changepoint_detected_5m" in e and "no existe" in e]
        assert not name_errors, (
            "Sin registry, validate_strategy_dict_strict no debe pronunciarse sobre "
            "changepoint_detected_5m por nombre (confirma que no es la ruta de "
            "validación real usada)."
        )
