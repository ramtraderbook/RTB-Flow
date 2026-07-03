"""Tests A7 — Module Isolation (Cross-Cutting requirement).

`backend_nautilus/analysis/` NO debe importar de `indicators/`, `signals/`
ni `depth/`, y no debe introducir dependencias nuevas mas alla de numpy +
stdlib (nada de scipy/optuna). Inspeccion estatica via AST — no ejecuta el
codigo, solo parsea los imports declarados.

Corre con: .venv-nautilus/Scripts/python.exe -m pytest
backend_nautilus/tests/test_robustness_isolation.py -v
"""

from __future__ import annotations

import ast
import glob
import os

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ANALYSIS_DIR = os.path.join(PROJECT_ROOT, "backend_nautilus", "analysis")

_FORBIDDEN_PACKAGE_SUBSTRINGS = ("indicators", "signals", "depth")
_FORBIDDEN_DEPENDENCIES = ("scipy", "optuna")


def _analysis_py_files() -> list[str]:
    pattern = os.path.join(ANALYSIS_DIR, "**", "*.py")
    return sorted(glob.glob(pattern, recursive=True))


def _imported_module_names(file_path: str) -> list[str]:
    with open(file_path, "r", encoding="utf-8") as fh:
        tree = ast.parse(fh.read(), filename=file_path)

    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                names.append(node.module)
    return names


def test_analysis_tree_has_python_files():
    files = _analysis_py_files()
    assert len(files) > 0, "backend_nautilus/analysis/ should contain .py files"


def test_no_import_from_indicators_signals_or_depth():
    violations: list[tuple[str, str]] = []
    for file_path in _analysis_py_files():
        for module_name in _imported_module_names(file_path):
            for forbidden in _FORBIDDEN_PACKAGE_SUBSTRINGS:
                # Match module paths like "backend_nautilus.indicators.xxx" or a bare
                # "indicators.xxx" — substring-on-dotted-segments check, not a naive
                # substring match (avoids false positives on unrelated names).
                segments = module_name.split(".")
                if forbidden in segments:
                    violations.append((file_path, module_name))

    assert violations == [], (
        f"backend_nautilus/analysis/ must not import from indicators/, signals/, "
        f"depth/ — found: {violations}"
    )


def test_no_scipy_or_optuna_imports():
    violations: list[tuple[str, str]] = []
    for file_path in _analysis_py_files():
        for module_name in _imported_module_names(file_path):
            top_level = module_name.split(".")[0]
            if top_level in _FORBIDDEN_DEPENDENCIES:
                violations.append((file_path, module_name))

    assert violations == [], (
        f"backend_nautilus/analysis/ must not import scipy or optuna — found: {violations}"
    )
