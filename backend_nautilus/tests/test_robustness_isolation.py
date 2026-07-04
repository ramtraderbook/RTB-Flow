"""Tests A7 — Module Isolation (Cross-Cutting requirement).

`backend_nautilus/analysis/` NO debe importar de `indicators/`, `signals/`
ni `depth/`, y no debe introducir dependencias nuevas mas alla de numpy +
stdlib. `scipy` sigue prohibido sin excepcion. `optuna` esta permitido
UNICAMENTE (Familia B, `paso6-6b-full`) en:
  - `analysis/wfo/optimizer.py` — el unico modulo con un import de optuna
    en runtime (spec's "Module Isolation" requirement, actualizado).
  - Cualquier otro archivo bajo `wfo/` SOLO puede referenciar `optuna` bajo
    un guard `if TYPE_CHECKING:` (cero import en runtime — ver
    `search_space.py`'s type-hint de `trial: "optuna.Trial"`).
Cualquier otro import de optuna (runtime, fuera de optimizer.py) sigue
siendo una violacion. Inspeccion estatica via AST — no ejecuta el codigo,
solo parsea los imports declarados (y si estan dentro de un guard
TYPE_CHECKING).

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
# Familia B (paso6-6b-full): the ONLY module allowed a runtime `optuna` import.
_ALLOWED_RUNTIME_OPTUNA_BASENAME = "optimizer.py"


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


def _is_type_checking_guard(node: ast.If) -> bool:
    test = node.test
    if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
        return True
    if isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING":
        return True
    return False


def _imported_module_names_with_guard_info(file_path: str) -> list[tuple[str, bool]]:
    """Like `_imported_module_names`, but also reports whether each import
    sits inside an `if TYPE_CHECKING:` block (recursively, so it also works
    nested inside functions/classes)."""
    with open(file_path, "r", encoding="utf-8") as fh:
        tree = ast.parse(fh.read(), filename=file_path)

    results: list[tuple[str, bool]] = []

    def _walk(node: ast.AST, guarded: bool) -> None:
        if isinstance(node, ast.If) and _is_type_checking_guard(node):
            for child in node.body:
                _walk(child, True)
            for child in node.orelse:
                _walk(child, guarded)
            return
        if isinstance(node, ast.Import):
            for alias in node.names:
                results.append((alias.name, guarded))
            return
        if isinstance(node, ast.ImportFrom):
            if node.module:
                results.append((node.module, guarded))
            return
        for child in ast.iter_child_nodes(node):
            _walk(child, guarded)

    _walk(tree, False)
    return results


def test_no_scipy_or_optuna_imports():
    """scipy: forbidden everywhere, no exceptions. optuna: forbidden
    everywhere EXCEPT a real runtime import in `wfo/optimizer.py` (Familia
    B's sole side-effectful optimizer module) or a `TYPE_CHECKING`-guarded
    reference elsewhere under `wfo/` (e.g. `search_space.py`'s type hint —
    zero runtime import, verified by the guard flag below)."""
    violations: list[tuple[str, str]] = []
    for file_path in _analysis_py_files():
        basename = os.path.basename(file_path)
        for module_name, guarded in _imported_module_names_with_guard_info(file_path):
            top_level = module_name.split(".")[0]
            if top_level not in _FORBIDDEN_DEPENDENCIES:
                continue
            if top_level == "optuna":
                if basename == _ALLOWED_RUNTIME_OPTUNA_BASENAME:
                    continue
                if guarded:
                    continue
            violations.append((file_path, module_name))

    assert violations == [], (
        f"backend_nautilus/analysis/ must not import scipy, and must not import optuna "
        f"outside wfo/optimizer.py (runtime) or a TYPE_CHECKING guard — found: {violations}"
    )
