"""LB-02 retained-contract characterization — Generator registry bootstrap.

Baseline characterization of the Generator-side preparation path that LB-03
will extract into ``backend/registry_bootstrap.py``. These tests pin the
CURRENT contract so the extraction preserves it byte-for-byte in semantics:

  - ``worker.py`` bootstrap consumes ``BacktestReplay()._setup_modules()``
    as ``(registry, _, _)`` — tuple shape, module order, flags, no-network
    REST stub, and no depth module (full mode is retired fail-loud).
  - ``backend.backtest`` eager import coupling still exposes the execution
    classes at package level (the coupling LB-03 decouples; this pins what
    must NOT break silently until then).
  - ``backend/generator/engine_policy.py`` legacy-engine rejection rule is a
    pure predicate with a stable, actionable message.

All offline: constructing the bootstrap touches no network and no services.
"""
from __future__ import annotations

import asyncio
import inspect

import pytest

import backend.backtest as backtest_package
from backend.backtest.replay import BacktestReplay, _BacktestRESTStub
from backend.generator.engine_policy import (
    LEGACY_ENGINE_RETIRED_MSG,
    is_legacy_engine_requested,
)


class TestWorkerRegistryBootstrap:
    """worker.py:239-247 bootstrap contract (precise path)."""

    @pytest.fixture()
    def bootstrap(self):
        """Mirrors the worker's construction: replay._setup_modules()."""
        return BacktestReplay()._setup_modules()

    def test_tuple_shape_worker_consumes(self, bootstrap) -> None:
        registry, _, _ = bootstrap
        assert registry is not None

    def test_registry_has_general_then_orderflow(self, bootstrap) -> None:
        registry, _, _ = bootstrap
        assert list(registry.get_all_modules().keys()) == ["general", "orderflow"]

    def test_general_module_flags(self, bootstrap) -> None:
        _, general_mod, _ = bootstrap
        assert general_mod._backtest_mode is True
        assert general_mod.module_name == "general"

    def test_rest_dependency_is_network_free_stub(self, bootstrap) -> None:
        _, general_mod, _ = bootstrap
        assert isinstance(general_mod._rest, _BacktestRESTStub)
        assert asyncio.run(general_mod._rest.get_klines()) == []

    def test_no_depth_module_registered(self, bootstrap) -> None:
        registry, _, _ = bootstrap
        assert "depth" not in registry.get_all_modules()

    def test_snapshot_keys(self, bootstrap) -> None:
        registry, _, _ = bootstrap
        assert set(registry.get_snapshot().keys()) == {"general", "orderflow"}

    def test_setup_modules_is_sync(self) -> None:
        """worker.py calls it without await — must stay synchronous."""
        assert not inspect.iscoroutinefunction(BacktestReplay._setup_modules)

    def test_setup_modules_full_is_async_and_raises(self) -> None:
        """worker.py awaits it for backtest_mode == 'full' — retired fail-loud."""
        assert inspect.iscoroutinefunction(BacktestReplay._setup_modules_full)
        replay = BacktestReplay()
        with pytest.raises(RuntimeError, match="RETIRADO"):
            asyncio.run(replay._setup_modules_full())


class TestBacktestPackageImportCoupling:
    """backend/backtest/__init__.py eager execution imports (LB-03 baseline).

    Pins the CURRENT package surface: importing the package eagerly imports
    and re-exports the execution classes. LB-03 decouples this; until then,
    these attributes must keep resolving so retained importers don't break.
    """

    def test_replay_class_exported(self) -> None:
        assert backtest_package.BacktestReplay is BacktestReplay

    def test_execution_classes_exported(self) -> None:
        assert hasattr(backtest_package, "BacktestConfig")
        assert hasattr(backtest_package, "TradeSimulator")
        assert hasattr(backtest_package, "SimulatedTrade")
        assert hasattr(backtest_package, "BacktestMetrics")
        assert hasattr(backtest_package, "ReportGenerator")


class TestLegacyEnginePolicy:
    """engine_policy: single source of the retired-engine rejection rule."""

    def test_false_use_nautilus_is_legacy(self) -> None:
        assert is_legacy_engine_requested(False) is True

    def test_true_use_nautilus_is_not_legacy(self) -> None:
        assert is_legacy_engine_requested(True) is False

    def test_message_is_actionable(self) -> None:
        assert "use_nautilus=false" in LEGACY_ENGINE_RETIRED_MSG
        assert "Nautilus" in LEGACY_ENGINE_RETIRED_MSG

    def test_predicate_is_pure(self) -> None:
        """No I/O or globals: same input, same output, no side effects."""
        assert is_legacy_engine_requested(False) == is_legacy_engine_requested(False)
        assert is_legacy_engine_requested(True) != is_legacy_engine_requested(False)
