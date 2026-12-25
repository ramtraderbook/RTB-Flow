"""T18/S17 — supervised testnet execution for intrabar strategies.

Covers the shared testnet-exec scope policy, the four protections installed by
the launcher through ``main()`` (native brackets, data pump, periodic mass
status and the project's execution client), dry-run safety, and the HTTP API
and supervisor entry points.  No network, no node, no orders, no .env.
"""
from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from backend_nautilus.signals.strategy_loader import load_strategies
from backend_nautilus.tests.test_intrabar_evaluation import _write_yaml


class _BoundaryReached(RuntimeError):
    pass


def _write_live_probe(tmp_path, name, *, mode, entry_order=None):
    evaluation = (
        {"mode": "interval", "interval_seconds": 0.5}
        if mode == "interval" else {"mode": "on_change"}
    )
    extra = None
    if entry_order is not None:
        extra = {"execution": {"entry_order": entry_order, "max_slippage_bps": 10}}
    _write_yaml(tmp_path, name, evaluation=evaluation, extra=extra)


@pytest.mark.parametrize("mode", ["interval", "on_change"])
@pytest.mark.parametrize("entry_order", [None, "limit_fok", "limit_ioc"])
def test_live_scope_testnet_exec_accepts_intrabar_and_tif(tmp_path, mode, entry_order):
    from backend_nautilus.live.live_scope import (
        mainnet_unsupported_reason,
        testnet_exec_unsupported_reason,
    )

    name = f"t18_scope_{mode}_{entry_order or 'market'}"
    _write_live_probe(tmp_path, name, mode=mode, entry_order=entry_order)
    loaded = load_strategies(str(tmp_path), strategy_name=name, strict=True)
    assert testnet_exec_unsupported_reason(loaded) is None
    assert testnet_exec_unsupported_reason(loaded, native_brackets=True) is None
    # Mainnet policy is unchanged by opening supervised testnet.
    assert mainnet_unsupported_reason(loaded) is not None


@pytest.mark.parametrize("mode", ["interval", "on_change"])
@pytest.mark.parametrize("entry_order", [None, "limit_fok", "limit_ioc"])
def test_live_scope_testnet_exec_requires_native_brackets(tmp_path, mode, entry_order):
    from backend_nautilus.live.live_scope import testnet_exec_unsupported_reason

    name = f"t18_scope_no_brackets_{mode}_{entry_order or 'market'}"
    _write_live_probe(tmp_path, name, mode=mode, entry_order=entry_order)
    loaded = load_strategies(str(tmp_path), strategy_name=name, strict=True)
    reason = testnet_exec_unsupported_reason(loaded, native_brackets=False)
    assert reason is not None
    assert name in reason
    assert "native bracket" in reason.lower()


def test_cli_testnet_exec_interval_reaches_all_four_protections_and_dry_run_sends_no_order(
    tmp_path, monkeypatch,
):
    from nautilus_trader.live import node as node_module
    from backend_nautilus.live import binance_exec_client as bec
    import scripts.run_live_nautilus as live

    name = "t18_interval_protections"
    _write_live_probe(tmp_path, name, mode="interval")

    monkeypatch.setattr(live, "_load_dotenv", lambda root: None)
    monkeypatch.setattr(live, "_precheck_market_data_or_exit", lambda *a, **k: None)
    monkeypatch.setattr(live, "_native_bracket_venue_precheck", lambda *a, **k: None)
    monkeypatch.setattr(
        live, "_resolve_session_paths",
        lambda args: tuple(str(tmp_path / f"session_{idx}") for idx in range(4)),
    )
    monkeypatch.setattr(live, "_resolve_flatten_file", lambda args: str(tmp_path / "flatten"))
    monkeypatch.setattr(
        live, "_read_crash_recovery_state",
        lambda *a: {"capital": 1000.0, "position": None, "recovery_status": "ok"},
    )
    monkeypatch.setattr(
        live, "_read_crash_recovery_state_mainnet",
        lambda *a: {"capital": 1000.0, "position": None, "recovery_status": "ok"},
    )
    monkeypatch.setenv("BINANCE_FUTURES_TESTNET_API_KEY", "offline-key")
    monkeypatch.setenv("BINANCE_FUTURES_TESTNET_API_SECRET", "offline-secret")
    monkeypatch.setenv("TESTNET_EXEC_ENABLED", "true")
    monkeypatch.setenv("TESTNET_EXEC_DRY_RUN", "true")
    monkeypatch.delenv("TESTNET_USE_REDUCE_ONLY", raising=False)

    seen = {"nodes": []}

    class FakeConfig:
        execution_gate = None

    class FakeStrategy:
        def __init__(self):
            self._config = FakeConfig()
            self.native_brackets_enabled = False
            self.submitted_orders = []

        def enable_live_native_bracket_exits(self):
            self.native_brackets_enabled = True

        def submit_order(self, *args, **kwargs):
            self.submitted_orders.append((args, kwargs))

    strategy = FakeStrategy()
    built = {}

    def build_strategy(**kwargs):
        built["live_config"] = kwargs["live_config"]
        return [], strategy

    data_pump_calls = []
    mass_status_calls = []

    def fake_data_pump(node, log):
        data_pump_calls.append(node)
        pump = SimpleNamespace()
        node.kernel.data_engine._data_pump = pump
        return pump

    def fake_mass_status(strat, node, captured_clients, instrument_id, log):
        mass_status_calls.append((strat, node, list(captured_clients), instrument_id))
        reconciler = SimpleNamespace(request_read=lambda: None)
        strat._live_mass_status_reconciler = reconciler
        return reconciler

    monkeypatch.setattr(live, "_build_actors_and_strategy", build_strategy)
    monkeypatch.setattr(live, "_install_intrabar_data_pump", fake_data_pump)
    monkeypatch.setattr(live, "_install_intrabar_mass_status", fake_mass_status)
    monkeypatch.setattr(
        live, "_handle_testnet_reconciliation",
        lambda *a, **k: (_ for _ in ()).throw(_BoundaryReached("protections installed")),
    )

    project_clients = []

    class ProjectExecClientFactory:
        used = 0

        @staticmethod
        def create(*args, **kwargs):
            ProjectExecClientFactory.used += 1
            client = object()
            project_clients.append(client)
            return client

    monkeypatch.setattr(bec, "RTBBinanceExecClientFactory", ProjectExecClientFactory)

    class MockNode:
        def __init__(self, *, config):
            self.config = config
            self._exec_factory = None
            self.trader = SimpleNamespace(
                add_actor=lambda actor: None,
                add_strategy=lambda strat: seen.setdefault("strategy", strat),
            )
            self.kernel = SimpleNamespace(
                exec_engine=SimpleNamespace(_clients={}),
                data_engine=SimpleNamespace(),
            )
            seen["nodes"].append(self)

        def add_data_client_factory(self, venue, factory):
            self._data_factory = factory

        def add_exec_client_factory(self, venue, factory):
            self._exec_factory = factory

        def build(self):
            if self._exec_factory is not None:
                client = self._exec_factory.create(
                    None, "BINANCE", self.config, None, None, None,
                )
                self.kernel.exec_engine._clients["BINANCE"] = client

        def run(self):
            raise AssertionError("node.run() must not be reached before the boundary")

        def stop(self):
            pass

        def dispose(self):
            pass

    monkeypatch.setattr(node_module, "TradingNode", MockNode)
    monkeypatch.setattr(sys, "argv", [
        "run_live_nautilus.py", "--strategy", name, "--strategies-dir", str(tmp_path),
        "--testnet-exec", "--session-id", "t18-interval", "--capital", "1000",
        "--leverage", "1", "--allow-latency-unvalidated",
        "--allow-robustness-unvalidated",
    ])

    with pytest.raises(_BoundaryReached, match="protections installed"):
        live.main()

    # 1. Native brackets are forced for the intrabar testnet-exec session and
    #    the strategy opt-in is applied in the runner.
    live_config = built["live_config"]
    assert live_config.testnet_exec is True
    assert live_config.native_bracket_exits is True
    assert strategy.native_brackets_enabled is True

    # 2. The yielding data pump is installed on the testnet node.
    assert data_pump_calls == [seen["nodes"][0]]

    # 3. The periodic mass status reconciler is installed with the project's
    #    execution client instance captured from the registered factory.
    assert ProjectExecClientFactory.used == 1
    assert len(project_clients) == 1
    assert len(mass_status_calls) == 1
    strat_arg, node_arg, captured_clients, _instrument_id = mass_status_calls[0]
    assert strat_arg is strategy
    assert node_arg is seen["nodes"][0]
    assert captured_clients == project_clients

    # 4. TESTNET_EXEC_DRY_RUN=true keeps the gate enabled but dry-run, so an
    #    entry is refused before any order is created or submitted.
    gate = strategy._config.execution_gate
    assert gate is not None
    assert gate.enabled is True
    assert gate.dry_run is True
    assert gate.allow_entry(
        symbol="BTCUSDT-PERP.BINANCE", notional_usdt=400.0, leverage=1,
        current_equity=1000.0,
    ) is False
    assert gate.last_block_reason == "dry_run"
    assert strategy.submitted_orders == []


@pytest.mark.parametrize("mode", ["paper", "testnet"])
def test_http_api_allows_intrabar_only_as_simulated_paper_testnet(tmp_path, monkeypatch, mode):
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend_nautilus.api import live_routes as mod

    name = f"t18_api_{mode}"
    _write_live_probe(tmp_path, name, mode="interval")
    app = FastAPI()
    app.include_router(mod.router)
    spawned = []
    mock_proc = MagicMock()
    mock_proc.pid = 4245
    monkeypatch.setattr(mod, "_get_paper_venv_python", lambda: sys.executable)
    monkeypatch.setattr(mod, "_session_is_live", lambda: False)
    monkeypatch.setattr(mod, "_read_snapshot", lambda *a, **k: {})
    monkeypatch.setattr(mod, "_SESSION_LOG", tmp_path / "session.log")
    monkeypatch.setattr(mod, "_STOP_FILE", tmp_path / "stop.request")
    monkeypatch.setattr(
        mod.subprocess, "Popen",
        lambda *a, **k: spawned.append((a, k)) or mock_proc,
    )
    with TestClient(app) as client:
        resp = client.post("/api/nautilus/live/start", json={
            "strategy": name, "mode": mode,
        })
    assert resp.status_code == 200
    cmd = spawned[0][0][0]
    assert "--testnet-exec" not in cmd
    assert "--real" not in cmd
    assert "--mainnet-exec" not in cmd
    assert "--execution-mode" in cmd and "nautilus_trade_fill" in cmd
    assert ("--testnet" in cmd) is (mode == "testnet")


def test_http_api_never_arms_testnet_exec():
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend_nautilus.api import live_routes as mod

    app = FastAPI()
    app.include_router(mod.router)
    spawned = []
    mod_backup = mod.subprocess.Popen
    mod.subprocess.Popen = lambda *a, **k: spawned.append((a, k))
    try:
        with TestClient(app) as client:
            resp = client.post("/api/nautilus/live/start", json={
                "strategy": "some_strategy", "mode": "testnet-exec",
            })
    finally:
        mod.subprocess.Popen = mod_backup
    assert resp.status_code == 400
    assert spawned == []


@pytest.mark.parametrize("testnet_flag", ["--testnet-exec", "--testnet-e"])
def test_cli_testnet_exec_still_refuses_intrabar_depth_keys_before_network(
    tmp_path, monkeypatch, capsys, testnet_flag,
):
    import scripts.run_live_nautilus as live

    name = "t18_depth_still_refused"
    _write_yaml(
        tmp_path, name,
        evaluation={"mode": "on_change"},
        extra={
            "required_conditions": [{
                "module": "depth", "indicator": "dom_mid_price",
                "operator": ">", "value": 0, "description": "depth key",
            }],
            "macro_entry_gate_enabled": False,
        },
    )
    monkeypatch.setattr(live, "_load_dotenv", lambda root: None)
    monkeypatch.setattr(
        live, "_check_live_feed_coverage",
        lambda *a, **k: pytest.fail("crossed preflight boundary"),
    )
    monkeypatch.setattr(
        live, "_precheck_market_data_or_exit",
        lambda *a, **k: pytest.fail("attempted network precheck"),
    )
    monkeypatch.setattr(sys, "argv", [
        "run_live_nautilus.py", "--strategy", name, "--strategies-dir", str(tmp_path),
        "--allow-screening-depth-live", testnet_flag, "--session-id", "t18-depth",
    ])
    with pytest.raises(SystemExit) as exc:
        live.main()
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "DepthSnapshotActor" in err
    assert "paper" in err.lower()
