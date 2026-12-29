"""T18/S17 — real TradingNode build for the supervised testnet-exec lane.

These tests do NOT replace the TradingNode with a double.  They run the real
launcher code path (``scripts/run_live_nautilus.py:main``) up to the
reconciliation boundary, with the real Nautilus ``TradingNode`` / builder, the
real Binance exec factory and the real project subclass, offline (fake keys,
no ``.env``, no connect, no network).  They exist because the dry run against
the real testnet (dry1.log) built a node whose exec-client factory was not a
``LiveExecClientFactory`` subclass, so the node ran with no execution client.
"""
from __future__ import annotations

import asyncio
import sys

import pytest

from backend_nautilus.tests.test_intrabar_evaluation import _write_yaml


class _BoundaryReached(RuntimeError):
    pass


def _evaluation(mode: str) -> dict:
    if mode == "interval":
        return {"mode": "interval", "interval_seconds": 0.5}
    if mode == "on_change":
        return {"mode": "on_change"}
    return {"mode": "bar_close"}


def _offline_launcher(monkeypatch, live, tmp_path, name: str, *, mode: str):
    _write_yaml(tmp_path, name, evaluation=_evaluation(mode))
    monkeypatch.setattr(live, "_load_dotenv", lambda root: None)
    monkeypatch.setattr(live, "_precheck_market_data_or_exit", lambda *a, **k: None)
    monkeypatch.setattr(live, "_native_bracket_venue_precheck", lambda *a, **k: None)
    monkeypatch.setattr(
        live, "_resolve_session_paths",
        lambda args: tuple(str(tmp_path / f"session_{idx}") for idx in range(4)),
    )
    monkeypatch.setattr(live, "_resolve_flatten_file", lambda args: str(tmp_path / "flatten"))
    monkeypatch.setenv(
        "RTB_DAILY_LOSS_LEDGER_DIR", str(tmp_path / "daily_loss_ledger"),
    )
    monkeypatch.setattr(
        live, "_DAILY_LOSS_LEDGER_DIR", str(tmp_path / "daily_loss_ledger"),
        raising=False,
    )
    monkeypatch.setattr(
        live, "_read_crash_recovery_state",
        lambda *a: {"capital": 1000.0, "position": None, "recovery_status": "ok"},
    )
    monkeypatch.setattr(
        live, "_read_crash_recovery_state_mainnet",
        lambda *a: {"capital": 1000.0, "position": None, "recovery_status": "ok"},
    )


def _testnet_env(monkeypatch, *, armed: bool):
    monkeypatch.setenv("BINANCE_FUTURES_TESTNET_API_KEY", "offline-key")
    monkeypatch.setenv("BINANCE_FUTURES_TESTNET_API_SECRET", "offline-secret")
    monkeypatch.setenv("TESTNET_EXEC_ENABLED", "true")
    monkeypatch.setenv("TESTNET_EXEC_DRY_RUN", "false" if armed else "true")
    monkeypatch.delenv("TESTNET_USE_REDUCE_ONLY", raising=False)


@pytest.fixture
def live_loop():
    try:
        previous = asyncio.get_event_loop()
    except Exception:
        previous = None
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        yield loop
    finally:
        asyncio.set_event_loop(previous)
        loop.close()


def _run_launcher(monkeypatch, live, node_module, *, argv):
    real_cls = node_module.TradingNode
    nodes = []

    def make_node(*args, **kwargs):
        node = real_cls(*args, **kwargs)
        nodes.append(node)
        return node

    monkeypatch.setattr(node_module, "TradingNode", make_node)
    monkeypatch.setattr(sys, "argv", ["run_live_nautilus.py", *argv])
    return nodes


def _testnet_argv(name, tmp_path):
    return [
        "--strategy", name, "--strategies-dir", str(tmp_path),
        "--testnet-exec", "--session-id", "t18-real", "--capital", "1000",
        "--leverage", "1", "--allow-latency-unvalidated",
        "--allow-robustness-unvalidated",
    ]


@pytest.mark.parametrize(
    "mode,armed",
    [("interval", False), ("on_change", True)],
)
def test_real_trading_node_testnet_exec_wires_project_client_pump_and_mass_status(
    tmp_path, monkeypatch, live_loop, mode, armed,
):
    from nautilus_trader.adapters.binance.futures.execution import (
        BinanceFuturesExecutionClient,
    )
    from nautilus_trader.live import node as node_module
    from nautilus_trader.live.factories import LiveExecClientFactory

    import backend_nautilus.live.binance_exec_client as bec
    import scripts.run_live_nautilus as live
    from backend_nautilus.live.data_pump import _DataPump
    from backend_nautilus.live.mass_status import PeriodicMassStatusReconciler
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

    name = f"t18_real_node_{mode}_{'armed' if armed else 'dry'}"
    _offline_launcher(monkeypatch, live, tmp_path, name, mode=mode)
    _testnet_env(monkeypatch, armed=armed)
    monkeypatch.setattr(
        live, "_handle_testnet_reconciliation",
        lambda *a, **k: (_ for _ in ()).throw(_BoundaryReached("protections installed")),
    )
    nodes = _run_launcher(
        monkeypatch, live, node_module,
        argv=_testnet_argv(name, tmp_path),
    )

    with pytest.raises(_BoundaryReached, match="protections installed"):
        live.main()

    assert len(nodes) == 1
    node = nodes[0]
    engine = node.kernel.exec_engine

    # The factory classes the launcher registers are real LiveExecClientFactory
    # subclasses (the builder rejects anything else with an error).
    assert issubclass(bec.RTBBinanceExecClientFactory, LiveExecClientFactory)
    assert LiveExecClientFactory in live._capturing_exec_client_factory(
        bec.RTBBinanceExecClientFactory, [],
    ).__mro__

    # The execution client registered in the real engine is the project's class.
    registered = [str(cid) for cid in engine.registered_clients]
    assert "BINANCE" in registered
    registry = getattr(engine, "_clients")
    client = next(
        value for key, value in registry.items() if str(key) == "BINANCE"
    )
    assert type(client) is bec.RTBBinanceFuturesExecutionClient
    assert isinstance(client, BinanceFuturesExecutionClient)

    # The periodic mass status is installed on the captured client and the
    # client points its reconnect read hook at the same reconciler.
    strategies = node.trader.strategies()
    assert len(strategies) == 1
    strategy = strategies[0]
    assert isinstance(strategy, YAMLSignalStrategy)
    reconciler = strategy.__dict__.get("_live_mass_status_reconciler")
    assert isinstance(reconciler, PeriodicMassStatusReconciler)
    assert reconciler._client is client
    assert getattr(client, "rtb_request_read").__self__ is reconciler
    assert strategy._live_clock_offset_provider.__self__ is client
    from backend_nautilus.live.user_stream import UserStreamWatcher
    watcher = strategy.__dict__.get("_live_user_stream_watcher")
    assert isinstance(watcher, UserStreamWatcher)
    assert watcher._ws is client._ws_client

    # The yielding data pump replaced the stock data queue loop on the real
    # data engine.
    data_engine = node.kernel.data_engine
    pump = data_engine._data_pump
    assert isinstance(pump, _DataPump)
    assert data_engine._run_data_queue == pump.run

    # request_read() ran after build but before connect, and it must not have
    # started a pass or a task without a connected client.
    assert reconciler.status()["count"] == 0
    assert reconciler._tasks == set()
    assert reconciler._read_requested is True

    # Real 1.231 attributes the intrabar path relies on exist on the real
    # client/engine/clock (doubles can hide a rename).
    assert callable(client._http_market.request_server_time)
    assert callable(client._clock.timestamp_ms)
    assert callable(client._clock.timestamp_ns)
    assert callable(client._clock.set_time_alert_ns)
    assert client._decoder_futures_algo_update is not None
    assert callable(client._futures_http_account.query_futures_position_risk)
    assert callable(client._futures_http_account.query_open_orders)
    assert callable(client._futures_http_account.query_open_algo_orders)
    assert client.use_position_ids is True
    assert callable(engine._handle_event_with_tracking)
    assert callable(engine.reconcile_execution_report)
    assert callable(engine._reconcile_order_report)
    assert getattr(engine, "_loop", None) is not None
    assert callable(node.get_event_loop().create_task)
    # Armed maker guard reads these from the real client/engine (up to connect).
    assert isinstance(client._recv_window, int)
    assert callable(client._submit_order)
    assert callable(client._http_account.query_order)
    assert strategy.cache is node.kernel.cache
    assert strategy.portfolio is node.kernel.portfolio


def test_overridden_client_methods_match_installed_nautilus_1231_signatures():
    """The subclass overrides must match the installed adapter signatures.

    The stock adapter class can be patched in-process by other test modules'
    doubles (patch_stock_binance_futures_client), so the stock signatures are
    inspected in a clean subprocess that imports nothing from this suite.
    """
    import inspect
    import json
    import subprocess
    import sys

    import backend_nautilus.live.binance_exec_client as bec

    methods = [
        "_handle_algo_update",
        "generate_order_status_report",
        "_reconcile_after_resubscribe",
        "_connect",
        "generate_order_filled",
    ]
    script = (
        "import inspect, json\n"
        "from nautilus_trader.adapters.binance.futures.execution import (\n"
        "    BinanceFuturesExecutionClient,\n"
        ")\n"
        f"methods = {methods!r}\n"
        "print(json.dumps({\n"
        "    m: list(inspect.signature(getattr(\n"
        "        BinanceFuturesExecutionClient, m\n"
        "    )).parameters)\n"
        "    for m in methods\n"
        "}))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-B", "-c", script],
        capture_output=True, text=True, check=True,
    )
    base_signatures = json.loads(proc.stdout)

    rtb = bec.RTBBinanceFuturesExecutionClient
    for method, expected in (
        ("_handle_algo_update", ["self", "raw"]),
        ("generate_order_status_report", ["self", "command"]),
        ("_reconcile_after_resubscribe", ["self"]),
        ("_connect", ["self"]),
    ):
        base_params = base_signatures[method]
        own_params = list(inspect.signature(getattr(rtb, method)).parameters)
        assert base_params == expected, method
        assert own_params == expected, method

    # generate_order_filled is a Cython cpdef; the override reads client_order_id
    # at positional index 2 and trade_id at positional index 5 as a fallback to
    # the keyword arguments the adapter passes.
    base_params = base_signatures["generate_order_filled"]
    # inspect.signature on the class method includes `self`; the bound call the
    # adapter makes arrives without it, so args[2] == client_order_id and
    # args[5] == trade_id.
    assert base_params[3] == "client_order_id"
    assert base_params[6] == "trade_id"
    assert callable(bec._BASE_GENERATE_ORDER_FILLED)


def test_testnet_exec_fails_closed_when_build_registers_no_exec_client(
    tmp_path, monkeypatch, live_loop, capsys,
):
    from nautilus_trader.live import node as node_module

    import scripts.run_live_nautilus as live

    name = "t18_no_exec_client"
    _offline_launcher(monkeypatch, live, tmp_path, name, mode="interval")
    _testnet_env(monkeypatch, armed=False)
    monkeypatch.setattr(
        live, "_handle_testnet_reconciliation",
        lambda *a, **k: (_ for _ in ()).throw(_BoundaryReached("reached")),
    )
    real_cls = node_module.TradingNode

    class ClearingNode(real_cls):
        def build(self):
            super().build()
            self.kernel.exec_engine._clients.clear()

    monkeypatch.setattr(node_module, "TradingNode", ClearingNode)
    monkeypatch.setattr(sys, "argv", [
        "run_live_nautilus.py", *_testnet_argv(name, tmp_path),
    ])
    with pytest.raises(SystemExit) as exc:
        live.main()
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "ERROR" in err
    assert "BINANCE" in err
    assert "execution client" in err.lower()


def test_testnet_exec_bar_close_fails_closed_when_build_registers_no_exec_client(
    tmp_path, monkeypatch, live_loop, capsys,
):
    from nautilus_trader.live import node as node_module

    import scripts.run_live_nautilus as live

    name = "t18_no_exec_client_bar_close"
    _offline_launcher(monkeypatch, live, tmp_path, name, mode="bar_close")
    _testnet_env(monkeypatch, armed=False)
    monkeypatch.setattr(
        live, "_handle_testnet_reconciliation",
        lambda *a, **k: (_ for _ in ()).throw(_BoundaryReached("reached")),
    )
    real_cls = node_module.TradingNode

    class ClearingNode(real_cls):
        def build(self):
            super().build()
            self.kernel.exec_engine._clients.clear()

    monkeypatch.setattr(node_module, "TradingNode", ClearingNode)
    monkeypatch.setattr(sys, "argv", [
        "run_live_nautilus.py", *_testnet_argv(name, tmp_path),
    ])
    with pytest.raises(SystemExit) as exc:
        live.main()
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "ERROR" in err
    assert "BINANCE" in err
    assert "execution client" in err.lower()


def test_mainnet_exec_branch_fails_closed_when_build_registers_no_exec_client(
    tmp_path, monkeypatch, live_loop, capsys,
):
    from nautilus_trader.live import node as node_module

    import backend_nautilus.live.execution_gate as gate
    import scripts.run_live_nautilus as live

    name = "t18_mainnet_no_exec_client"
    _offline_launcher(monkeypatch, live, tmp_path, name, mode="bar_close")
    monkeypatch.setenv("BINANCE_API_KEY", "offline-main-key")
    monkeypatch.setenv("BINANCE_API_SECRET", "offline-main-secret")
    monkeypatch.setenv("MAINNET_EXEC_ENABLED", "true")
    monkeypatch.setenv("MAINNET_EXEC_DRY_RUN", "true")
    monkeypatch.delenv("BINANCE_FUTURES_TESTNET_API_KEY", raising=False)
    monkeypatch.delenv("BINANCE_FUTURES_TESTNET_API_SECRET", raising=False)
    monkeypatch.setattr(gate, "assert_mainnet_safe", lambda *a, **k: None)
    monkeypatch.setattr(gate, "check_mainnet_confirm_token", lambda *a, **k: True)
    receipt_calls = []
    monkeypatch.setattr(
        live, "_check_latency_receipt",
        lambda strategy, **kw: receipt_calls.append(("latency", strategy, kw)),
    )
    monkeypatch.setattr(
        live, "_check_robustness_receipt",
        lambda strategy, **kw: receipt_calls.append(("robustness", strategy, kw)),
    )
    monkeypatch.setattr(
        live, "_handle_mainnet_reconciliation",
        lambda *a, **k: (_ for _ in ()).throw(_BoundaryReached("reached")),
    )
    real_cls = node_module.TradingNode

    class ClearingNode(real_cls):
        def build(self):
            super().build()
            self.kernel.exec_engine._clients.clear()

    monkeypatch.setattr(node_module, "TradingNode", ClearingNode)
    monkeypatch.setattr(sys, "argv", [
        "run_live_nautilus.py", "--strategy", name,
        "--strategies-dir", str(tmp_path), "--mainnet-exec",
        "--session-id", "t18-mainnet", "--capital", "1000", "--leverage", "1",
        "--confirm-mainnet", "offline-token",
    ])
    with pytest.raises(SystemExit) as exc:
        live.main()
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "ERROR" in err
    assert "BINANCE" in err
    assert "execution client" in err.lower()
    # The mainnet receipts gate ran with fakes and passed before the real node,
    # so the refusal comes from the BINANCE wiring check after node.build().
    assert [call[0] for call in receipt_calls] == ["latency", "robustness"]
    assert all(call[2]["lane"] == "mainnet-exec" for call in receipt_calls)


def test_testnet_exec_wiring_failure_leaves_no_ledger_lock(
    tmp_path, monkeypatch, live_loop, capsys,
):
    from nautilus_trader.live import node as node_module

    import scripts.run_live_nautilus as live
    from backend_nautilus.live.daily_loss_ledger import (
        DailyLossLedger,
        default_ledger_path,
    )

    name = "t18_testnet_wiring_no_ledger_lock"
    _offline_launcher(monkeypatch, live, tmp_path, name, mode="interval")
    _testnet_env(monkeypatch, armed=True)
    monkeypatch.setattr(
        live, "_handle_testnet_reconciliation",
        lambda *a, **k: (_ for _ in ()).throw(_BoundaryReached("reached")),
    )
    real_cls = node_module.TradingNode

    class ClearingNode(real_cls):
        def build(self):
            super().build()
            self.kernel.exec_engine._clients.clear()

    monkeypatch.setattr(node_module, "TradingNode", ClearingNode)
    monkeypatch.setattr(sys, "argv", [
        "run_live_nautilus.py", *_testnet_argv(name, tmp_path),
    ])
    with pytest.raises(SystemExit) as exc:
        live.main()
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "BINANCE" in err
    assert "execution client" in err.lower()

    # The wiring check failed before the daily-loss ledger was opened, so the
    # ledger for this temp root is free to open right away in this process.
    ledger_root = tmp_path / "daily_loss_ledger"
    path = default_ledger_path(
        ledger_root, "testnet", live._DAILY_LOSS_ACCOUNT,
    )
    with DailyLossLedger(
        path, lane="testnet", account=live._DAILY_LOSS_ACCOUNT,
    ) as ledger:
        assert ledger.realized_for_day(ledger.utc_day_for_ts(None)) == 0.0


def test_testnet_exec_armed_keeps_ledger_and_exposure_gate(
    tmp_path, monkeypatch, live_loop,
):
    from nautilus_trader.live import node as node_module

    import scripts.run_live_nautilus as live

    name = "t18_testnet_armed_gate"
    _offline_launcher(monkeypatch, live, tmp_path, name, mode="interval")
    _testnet_env(monkeypatch, armed=True)
    monkeypatch.setenv("TESTNET_MAX_POSITION_USDT", "321")
    captured = {}

    def boundary(node, strategy_inst, *args, **kwargs):
        captured["strategy"] = strategy_inst
        raise _BoundaryReached("reached")

    monkeypatch.setattr(live, "_handle_testnet_reconciliation", boundary)
    monkeypatch.setattr(sys, "argv", [
        "run_live_nautilus.py", *_testnet_argv(name, tmp_path),
    ])
    ledger_to_close = None
    try:
        with pytest.raises(_BoundaryReached, match="reached"):
            live.main()
        gate = captured["strategy"]._config.execution_gate
        assert gate.enabled is True
        assert gate.dry_run is False
        assert gate.max_position_usdt == pytest.approx(321.0)
        assert gate.daily_loss_ledger is not None
        ledger_to_close = gate.daily_loss_ledger
    finally:
        if ledger_to_close is not None:
            ledger_to_close.close()


def test_unwritable_session_mark_refuses_arm_with_exit_2(
    tmp_path, monkeypatch, live_loop, capsys,
):
    from nautilus_trader.live import node as node_module

    import scripts.run_live_nautilus as live
    from backend_nautilus.live.daily_loss_ledger import DailyLossLedger

    name = "t18_mark_write_failure"
    _offline_launcher(monkeypatch, live, tmp_path, name, mode="bar_close")
    _testnet_env(monkeypatch, armed=True)
    monkeypatch.setattr(
        live, "_handle_testnet_reconciliation",
        lambda *a, **k: {"outcome": "fresh_start"},
    )

    def fail_begin(self):
        raise OSError("disk full")

    monkeypatch.setattr(DailyLossLedger, "begin_session", fail_begin)
    real_cls = node_module.TradingNode

    class NoRunNode(real_cls):
        def run(self):
            raise _BoundaryReached("node.run reached")

    monkeypatch.setattr(node_module, "TradingNode", NoRunNode)
    _run_launcher(monkeypatch, live, node_module, argv=_testnet_argv(name, tmp_path))
    with pytest.raises(SystemExit) as exc:
        live.main()
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "daily-loss" in err.lower() or "session mark" in err.lower()


def test_intrabar_testnet_exec_fails_closed_without_mass_status(
    tmp_path, monkeypatch, live_loop, capsys,
):
    from nautilus_trader.live import node as node_module

    import scripts.run_live_nautilus as live

    name = "t18_no_mass_status"
    _offline_launcher(monkeypatch, live, tmp_path, name, mode="interval")
    _testnet_env(monkeypatch, armed=False)
    monkeypatch.setattr(
        live, "_handle_testnet_reconciliation",
        lambda *a, **k: (_ for _ in ()).throw(_BoundaryReached("reached")),
    )
    monkeypatch.setattr(live, "_install_intrabar_mass_status", lambda *a, **k: None)
    _run_launcher(
        monkeypatch, live, node_module,
        argv=_testnet_argv(name, tmp_path),
    )
    with pytest.raises(SystemExit) as exc:
        live.main()
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "ERROR" in err
    assert "mass status" in err.lower()


def test_intrabar_testnet_exec_fails_closed_without_data_pump(
    tmp_path, monkeypatch, live_loop, capsys,
):
    from nautilus_trader.live import node as node_module

    import scripts.run_live_nautilus as live

    name = "t18_no_data_pump"
    _offline_launcher(monkeypatch, live, tmp_path, name, mode="on_change")
    _testnet_env(monkeypatch, armed=False)
    monkeypatch.setattr(
        live, "_handle_testnet_reconciliation",
        lambda *a, **k: (_ for _ in ()).throw(_BoundaryReached("reached")),
    )
    monkeypatch.setattr(live, "_install_intrabar_data_pump", lambda *a, **k: None)
    _run_launcher(
        monkeypatch, live, node_module,
        argv=_testnet_argv(name, tmp_path),
    )
    with pytest.raises(SystemExit) as exc:
        live.main()
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "ERROR" in err
    assert "data pump" in err.lower()


def test_real_trading_node_bar_close_testnet_exec_uses_rtb_client_and_watcher(
    tmp_path, monkeypatch, live_loop,
):
    """S25/S31: bar_close testnet uses the single RTB exec client and watcher.

    The RTB subclass (single ALGO booking, measured clock at connect, submit
    deadlines, authoritative lookups) is now shared by every real lane; the
    watcher and reconciliation hooks still bind through the captured client.
    """
    from nautilus_trader.adapters.binance.futures.execution import (
        BinanceFuturesExecutionClient,
    )
    from nautilus_trader.live import node as node_module

    import backend_nautilus.live.binance_exec_client as bec
    import scripts.run_live_nautilus as live
    from backend_nautilus.live.mass_status import PeriodicMassStatusReconciler
    from backend_nautilus.live.user_stream import UserStreamWatcher

    name = "t18_real_node_bar_close_testnet"
    _offline_launcher(monkeypatch, live, tmp_path, name, mode="bar_close")
    _testnet_env(monkeypatch, armed=True)
    monkeypatch.setattr(
        live, "_handle_testnet_reconciliation",
        lambda *a, **k: (_ for _ in ()).throw(_BoundaryReached("protections installed")),
    )
    nodes = _run_launcher(
        monkeypatch, live, node_module,
        argv=_testnet_argv(name, tmp_path),
    )
    with pytest.raises(_BoundaryReached, match="protections installed"):
        live.main()
    assert len(nodes) == 1
    node = nodes[0]
    engine = node.kernel.exec_engine
    registry = getattr(engine, "_clients")
    client = next(
        value for key, value in registry.items() if str(key) == "BINANCE"
    )
    assert isinstance(client, BinanceFuturesExecutionClient)
    assert type(client) is bec.RTBBinanceFuturesExecutionClient
    assert hasattr(client, "_rtb_submit_deadlines")
    strategy = node.trader.strategies()[0]
    watcher = strategy.__dict__.get("_live_user_stream_watcher")
    assert isinstance(watcher, UserStreamWatcher)
    assert watcher._ws is client._ws_client
    assert getattr(client, "rtb_user_stream_watcher", None) is watcher
    reconciler = strategy.__dict__.get("_live_mass_status_reconciler")
    assert isinstance(reconciler, PeriodicMassStatusReconciler)
    assert getattr(client, "rtb_request_read").__self__ is reconciler
    # Both market clients of the real data client are subscribed again after a
    # reconnect, and entries are held meanwhile.
    data_client = next(iter(node.kernel.data_engine._clients.values()))
    markets = strategy._live_market_resubscribers
    assert len(markets) == 2
    assert {m._ws for m in markets} == {
        data_client._ws_client, data_client._ws_public_client,
    }
    assert data_client._ws_client._resubscribe_client.__self__ in markets
    # Order lookups no longer give up with OrderRejected, and the engine is
    # guarded by the same authority.
    assert client.generate_order_status_report.__func__ is (
        bec.RTBBinanceFuturesExecutionClient.generate_order_status_report
    )
    assert getattr(engine, "_rtb_lookup_authority_guard", False) is True
    # Signed timestamps follow the measured exchange clock.
    client._rtb_clock_offset_ms = 60_000.0
    signed = int(client._futures_http_account._timestamp())
    assert 55_000 <= client._clock.timestamp_ms() - signed <= 65_000
    reconciler._read_requested = False
    live_loop.run_until_complete(watcher._call_recovery_hook())
    assert reconciler._read_requested is True


def test_real_trading_node_bar_close_mainnet_exec_uses_rtb_client_and_watcher(
    tmp_path, monkeypatch, live_loop,
):
    """S25/S31: mainnet bar_close uses the RTB exec client; stays closed."""
    from nautilus_trader.adapters.binance.futures.execution import (
        BinanceFuturesExecutionClient,
    )
    from nautilus_trader.live import node as node_module

    import backend_nautilus.live.binance_exec_client as bec
    import backend_nautilus.live.execution_gate as gate
    import scripts.run_live_nautilus as live
    from backend_nautilus.live.mass_status import PeriodicMassStatusReconciler
    from backend_nautilus.live.user_stream import UserStreamWatcher

    name = "t18_real_node_bar_close_mainnet"
    _offline_launcher(monkeypatch, live, tmp_path, name, mode="bar_close")
    monkeypatch.setenv("BINANCE_API_KEY", "offline-main-key")
    monkeypatch.setenv("BINANCE_API_SECRET", "offline-main-secret")
    monkeypatch.setenv("MAINNET_EXEC_ENABLED", "true")
    monkeypatch.setenv("MAINNET_EXEC_DRY_RUN", "true")
    monkeypatch.delenv("BINANCE_FUTURES_TESTNET_API_KEY", raising=False)
    monkeypatch.delenv("BINANCE_FUTURES_TESTNET_API_SECRET", raising=False)
    for receipt in ("_check_latency_receipt", "_check_robustness_receipt"):
        monkeypatch.setattr(live, receipt, lambda *a, **k: None)
    monkeypatch.setattr(gate, "assert_mainnet_safe", lambda *a, **k: None)
    monkeypatch.setattr(gate, "check_mainnet_confirm_token", lambda *a, **k: True)
    monkeypatch.setattr(
        live, "_handle_mainnet_reconciliation",
        lambda *a, **k: (_ for _ in ()).throw(_BoundaryReached("protections installed")),
    )
    nodes = _run_launcher(
        monkeypatch, live, node_module,
        argv=[
            "--strategy", name,
            "--strategies-dir", str(tmp_path), "--mainnet-exec",
            "--session-id", "t18-mainnet-watch", "--capital", "1000",
            "--leverage", "1", "--confirm-mainnet", "offline-token",
        ],
    )
    with pytest.raises(_BoundaryReached, match="protections installed"):
        live.main()
    node = nodes[0]
    engine = node.kernel.exec_engine
    registry = getattr(engine, "_clients")
    client = next(
        value for key, value in registry.items() if str(key) == "BINANCE"
    )
    assert isinstance(client, BinanceFuturesExecutionClient)
    assert type(client) is bec.RTBBinanceFuturesExecutionClient
    assert hasattr(client, "_rtb_submit_deadlines")
    strategy = node.trader.strategies()[0]
    watcher = strategy.__dict__.get("_live_user_stream_watcher")
    assert isinstance(watcher, UserStreamWatcher)
    assert watcher._ws is client._ws_client
    assert isinstance(
        strategy.__dict__.get("_live_mass_status_reconciler"),
        PeriodicMassStatusReconciler,
    )
