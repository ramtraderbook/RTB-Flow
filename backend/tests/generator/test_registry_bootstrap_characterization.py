"""LB-02/LB-05 retained-contract characterization — Generator registry bootstrap.

Characterization of the Generator-side preparation path that LB-03 extracted
into ``backend/registry_bootstrap.py`` and LB-05 kept as the sole registry
source once the legacy execution leaves were deleted:

  - the bootstrap returns ``(registry, general, orderflow)`` — tuple shape,
    module order, flags, no-network REST stub, and no depth module;
  - ``backend.backtest`` no longer eagerly imports the execution classes
    (and, post LB-05, the execution modules are physically deleted — pinned
    by ``backend/tests/test_backtest_deletion_contract.py``);
  - ``backend/generator/engine_policy.py`` legacy-engine rejection rule is a
    pure predicate with a stable, actionable message.

All offline: constructing the bootstrap touches no network and no services.
"""
from __future__ import annotations

import asyncio

import pytest

import backend.backtest as backtest_package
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


# The ``_setup_modules`` delegator tests were deleted with the replay module
# (LB-05); ``build_backtest_registry()`` above is now the sole registry source.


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
