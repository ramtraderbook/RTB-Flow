"""LB-03 dependency test — registry bootstrap extraction + import decoupling.

Behavior contract introduced by LB-03
(docs/LEGACY_BACKTEST_RETIREMENT_PLAN.md, "EXTRACT" rows):

  1. ``backend.registry_bootstrap`` builds the backtest IndicatorRegistry
     (general → orderflow order, network-free REST stub, ``_backtest_mode``
     flag, no depth module) WITHOUT importing ``backend.backtest.replay``.
  2. ``backend/backtest/__init__.py`` no longer eagerly imports the legacy
     execution modules: importing the package — or a shared retained
     submodule (``data_loader`` / ``indicator_availability``) — must leave
     ``replay`` / ``simulator`` / ``metrics`` / ``report`` / ``config`` out
     of ``sys.modules``.
  3. ``backend.backtest.replay`` keeps a thin ``_setup_modules()`` delegator
     and the ``_BacktestRESTStub`` alias for retained callers
     (``backend/execution/backtest_executor.py``, existing tests/scripts).
  4. The Generator worker's precise path builds its registry via
     ``build_backtest_registry()`` — it must succeed with
     ``backend.backtest.replay`` unimportable (verified in a subprocess with
     a meta-path blocker), and never instantiate ``BacktestReplay``.

Subprocesses are used wherever session-level import order could pollute
``sys.modules``; every child runs with ``-B`` and bytecode writing disabled.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]

_BANNED_EXECUTION_MODULES = [
    "backend.backtest.replay",
    "backend.backtest.simulator",
    "backend.backtest.metrics",
    "backend.backtest.report",
    "backend.backtest.config",
]

_CLEAN_IMPORT_SNIPPET = """
import sys
sys.path.insert(0, __ROOT__)
import __MODULE__
banned = __BANNED__
leaked = [name for name in banned if name in sys.modules]
print("LEAKED=" + ",".join(leaked))
"""


def _run_py(code: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONNOUSERSITE"] = "1"
    return subprocess.run(
        [sys.executable, "-B", "-c", code],
        cwd=str(_REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )


# ────────────────────────────────────────────────────────────────────────
# 1. backend.registry_bootstrap — the extracted bootstrap module
# ────────────────────────────────────────────────────────────────────────


class TestRegistryBootstrapModule:
    """build_backtest_registry(): unchanged semantics, replay-free import."""

    def test_build_returns_registry_tuple(self) -> None:
        from backend.registry_bootstrap import build_backtest_registry

        registry, general_mod, orderflow_mod = build_backtest_registry()
        assert registry is not None
        assert list(registry.get_all_modules().keys()) == ["general", "orderflow"]
        assert general_mod.module_name == "general"
        assert orderflow_mod.module_name == "orderflow"

    def test_general_module_flags_and_stub(self) -> None:
        from backend.registry_bootstrap import BacktestRESTStub, build_backtest_registry

        _, general_mod, _ = build_backtest_registry()
        assert general_mod._backtest_mode is True  # suppress per-cycle log spam
        assert isinstance(general_mod._rest, BacktestRESTStub)
        result = asyncio.run(general_mod._rest.get_klines())
        assert result == []
        assert isinstance(result, list)

    def test_no_depth_module_registered(self) -> None:
        from backend.registry_bootstrap import build_backtest_registry

        registry, _, _ = build_backtest_registry()
        assert "depth" not in registry.get_all_modules()
        assert registry.get_module("depth") is None

    def test_snapshot_keys_match_modules(self) -> None:
        from backend.registry_bootstrap import build_backtest_registry

        registry, _, _ = build_backtest_registry()
        assert set(registry.get_snapshot().keys()) == {"general", "orderflow"}

    def test_import_does_not_pull_replay(self) -> None:
        """The whole point of the extraction: bootstrap without replay."""
        code = (
            "import sys\n"
            f"sys.path.insert(0, {str(_REPO_ROOT)!r})\n"
            "import backend.registry_bootstrap as rb\n"
            "banned = " + repr(_BANNED_EXECUTION_MODULES) + "\n"
            "leaked = [name for name in banned if name in sys.modules]\n"
            'print("LEAKED=" + ",".join(leaked))\n'
            "registry, general_mod, orderflow_mod = rb.build_backtest_registry()\n"
            'assert list(registry.get_all_modules().keys()) == ["general", "orderflow"]\n'
            'print("OK")\n'
        )
        proc = _run_py(code)
        assert proc.returncode == 0, proc.stderr
        leaked_line = next(
            line for line in proc.stdout.splitlines() if line.startswith("LEAKED=")
        )
        assert leaked_line == "LEAKED=", leaked_line
        assert "OK" in proc.stdout

    def test_is_synchronous(self) -> None:
        """The worker calls it without await — must stay synchronous."""
        import inspect

        from backend.registry_bootstrap import build_backtest_registry

        assert not inspect.iscoroutinefunction(build_backtest_registry)


# ────────────────────────────────────────────────────────────────────────
# 2. backend.backtest package — eager execution imports removed
# ────────────────────────────────────────────────────────────────────────


class TestBacktestPackageDecoupling:
    """Importing the package / shared submodules keeps execution out."""

    @pytest.mark.parametrize(
        "module",
        [
            "backend.backtest",
            "backend.backtest.data_loader",
            "backend.backtest.indicator_availability",
        ],
    )
    def test_import_leaves_execution_modules_unloaded(self, module) -> None:
        code = (
            _CLEAN_IMPORT_SNIPPET
            .replace("__ROOT__", repr(str(_REPO_ROOT)))
            .replace("__MODULE__", module)
            .replace("__BANNED__", repr(_BANNED_EXECUTION_MODULES))
        )
        proc = _run_py(code)
        assert proc.returncode == 0, proc.stderr
        leaked_line = next(
            line for line in proc.stdout.splitlines() if line.startswith("LEAKED=")
        )
        assert leaked_line == "LEAKED=", (
            f"importing {module} pulled in legacy execution modules: {leaked_line}"
        )

    def test_execution_class_names_not_reexported(self) -> None:
        """Package-level re-exports of the legacy execution classes are gone.

        Submodule imports only bind lowercase module attributes on the
        package, so these CamelCase names can only exist via eager imports
        inside ``backend/backtest/__init__.py`` — stable to assert in-session.
        """
        import backend.backtest as backtest_package

        assert not hasattr(backtest_package, "BacktestReplay")
        assert not hasattr(backtest_package, "BacktestConfig")
        assert not hasattr(backtest_package, "TradeSimulator")
        assert not hasattr(backtest_package, "SimulatedTrade")
        assert not hasattr(backtest_package, "BacktestMetrics")
        assert not hasattr(backtest_package, "ReportGenerator")


# ────────────────────────────────────────────────────────────────────────
# 3. replay.py — thin delegator + retained alias
# ────────────────────────────────────────────────────────────────────────


class TestReplayDelegator:
    """BacktestReplay._setup_modules() delegates; alias stays importable."""

    def test_setup_modules_delegates_to_shared_bootstrap(self) -> None:
        from backend.backtest.replay import BacktestReplay
        from backend.registry_bootstrap import build_backtest_registry

        (registry, general_mod, orderflow_mod) = BacktestReplay()._setup_modules()
        assert list(registry.get_all_modules().keys()) == ["general", "orderflow"]
        assert general_mod._backtest_mode is True
        assert registry.get_module("general") is general_mod
        assert registry.get_module("orderflow") is orderflow_mod

    def test_replay_stub_alias_is_shared_stub(self) -> None:
        import backend.backtest.replay as replay_mod
        from backend.registry_bootstrap import BacktestRESTStub

        assert replay_mod._BacktestRESTStub is BacktestRESTStub


# ────────────────────────────────────────────────────────────────────────
# 4. Generator worker — precise bootstrap without replay (subprocess)
# ────────────────────────────────────────────────────────────────────────

_WORKER_PRECISE_SNIPPET = '''
import asyncio
import importlib.abc
import sys

sys.path.insert(0, __ROOT__)


class _ReplayBlocker(importlib.abc.MetaPathFinder):
    """Makes 'backend.backtest.replay' unimportable for this child process."""

    def find_spec(self, fullname, path=None, target=None):
        if fullname == "backend.backtest.replay":
            raise ImportError("backend.backtest.replay blocked by LB-03 decoupling test")
        return None


sys.meta_path.insert(0, _ReplayBlocker())

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

ROW = {
    "run_id": "decouple_probe",
    "run_type": "llm",
    "source": "web",
    "direction": "LONG",
    "backtest_mode": "precise",
    "date_from": "2026-01-01",
    "date_to": "2026-01-10",
    "max_iterations": 1,
    "initial_capital": 1000.0,
    "leverage": 2,
    "indicator_filters": '["general"]',
    "config_json": '{"use_nautilus": true}',
}

SUMMARY = SimpleNamespace(
    stop_reason=None,
    best_fitness=0.0,
    passed_count=0,
    failed_count=0,
    total_cost_usd=0.0,
)

connection = MagicMock()
connection.execute = AsyncMock()
connection.commit = AsyncMock()
connection.close = AsyncMock()
storage = MagicMock()
engine = MagicMock()
engine.run_llm = AsyncMock(return_value=SUMMARY)
engine.is_paused = False

with patch.dict("os.environ", {"BINANCE_API_KEY": "test", "BINANCE_API_SECRET": "test"}), \
     patch("backend.generator.worker._open_db", AsyncMock(return_value=connection)), \
     patch("backend.generator.worker._fetch_run_row", AsyncMock(return_value=ROW)), \
     patch("backend.generator.worker._check_stop_requested", AsyncMock(return_value=False)), \
     patch("backend.generator.worker._check_pause_requested", AsyncMock(return_value=False)), \
     patch("backend.storage.database.Database"), \
     patch("backend.generator.storage.GeneratorStorage", return_value=storage), \
     patch("backend.generator.engine.GeneratorEngine") as engine_cls:
    import backend.generator.worker as worker

    asyncio.run(worker._run("decouple_probe", "fake.db", "data"))

assert engine_cls.call_args is not None, "worker never constructed GeneratorEngine"
registry = engine_cls.call_args.kwargs["indicator_registry"]
assert list(registry.get_all_modules().keys()) == ["general", "orderflow"]
assert "backend.backtest.replay" not in sys.modules
print("OK")
'''


class TestWorkerPreciseBootstrapDecoupled:
    """worker._run() precise path works with backend.backtest.replay blocked."""

    def test_worker_bootstrap_without_replay_module(self) -> None:
        code = _WORKER_PRECISE_SNIPPET.replace("__ROOT__", repr(str(_REPO_ROOT)))
        proc = _run_py(code)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "OK" in proc.stdout
