"""Tests for LLM Generator indicator catalog description precedence.

Contract (spec: orderflow-signal-wiring): metadata `desc` > authored
`semantic_description` (semantic_catalog.yaml) > "(sin descripción)". The
generic filler `f"Indicador {key} del módulo {mod_name}"` MUST NOT pre-empt
an authored `semantic_description`.
"""
from __future__ import annotations

from backend.generator.llm_designer.indicator_catalog import (
    _build_general_from_metadata,
    serialize_catalog_for_prompt,
)


def test_build_general_from_metadata_no_generic_filler_when_desc_missing() -> None:
    """When metadata has no 'desc'/'description', the built entry's description
    must be empty (falsy), NOT the generic 'Indicador {key} del módulo {mod}' filler.

    This lets serialize_catalog_for_prompt's semantic_description fallback kick in
    instead of being pre-empted by build-time filler text.
    """
    metadata = {"value_area_state_4h": {"type": "str"}}
    entries = _build_general_from_metadata(
        metadata, "general", ["fast", "precise", "full"],
    )
    entry = next(e for e in entries if e["name"] == "value_area_state_4h")
    assert entry["description"] == ""
    assert "Indicador" not in entry["description"]


def test_build_general_from_metadata_uses_meta_desc_when_present() -> None:
    """When metadata provides 'desc', it must be used as the description verbatim."""
    metadata = {"vpoc_4h": {"type": "float", "desc": "VPOC del período 4h."}}
    entries = _build_general_from_metadata(
        metadata, "general", ["fast", "precise", "full"],
    )
    entry = next(e for e in entries if e["name"] == "vpoc_4h")
    assert entry["description"] == "VPOC del período 4h."


def test_serialize_catalog_semantic_description_surfaces_without_meta_desc() -> None:
    """GIVEN a key has no module metadata desc but has semantic_description,
    THEN the prompt text shows the authored semantic_description, not the filler."""
    catalog = {
        "general": [
            {"name": "value_area_state_4h", "module": "general", "type": "str", "description": ""},
        ]
    }
    semantic_lookup = {
        "value_area_state_4h": {
            "semantic_description": "Estado del precio respecto a la Value Area de 4h.",
            "family": "volume_profile",
            "horizon": "macro_context",
            "role_hint": "filter",
        }
    }
    text = serialize_catalog_for_prompt(catalog, semantic_lookup=semantic_lookup)
    assert "Estado del precio respecto a la Value Area de 4h." in text
    assert "Indicador value_area_state_4h" not in text


def test_serialize_catalog_meta_desc_wins_over_semantic_description() -> None:
    """GIVEN a key has BOTH a module metadata desc and a semantic_description,
    THEN the prompt shows the module metadata desc."""
    catalog = {
        "general": [
            {
                "name": "vpoc_4h",
                "module": "general",
                "type": "float",
                "description": "VPOC del período 4h (metadata).",
            },
        ]
    }
    semantic_lookup = {
        "vpoc_4h": {
            "semantic_description": "Should NOT be shown — metadata desc wins.",
            "family": "volume_profile",
            "horizon": "macro_context",
            "role_hint": "filter",
        }
    }
    text = serialize_catalog_for_prompt(catalog, semantic_lookup=semantic_lookup)
    assert "VPOC del período 4h (metadata)." in text
    assert "Should NOT be shown" not in text


def test_serialize_catalog_classic_path_falls_back_to_sin_descripcion() -> None:
    """Classic path (semantic_lookup=None): unchanged behavior — empty description
    falls back to '(sin descripción)', never the generic filler."""
    catalog = {
        "general": [
            {"name": "some_key", "module": "general", "type": "str", "description": ""},
        ]
    }
    text = serialize_catalog_for_prompt(catalog, semantic_lookup=None)
    assert "(sin descripción)" in text
    assert "Indicador some_key" not in text
