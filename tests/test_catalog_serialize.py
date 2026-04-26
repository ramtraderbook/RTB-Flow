"""
test_catalog_serialize.py — Tests para serialize_catalog_for_prompt().

Cubre la regresión donde type y description vacíos emitían líneas como:
  `delta_5m [family=..., ...] | type:  |`

Fix: fallback a semantic_description si runtime description es vacío;
     fallback a 'str' si runtime type es vacío.
"""
from __future__ import annotations

import pytest

from backend.generator.llm_designer.indicator_catalog import serialize_catalog_for_prompt


# ─── Fixtures ─────────────────────────────────────────────────────────────────

@pytest.fixture
def catalog_with_populated_entries() -> dict:
    """Catálogo con type y description poblados."""
    return {
        "orderflow": [
            {
                "name": "delta_5m",
                "module": "orderflow",
                "type": "float",
                "description": "Delta de la barra 5m",
                "backtest_modes": ["precise"],
            },
            {
                "name": "cvd_5m",
                "module": "orderflow",
                "type": "float",
                "description": "Cumulative Volume Delta 5m",
                "backtest_modes": ["precise"],
            },
        ]
    }


@pytest.fixture
def catalog_with_empty_type_desc() -> dict:
    """Catálogo con type y description vacíos (reproduce la regresión)."""
    return {
        "orderflow": [
            {
                "name": "delta_5m",
                "module": "orderflow",
                "type": "",
                "description": "",
                "backtest_modes": ["precise"],
            },
        ]
    }


@pytest.fixture
def semantic_lookup_full() -> dict:
    """Lookup semántico con family/horizon/role_hint y semantic_description."""
    return {
        "delta_5m": {
            "family": "orderflow",
            "horizon": "scalping",
            "role_hint": "trigger",
            "semantic_description": "Delta acumulado de la barra de 5 minutos",
        },
        "cvd_5m": {
            "family": "orderflow",
            "horizon": "scalping",
            "role_hint": "context",
            "semantic_description": "CVD acumulado 5m",
        },
    }


# ─── Tests ────────────────────────────────────────────────────────────────────


class TestSerializeCatalogForPromptFix:
    """Regresión #612 — type y description vacíos en líneas del prompt."""

    def test_populated_entries_show_type_and_description(
        self, catalog_with_populated_entries, semantic_lookup_full
    ) -> None:
        """Con entries poblados, type y description deben aparecer no vacíos."""
        result = serialize_catalog_for_prompt(
            catalog_with_populated_entries,
            semantic_lookup=semantic_lookup_full,
        )
        assert "| type: float |" in result, f"Debe contener 'type: float'. Got:\n{result}"
        assert "Delta de la barra 5m" in result, f"Debe contener description. Got:\n{result}"

    def test_empty_type_falls_back_to_str(
        self, catalog_with_empty_type_desc, semantic_lookup_full
    ) -> None:
        """Si runtime type es vacío, debe emitir 'str' y no quedarse vacío."""
        result = serialize_catalog_for_prompt(
            catalog_with_empty_type_desc,
            semantic_lookup=semantic_lookup_full,
        )
        # NO debe haber "type:  |" (type vacío)
        assert "| type:  |" not in result, (
            f"No debe haber type vacío. Got:\n{result}"
        )
        # Debe tener fallback 'str'
        assert "| type: str |" in result, (
            f"Debe usar fallback 'str' para type vacío. Got:\n{result}"
        )

    def test_empty_description_falls_back_to_semantic_description(
        self, catalog_with_empty_type_desc, semantic_lookup_full
    ) -> None:
        """Si runtime description es vacío, debe usar semantic_description del catálogo semántico."""
        result = serialize_catalog_for_prompt(
            catalog_with_empty_type_desc,
            semantic_lookup=semantic_lookup_full,
        )
        assert "Delta acumulado de la barra de 5 minutos" in result, (
            f"Debe usar semantic_description como fallback. Got:\n{result}"
        )

    def test_empty_description_no_semantic_falls_back_to_sin_descripcion(self) -> None:
        """Si description vacío y semantic no provee, usar '(sin descripción)'."""
        catalog = {
            "orderflow": [
                {
                    "name": "delta_5m",
                    "module": "orderflow",
                    "type": "float",
                    "description": "",
                    "backtest_modes": ["precise"],
                }
            ]
        }
        # semantic_lookup sin semantic_description
        semantic = {
            "delta_5m": {
                "family": "orderflow",
                "horizon": "scalping",
                "role_hint": "trigger",
                # sin semantic_description
            }
        }
        result = serialize_catalog_for_prompt(catalog, semantic_lookup=semantic)
        assert "(sin descripción)" in result, (
            f"Debe usar '(sin descripción)' como fallback final. Got:\n{result}"
        )

    def test_family_horizon_role_present_in_output(
        self, catalog_with_populated_entries, semantic_lookup_full
    ) -> None:
        """family/horizon/role deben aparecer en la línea del indicador."""
        result = serialize_catalog_for_prompt(
            catalog_with_populated_entries,
            semantic_lookup=semantic_lookup_full,
        )
        assert "family=orderflow" in result
        assert "horizon=scalping" in result
        assert "role=trigger" in result

    def test_no_semantic_lookup_classic_format(
        self, catalog_with_populated_entries
    ) -> None:
        """Sin semantic_lookup, formato clásico sin brackets semánticos."""
        result = serialize_catalog_for_prompt(
            catalog_with_populated_entries,
            semantic_lookup=None,
        )
        assert "[family=" not in result, "Sin semantic_lookup no debe haber brackets."
        assert "| type: float |" in result
        assert "Delta de la barra 5m" in result

    def test_classic_mode_empty_type_falls_back(self) -> None:
        """En modo clásico (sin semantic_lookup), type vacío también usa fallback 'str'."""
        catalog = {
            "orderflow": [
                {
                    "name": "delta_5m",
                    "module": "orderflow",
                    "type": "",
                    "description": "Delta 5m",
                    "backtest_modes": ["precise"],
                }
            ]
        }
        result = serialize_catalog_for_prompt(catalog, semantic_lookup=None)
        assert "| type:  |" not in result
        assert "| type: str |" in result

    def test_line_format_structure_with_semantic(
        self, catalog_with_populated_entries, semantic_lookup_full
    ) -> None:
        """Estructura de línea debe ser exactamente: `name` [meta] | type: X | desc."""
        result = serialize_catalog_for_prompt(
            catalog_with_populated_entries,
            semantic_lookup=semantic_lookup_full,
        )
        # Verificar que delta_5m tiene el formato correcto
        lines = result.split("\n")
        delta_line = next((l for l in lines if "delta_5m" in l), None)
        assert delta_line is not None, "Debe haber línea con delta_5m"
        assert "[family=orderflow" in delta_line
        assert "| type: float |" in delta_line
        assert "Delta de la barra 5m" in delta_line
