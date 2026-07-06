"""Delta/CVD forensic-audit finding #1.

`delta_cumulative_session` was removed from the semantic catalog: it is broken by
design in the Legacy engine (summed ~5x across overlapping TF windows) and is not
published by the canonical Nautilus engine, so any strategy referencing it fails
closed there (condition -> False -> silently dead). The correct daily session
cumulative delta is `cvd_5m`.

Removing it from the catalog means the semantic validator no longer advertises it
to the LLM Generator, and a manually authored YAML that references it is now
rejected at authoring time (fail-loud) instead of silently dead at runtime.
"""
from __future__ import annotations

from backend.signals.semantic_validator import load_semantic_catalog


def test_delta_cumulative_session_absent_from_catalog() -> None:
    catalog = load_semantic_catalog()
    assert "delta_cumulative_session" not in catalog, (
        "delta_cumulative_session must not be advertised in the semantic catalog "
        "(broken metric, unpublished in canonical Nautilus)"
    )


def test_cvd_5m_is_present_as_the_correct_replacement() -> None:
    catalog = load_semantic_catalog()
    assert "cvd_5m" in catalog, (
        "cvd_5m is the correct daily session cumulative delta and must stay in the catalog"
    )
