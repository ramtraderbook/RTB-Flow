"""Deletion contract for LB-05 (legacy backtester retirement).

Locks in, after the deletion step, that the retired legacy execution leaves
are PHYSICALLY GONE from the tree:

- ``backend.backtest.{replay, simulator, metrics, report, config,
  indicator_cache}`` and ``backend.execution.backtest_executor`` must not be
  importable (find_spec -> None, import -> ModuleNotFoundError).
- The retained namespaces must stay importable:
  ``backend.backtest.{data_loader, data_downloader,
  indicator_availability, retirement}`` and ``backend.execution``
  (PositionManager / AccountState / PositionConfig are shared with the live
  SignalEngine).
- ``backend.registry_bootstrap`` must still provide
  ``build_backtest_registry`` and ``BacktestRESTStub``.
- No live source under ``backend/``, ``scripts/`` or ``tests/`` may still
  import any of the retired module names (ad-hoc Nautilus-side A/B capture
  scripts under ``backend_nautilus/tests/`` are excluded from this scan).
"""

from __future__ import annotations

import importlib
import importlib.util
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

RETIRED_MODULES = [
    "backend.backtest.replay",
    "backend.backtest.simulator",
    "backend.backtest.metrics",
    "backend.backtest.report",
    "backend.backtest.config",
    "backend.backtest.indicator_cache",
    "backend.execution.backtest_executor",
]

RETAINED_BACKTEST_MODULES = [
    "backend.backtest.data_loader",
    "backend.backtest.data_downloader",
    "backend.backtest.indicator_availability",
    "backend.backtest.retirement",
]


@pytest.mark.parametrize("module_name", RETIRED_MODULES)
def test_retired_module_is_physically_gone(module_name: str) -> None:
    """find_spec must return None (or raise) for every retired module."""
    try:
        spec = importlib.util.find_spec(module_name)
    except ModuleNotFoundError:
        return
    assert spec is None, (
        f"{module_name} is still importable (spec={spec.origin!r}); "
        "the LB-05 deletion contract requires it to be physically gone"
    )


@pytest.mark.parametrize("module_name", RETIRED_MODULES)
def test_retired_module_import_raises_module_not_found(module_name: str) -> None:
    """Importing a retired module must raise ModuleNotFoundError."""
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module(module_name)


@pytest.mark.parametrize("module_name", RETAINED_BACKTEST_MODULES)
def test_retained_backtest_namespaces_still_importable(module_name: str) -> None:
    """The retained backtest submodules must survive the deletion."""
    module = importlib.import_module(module_name)
    assert module is not None


def test_backend_execution_still_exports_shared_live_types() -> None:
    """PositionManager/AccountState/PositionConfig are shared with live code."""
    from backend.execution import AccountState, PositionConfig, PositionManager

    assert PositionManager is not None
    assert AccountState is not None
    assert PositionConfig is not None


def test_registry_bootstrap_still_provides_registry_and_stub() -> None:
    """Registry construction lives in backend.registry_bootstrap post-retirement."""
    from backend.registry_bootstrap import BacktestRESTStub, build_backtest_registry

    assert callable(build_backtest_registry)
    assert BacktestRESTStub is not None


def test_no_source_file_imports_retired_modules() -> None:
    """Repo-wide scan: no .py file under backend/, scripts/ or tests/ may
    import any retired module.

    Excluded from the scan:
    - this test file itself (it names the modules in literals);
    - ``backend_nautilus/tests/`` ad-hoc A/B capture scripts (out of the
      legacy pytest scope; the parent plan tracks those separately).
    """
    pattern = re.compile(
        r"^\s*(?:from\s+backend\.backtest\.(replay|simulator|metrics|report|config|indicator_cache)\s+import"
        r"|import\s+backend\.backtest\.(?:replay|simulator|metrics|report|config|indicator_cache)\b"
        r"|from\s+backend\.execution\.backtest_executor\s+import"
        r"|import\s+backend\.execution\.backtest_executor\b)",
        re.MULTILINE,
    )

    scan_roots = [REPO_ROOT / "backend", REPO_ROOT / "scripts", REPO_ROOT / "tests"]
    excluded_files = {Path(__file__).resolve()}
    excluded_dirs = {REPO_ROOT / "backend_nautilus"}

    offenders: list[str] = []
    scanned = 0
    for root in scan_roots:
        if not root.exists():
            continue
        for path in root.rglob("*.py"):
            resolved = path.resolve()
            if resolved in excluded_files:
                continue
            if any(
                resolved.is_relative_to(excl) for excl in excluded_dirs if excl.exists()
            ):
                continue
            scanned += 1
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            for match in pattern.finditer(text):
                line_no = text.count("\n", 0, match.start()) + 1
                offenders.append(f"{path.relative_to(REPO_ROOT)}:{line_no}")

    assert scanned > 0, "scan found no python files; the scan roots are wrong"
    assert not offenders, (
        "retired legacy backtest modules are still imported by source files; "
        "remove these imports (do not loosen this assertion): "
        + ", ".join(offenders)
    )
