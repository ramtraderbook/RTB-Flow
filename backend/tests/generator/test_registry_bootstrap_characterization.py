"""LB-02 retained-contract characterization — Generator registry bootstrap.

Characterization of the Generator-side preparation path that LB-03 extracted
into ``backend/registry_bootstrap.py``. These tests pin that contract so the
extraction keeps it byte-for-byte in semantics:

  - the bootstrap returns ``(registry, general, orderflow)`` — tuple shape,
    module order, flags, no-network REST stub, and no depth module (full
    mode is retired fail-loud);
  - ``backend.backtest`` no longer eagerly imports the execution classes
    (the LB-03 decoupled contract; the package stays import-light);
  - ``backend/generator/engine_policy.py`` legacy-engine rejection rule is a
    pure predicate with a stable, actionable message.

All offline: constructing the bootstrap touches no network and no services.
"""
from __future__ import annotations

import asyncio
import inspect

import pytest

import backend.backtest as backtest_package
from backend.backtest.replay import BacktestReplay
from backend.generator.engine_policy import (
    LEGACY_ENGINE_RETIRED_MSG,
    is_legacy_engine_requested,
)
from backend.registry_bootstrap import BacktestRESTStub, build_backtest_registry


class TestWorkerRegistryBootstrap:
    """worker.py precise-path bootstrap contract (build_backtest_registry)."""

    @pytest.fixture()
    def bootstrap(self):
        """Mirrors the worker's construction: build_backtest_registry()."""
        return build_backtest_registry()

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
        assert isinstance(general_mod._rest, BacktestRESTStub)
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

    def test_setup_modules_delegates_to_shared_bootstrap(self) -> None:
        """The replay method is now a thin delegator (LB-03)."""
        replay_registry, replay_general, replay_orderflow = (
            BacktestReplay()._setup_modules()
        )
        assert list(replay_registry.get_all_modules().keys()) == ["general", "orderflow"]
        assert replay_general._backtest_mode is True
        assert isinstance(replay_general._rest, BacktestRESTStub)
        assert replay_registry.get_module("general") is replay_general
        assert replay_registry.get_module("orderflow") is replay_orderflow

    def test_setup_modules_full_is_async_and_raises(self) -> None:
        """worker.py awaits it for backtest_mode == 'full' — retired fail-loud."""
        assert inspect.iscoroutinefunction(BacktestReplay._setup_modules_full)
        replay = BacktestReplay()
        with pytest.raises(RuntimeError, match="RETIRADO"):
            asyncio.run(replay._setup_modules_full())


class TestBacktestPackageImportCoupling:
    """backend/backtest/__init__.py decoupled contract (LB-03).

    The package no longer eagerly imports the legacy execution modules.
    The CamelCase execution class names must no longer be re-exported at
    package level (submodule imports only bind lowercase module attributes,
    so these assertions are stable regardless of session import order).
    sys.modules cleanliness of the package/submodule imports is pinned by
    ``backend/tests/test_backtest_import_decoupling.py`` (subprocess-based).
    """

    def test_replay_class_not_reexported(self) -> None:
        assert not hasattr(backtest_package, "BacktestReplay")

    def test_execution_classes_not_reexported(self) -> None:
        assert not hasattr(backtest_package, "BacktestConfig")
        assert not hasattr(backtest_package, "TradeSimulator")
        assert not hasattr(backtest_package, "SimulatedTrade")
        assert not hasattr(backtest_package, "BacktestMetrics")
        assert not hasattr(backtest_package, "ReportGenerator")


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
