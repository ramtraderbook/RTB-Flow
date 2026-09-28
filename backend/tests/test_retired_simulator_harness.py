"""Regression coverage for the retired simulator validation harness."""

from __future__ import annotations

import importlib.util
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "test_simulator_refactor.py"


def test_retired_simulator_harness_import_has_no_system_exit() -> None:
    """Importing the retired harness must not terminate pytest collection."""
    spec = importlib.util.spec_from_file_location(
        "retired_simulator_harness_import_probe",
        SCRIPT_PATH,
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)

    spec.loader.exec_module(module)

    assert callable(module.main)
