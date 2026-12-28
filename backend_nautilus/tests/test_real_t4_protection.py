"""T4 — S9 mainnet protection gate, dry-run writes, and S4 event-mode limits.

RED tests for:
  1. MAINNET_NATIVE_PROTECTION_ENABLED fail-closed and scope.
  2. Dry run installs every protection and writes nothing (orders, cancels,
     leverage, position net, mass-status direct HTTP).
  3. S4 position limit, daily loss and kill switch with event entries,
     partial fills, the position net and hand touches; protection keeps
     working after a kill-switch trip.
"""
from __future__ import annotations

import asyncio
import logging
import sys
from types import SimpleNamespace

import pytest

from backend_nautilus.live.daily_loss_ledger import DailyLossLedger, default_ledger_path
from backend_nautilus.live.execution_gate import ExecutionGate


class _Reached(RuntimeError):
    pass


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


# ── 1. S9: MAINNET_NATIVE_PROTECTION_ENABLED ─────────────────────────────────

def _scope_mainnet(monkeypatch, tmp_path, *, mode="interval", entry_order=None,
                   extra_args=(), env=None, reached="coverage"):
    import scripts.run_live_nautilus as live
    from backend_nautilus.tests.test_intrabar_evaluation import _write_yaml

    name = f"t4_scope_{mode}_{entry_order or 'market'}_{reached}"
    evaluation = {"mode": mode}
    if mode == "interval":
        evaluation["interval_seconds"] = 0.5
    extra = None
    if entry_order:
        extra = {"execution": {"entry_order": entry_order, "max_slippage_bps": 10}}
    _write_yaml(tmp_path, name, evaluation=evaluation, extra=extra)
    monkeypatch.setattr(live, "_load_dotenv", lambda root: None)
    for key, value in (env or {}).items():
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    monkeypatch.setattr(
        live, "_check_live_feed_coverage",
        lambda *a, **k: (_ for _ in ()).throw(_Reached("coverage")),
    )
    monkeypatch.setattr(
        live, "_precheck_market_data_or_exit",
        lambda *a, **k: (_ for _ in ()).throw(_Reached("network")),
    )
    monkeypatch.setattr(
        live, "_build_actors_and_strategy",
        lambda *a, **k: (_ for _ in ()).throw(_Reached("build")),
    )
    monkeypatch.setattr(sys, "argv", [
        "run_live_nautilus.py", "--strategy", name, "--strategies-dir", str(tmp_path),
        "--session-id", "t4-scope", "--real", *extra_args,
    ])
    return live


@pytest.mark.parametrize("raw", [None, "", "false", "False", "0", "1", "yes", "on", "true-ish"])
def test_mainnet_native_protection_is_false_unless_clear_true(monkeypatch, tmp_path, capsys, raw):
    env = {"MAINNET_NATIVE_PROTECTION_ENABLED": raw}
    live = _scope_mainnet(monkeypatch, tmp_path, mode="interval", env=env)
    with pytest.raises(SystemExit) as exc:
        live.main()
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "not supported on MAINNET" in err


@pytest.mark.parametrize("raw", ["true", "TRUE", "True"])
@pytest.mark.parametrize(
    "mode,entry_order",
    [("interval", None), ("on_change", None),
     ("on_change", "limit_fok"), ("interval", "limit_ioc")],
)
def test_mainnet_native_protection_true_passes_event_and_tif_scope(
    monkeypatch, tmp_path, raw, mode, entry_order,
):
    env = {"MAINNET_NATIVE_PROTECTION_ENABLED": raw}
    live = _scope_mainnet(
        monkeypatch, tmp_path, mode=mode, entry_order=entry_order, env=env,
    )
    with pytest.raises(_Reached, match="coverage"):
        live.main()


@pytest.mark.parametrize("raw", [None, "false", "1"])
def test_mainnet_native_brackets_refused_without_the_setting(monkeypatch, tmp_path, capsys, raw):
    env = {"MAINNET_NATIVE_PROTECTION_ENABLED": raw}
    live = _scope_mainnet(
        monkeypatch, tmp_path, mode="bar_close", extra_args=("--native-brackets",),
        env=env,
    )
    with pytest.raises(SystemExit) as exc:
        live.main()
    assert exc.value.code == 2
    assert "--native-brackets is only allowed for paper or --testnet-exec" in capsys.readouterr().err


def test_mainnet_native_brackets_pass_with_the_setting(monkeypatch, tmp_path):
    env = {"MAINNET_NATIVE_PROTECTION_ENABLED": "true"}
    live = _scope_mainnet(
        monkeypatch, tmp_path, mode="bar_close",
        extra_args=("--native-brackets",), env=env,
    )
    with pytest.raises(_Reached, match="coverage"):
        live.main()


def test_mainnet_native_protection_true_still_needs_the_five_gates(monkeypatch, tmp_path):
    import backend_nautilus.live.execution_gate as gate
    import scripts.run_live_nautilus as live
    from backend_nautilus.tests.test_intrabar_evaluation import _write_yaml

    name = "t4_scope_still_gated"
    _write_yaml(tmp_path, name, evaluation={"mode": "interval", "interval_seconds": 0.5},
                extra={"execution": {"entry_order": "limit_fok", "max_slippage_bps": 10}})
    monkeypatch.setattr(live, "_load_dotenv", lambda root: None)
    monkeypatch.setenv("MAINNET_NATIVE_PROTECTION_ENABLED", "true")
    monkeypatch.setenv("BINANCE_API_KEY", "offline-key")
    monkeypatch.setenv("BINANCE_API_SECRET", "offline-secret")
    monkeypatch.delenv("MAINNET_EXEC_ENABLED", raising=False)
    seen = []

    def gate_sentinel(*a, **k):
        seen.append("assert_mainnet_safe")
        raise _Reached("gate")

    monkeypatch.setattr(gate, "assert_mainnet_safe", gate_sentinel)
    monkeypatch.setattr(live, "_check_live_feed_coverage", lambda *a, **k: None)
    monkeypatch.setattr(live, "_check_latency_receipt", lambda *a, **k: None)
    monkeypatch.setattr(live, "_check_robustness_receipt", lambda *a, **k: None)
    monkeypatch.setattr(live, "_precheck_market_data_or_exit", lambda *a, **k: None)
    monkeypatch.setattr(live, "_resolve_session_paths",
                        lambda args: tuple(str(tmp_path / f"s{i}") for i in range(4)))
    monkeypatch.setattr(live, "_resolve_flatten_file", lambda args: str(tmp_path / "flatten"))
    monkeypatch.setattr(live, "_read_crash_recovery_state",
                        lambda *a: {"capital": 1000.0, "position": None})
    monkeypatch.setattr(live, "_read_crash_recovery_state_mainnet",
                        lambda *a: {"capital": 1000.0, "position": None})
    # Build real strategy/actors (no node yet).
    monkeypatch.setattr(live, "_build_actors_and_strategy", lambda **k: ([], SimpleNamespace(
        _config=SimpleNamespace(), _instrument_id=None, id=None,
    )))
    monkeypatch.setattr(sys, "argv", [
        "run_live_nautilus.py", "--strategy", name, "--strategies-dir", str(tmp_path),
        "--session-id", "t4-gates", "--real", "--confirm-mainnet", "tok",
    ])
    with pytest.raises(_Reached, match="gate"):
        live.main()
    assert seen == ["assert_mainnet_safe"]


def test_mainnet_native_protection_true_keeps_depth_refused(monkeypatch, tmp_path, capsys):
    import scripts.run_live_nautilus as live
    from backend_nautilus.tests.test_intrabar_evaluation import _write_yaml

    name = "t4_scope_depth"
    _write_yaml(tmp_path, name, evaluation={"mode": "on_change"}, extra={
        "required_conditions": [{
            "module": "depth", "indicator": "dom_mid_price",
            "operator": ">", "value": 0, "description": "depth key",
        }],
    })
    monkeypatch.setattr(live, "_load_dotenv", lambda root: None)
    monkeypatch.setenv("MAINNET_NATIVE_PROTECTION_ENABLED", "true")
    monkeypatch.setattr(live, "_check_live_feed_coverage",
                        lambda *a, **k: pytest.fail("crossed depth refusal"))
    monkeypatch.setattr(sys, "argv", [
        "run_live_nautilus.py", "--strategy", name, "--strategies-dir", str(tmp_path),
        "--session-id", "t4-depth", "--real", "--allow-screening-depth-live",
    ])
    with pytest.raises(SystemExit) as exc:
        live.main()
    assert exc.value.code == 2
    assert "paper-only depth actors cannot run on testnet/mainnet" in capsys.readouterr().err


def test_http_and_supervisor_never_set_the_setting_or_arm_mainnet(monkeypatch, tmp_path):
    import inspect
    import sys
    from types import SimpleNamespace

    import backend_nautilus.api.live_routes as routes
    import scripts.trading_supervisor as sup

    # Supervisor READS the setting to validate scope (never writes/sets it);
    # HTTP routes neither read nor set it.
    assert "MAINNET_NATIVE_PROTECTION_ENABLED" not in inspect.getsource(routes)
    sup_source = inspect.getsource(sup)
    assert 'os.environ["MAINNET_NATIVE_PROTECTION_ENABLED"]' not in sup_source
    assert 'os.environ.setdefault("MAINNET_NATIVE_PROTECTION_ENABLED"' not in sup_source
    # HTTP /start command never carries mainnet/native-protection arming.
    monkeypatch.setattr(routes, "_get_paper_venv_python", lambda: sys.executable)
    monkeypatch.setattr(routes, "_session_is_live", lambda: False)
    monkeypatch.setattr(routes, "_read_snapshot", lambda *a, **k: {})
    monkeypatch.setattr(routes, "_SESSION_LOG", tmp_path / "session.log")
    monkeypatch.setattr(routes, "_STOP_FILE", tmp_path / "stop.request")
    spawned = []
    monkeypatch.setattr(
        routes.subprocess, "Popen",
        lambda cmd, **k: spawned.append((cmd, k)) or SimpleNamespace(pid=1),
    )
    body = routes.StartPaperBody(strategy="momentum_long", mode="testnet")
    asyncio.run(routes._start_paper_session_locked(body))
    cmd = spawned[0][0]
    for forbidden in ("--real", "--mainnet-exec", "--testnet-exec",
                      "--native-brackets", "MAINNET_NATIVE_PROTECTION_ENABLED"):
        assert forbidden not in cmd
    # Supervisor spawns only from the declared spec and sets no such env var.
    spec = SimpleNamespace(
        name="n", strategy="momentum_long", session_id="s",
        venv_python=sys.executable, extra_args=[],
    )
    node = sup.NodeSupervisor(
        spec, str(tmp_path), spawn_fn=lambda cmd: SimpleNamespace(pid=1),
        read_snapshot_fn=lambda path: None,
    )
    sup_cmd = node._build_cmd()
    assert not any("--real" in a or "--mainnet-exec" in a for a in sup_cmd)
    assert not any("MAINNET_NATIVE_PROTECTION_ENABLED" in a for a in sup_cmd)


# ── 2. Dry run installs protections and writes nothing ───────────────────────

def _dry_run_mainnet_node(monkeypatch, tmp_path, capsys):
    """Build the real node for mainnet interval dry run; stop before connect."""
    from nautilus_trader.live import node as node_module

    import backend_nautilus.live.execution_gate as gate
    import scripts.run_live_nautilus as live
    from backend_nautilus.tests.test_t18_real_node import (
        _BoundaryReached, _offline_launcher, _run_launcher,
    )

    name = "t4_mainnet_dry_interval"
    _offline_launcher(monkeypatch, live, tmp_path, name, mode="interval")
    monkeypatch.setenv("BINANCE_API_KEY", "offline-main-key")
    monkeypatch.setenv("BINANCE_API_SECRET", "offline-main-secret")
    monkeypatch.setenv("MAINNET_EXEC_ENABLED", "true")
    monkeypatch.setenv("MAINNET_EXEC_DRY_RUN", "true")
    monkeypatch.setenv("MAINNET_NATIVE_PROTECTION_ENABLED", "true")
    monkeypatch.delenv("BINANCE_FUTURES_TESTNET_API_KEY", raising=False)
    monkeypatch.delenv("BINANCE_FUTURES_TESTNET_API_SECRET", raising=False)
    monkeypatch.setattr(gate, "assert_mainnet_safe", lambda *a, **k: None)
    monkeypatch.setattr(gate, "check_mainnet_confirm_token", lambda *a, **k: True)
    for receipt in ("_check_latency_receipt", "_check_robustness_receipt"):
        monkeypatch.setattr(live, receipt, lambda *a, **k: None)
    captured = {}

    def boundary(node, strategy_inst, *args, **kwargs):
        captured["strategy"] = strategy_inst
        raise _BoundaryReached("dry_run_ready")

    monkeypatch.setattr(live, "_handle_mainnet_reconciliation", boundary)
    nodes = _run_launcher(monkeypatch, live, node_module, argv=[
        "--strategy", name, "--strategies-dir", str(tmp_path),
        "--mainnet-exec", "--session-id", "t4-mainnet-dry",
        "--capital", "1000", "--leverage", "1", "--confirm-mainnet", "offline-token",
    ])
    with pytest.raises(_BoundaryReached, match="dry_run_ready"):
        live.main()
    return nodes[0], captured["strategy"]


def test_mainnet_dry_run_builds_complete_protected_session_and_sends_nothing(
    tmp_path, monkeypatch, capsys, live_loop,
):
    import backend_nautilus.live.binance_exec_client as bec
    from backend_nautilus.live.data_pump import _DataPump
    from backend_nautilus.live.position_net import PositionNet
    from backend_nautilus.live.mass_status import PeriodicMassStatusReconciler
    from backend_nautilus.live.user_stream import UserStreamWatcher
    from nautilus_trader.model.identifiers import InstrumentId

    loop = live_loop
    node, strategy = _dry_run_mainnet_node(monkeypatch, tmp_path, capsys)
    engine = node.kernel.exec_engine
    client = next(v for k, v in engine._clients.items() if str(k) == "BINANCE")
    assert type(client) is bec.RTBBinanceFuturesExecutionClient
    assert isinstance(strategy.__dict__.get("_live_mass_status_reconciler"),
                      PeriodicMassStatusReconciler)
    assert isinstance(strategy.__dict__.get("_live_user_stream_watcher"),
                      UserStreamWatcher)
    assert isinstance(strategy.__dict__.get("_live_position_net"), PositionNet)
    assert isinstance(node.kernel.data_engine._data_pump, _DataPump)
    assert strategy._native_bracket_exits is True
    assert strategy._config.execution_gate.dry_run is True
    # Leverage write to the venue is impossible in dry run.
    assert not getattr(client, "_leverages", None)
    # No stop-at-venue warning when brackets are enabled.
    assert "no stop at the venue" not in capsys.readouterr().err.lower()

    # Position net direct HTTP calls are blocked by the same dry-run gate.
    calls = []

    class Account:
        async def new_algo_order(self, **kw):
            calls.append(("new_algo", kw))

        async def cancel_algo_order(self, **kw):
            calls.append(("cancel_algo", kw))

        async def query_open_algo_orders(self, **kw):
            calls.append(("query_algo", kw))
            return []

        async def query_algo_order(self, **kw):
            calls.append(("query_algo_one", kw))
            return SimpleNamespace(actualOrderId="")

    account = Account()
    client._futures_http_account = account
    client._http_account = account
    strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    net = strategy._live_position_net
    loop.run_until_complete(net._place("RTBNET-dry", "SELL", "95000"))
    loop.run_until_complete(net._cancel("RTBNET-dry"))
    assert calls == []
    assert net.state == "none"

    # After a real kill-switch trip (dry_run false), the net works again.
    gate = strategy._config.execution_gate
    gate.dry_run = False
    gate._tripped = True
    gate.enabled = False
    net.cid = "RTBNET-live"
    loop.run_until_complete(net._place("RTBNET-live", "SELL", "95000"))
    assert [c[0] for c in calls] == ["new_algo"]
    assert net.state == "working"



def test_strategy_and_mass_status_writes_blocked_in_dry_run_and_allowed_after_trip():
    from backend_nautilus.live.mass_status import PeriodicMassStatusReconciler
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

    gate = ExecutionGate(enabled=True, dry_run=True, max_position_usdt=1000.0,
                         max_daily_loss_usdt=25.0, max_leverage=5, session_start_equity=1000.0)
    log = logging.getLogger("test")

    # _cancel_routine_bracket_order: no cancel in dry run.
    cancelled = []
    stub = SimpleNamespace(
        _config=SimpleNamespace(live_mode=True, execution_gate=gate),
        cancel_order=lambda order: cancelled.append(order),
        _instrument_id="BTCUSDT-PERP.BINANCE",
    )
    order = SimpleNamespace(client_order_id="SL-1", tags=[])
    assert YAMLSignalStrategy._cancel_routine_bracket_order(stub, order) is False
    assert cancelled == []

    # orphan sweep: no cancel in dry run.
    live_order = SimpleNamespace(client_order_id="SL-2", is_reduce_only=True)
    stub2 = SimpleNamespace(
        _config=SimpleNamespace(live_mode=True, execution_gate=gate),
        _native_bracket_exits=True,
        _current_position=None, _pending_native_exit=None, _pending_native_entry=None,
        _instrument_id="BTCUSDT-PERP.BINANCE",
        cache=SimpleNamespace(orders_open=lambda instrument_id=None: [live_order]),
        cancel_order=lambda order: cancelled.append(order),
        _is_intrabar_mode=lambda: False,
    )
    stub2._live_native_brackets_active = lambda: YAMLSignalStrategy._live_native_brackets_active(stub2)
    YAMLSignalStrategy._live_sweep_orphan_protective_orders(stub2)
    assert cancelled == []

    # _submit_bracket_sl: no submit in dry run.
    submitted = []

    class Factory:
        def stop_market(self, **kw):
            return SimpleNamespace(client_order_id="SL-3", tags=kw.get("tags", []))

    stub3 = SimpleNamespace(
        _config=SimpleNamespace(live_mode=True, execution_gate=gate),
        _instrument_id="BTCUSDT-PERP.BINANCE",
        order_factory=Factory(),
        submit_order=lambda order: submitted.append(order),
        _record_fresh_order_role=lambda *a: None,
        _record_submitted_client_order_id=lambda *a: None,
        _is_intrabar_mode=lambda: False,
        _bracket_sl_id=None,
    )
    assert YAMLSignalStrategy._submit_bracket_sl(stub3, "SELL", 0.01, 95_000.0) is False
    assert submitted == []

    # _guard_bracket_overfill_flip: no flatten in dry run.
    stub4 = SimpleNamespace(
        _config=SimpleNamespace(live_mode=True, execution_gate=gate),
        _native_bracket_exits=True,
        _instrument_id="BTCUSDT-PERP.BINANCE",
        portfolio=SimpleNamespace(net_position=lambda iid: -0.01),
        _record_submitted_client_order_id=lambda *a: None,
        _record_fresh_order_role=lambda *a: None,
        order_factory=SimpleNamespace(market=lambda **kw: SimpleNamespace(
            client_order_id="FLAT-1", tags=kw.get("tags", []))),
        submit_order=lambda order: submitted.append(order),
        _native_compensating_close_ids=set(),
    )
    YAMLSignalStrategy._guard_bracket_overfill_flip(stub4, {"order_side": "SELL"})
    assert submitted == []

    # After a kill-switch trip (not dry run), protection writes are allowed.
    gate.dry_run = False
    gate.enabled = False
    gate._tripped = True
    assert YAMLSignalStrategy._submit_bracket_sl(stub3, "SELL", 0.01, 95_000.0) is True
    assert len(submitted) == 1

    # mass_status direct HTTP cancels: blocked in dry run, allowed after trip.
    cancels = []

    class MsgAccount:
        async def cancel_order(self, **kw):
            cancels.append(("order", kw))

        async def cancel_algo_order(self, **kw):
            cancels.append(("algo", kw))

    ms_gate = ExecutionGate(enabled=True, dry_run=True, max_position_usdt=1000.0,
                            max_daily_loss_usdt=25.0, max_leverage=5, session_start_equity=1000.0)
    rec = object.__new__(PeriodicMassStatusReconciler)
    rec._strategy = SimpleNamespace(_config=SimpleNamespace(execution_gate=ms_gate))
    rec._client = SimpleNamespace(_futures_http_account=MsgAccount())
    rec._loop = SimpleNamespace(create_task=lambda coro: (asyncio.run(coro), _FinishedTask())[1])
    rec._tasks = set()
    rec._instrument_id = SimpleNamespace(symbol=SimpleNamespace(value="BTCUSDT"))
    rec._final_absence_cids = {"O-1", "A-1"}
    rec._other_stops_cover = lambda cid, open_algo, positions: True
    rec._cancel_shown_after_absence(
        [SimpleNamespace(clientOrderId="O-1")],
        [SimpleNamespace(clientAlgoId="A-1")], [],
    )
    assert cancels == []
    ms_gate.dry_run = False
    ms_gate.enabled = False
    ms_gate._tripped = True
    rec._cancel_shown_after_absence(
        [SimpleNamespace(clientOrderId="O-1")],
        [SimpleNamespace(clientAlgoId="A-1")], [],
    )
    assert [c[0] for c in cancels] == ["order", "algo"]


class _FinishedTask:
    def done(self):
        return True

    def result(self):
        return None

    def add_done_callback(self, cb):
        return None


def test_start_without_native_brackets_says_there_is_no_stop_at_the_venue(tmp_path, monkeypatch, caplog, live_loop):
    import scripts.run_live_nautilus as live
    from backend_nautilus.tests.test_t18_real_node import (
        _BoundaryReached, _offline_launcher, _run_launcher, _testnet_env,
    )
    from nautilus_trader.live import node as node_module

    name = "t4_no_stop_line"
    _offline_launcher(monkeypatch, live, tmp_path, name, mode="bar_close")
    _testnet_env(monkeypatch, armed=False)
    monkeypatch.setattr(
        live, "_handle_testnet_reconciliation",
        lambda *a, **k: (_ for _ in ()).throw(_BoundaryReached("ready")),
    )
    _run_launcher(monkeypatch, live, node_module, argv=[
        "--strategy", name, "--strategies-dir", str(tmp_path),
        "--testnet-exec", "--session-id", "t4-nostop", "--capital", "1000",
        "--leverage", "1", "--allow-latency-unvalidated",
        "--allow-robustness-unvalidated",
    ])
    with caplog.at_level(logging.WARNING):
        with pytest.raises(_BoundaryReached, match="ready"):
            live.main()
    assert "no stop at the venue" in caplog.text.lower()


# ── 3. S4 with event entries, partial fills, net and hand touches ────────────

def _ledger_total(ledger):
    return sum(d["realized_pnl_usdt"] for d in ledger.snapshot()["days"].values())


def _attach(s, ledger, *, max_loss=1e9, max_position=1e9):
    gate = ExecutionGate(
        enabled=True, dry_run=False,
        max_position_usdt=max_position, max_daily_loss_usdt=max_loss,
        max_leverage=100, session_start_equity=100_000.0,
        daily_loss_ledger=ledger,
    )
    s._config.execution_gate = gate
    return gate


def _open_ledger(tmp_path):
    return DailyLossLedger(
        default_ledger_path(tmp_path, "testnet", "acct"),
        lane="testnet", account="acct",
    )


def test_position_limit_counts_event_partial_entry_fill(tmp_path):
    from backend_nautilus.tests import _t9_live_venue_double as D
    from backend_nautilus.tests import test_verifier_round8 as R8

    s, v = R8._make(tmp_path, "LONG", eo="limit_ioc", entry=[(5, .04), (100, .04)])
    ledger = _open_ledger(tmp_path)
    try:
        gate = _attach(s, ledger, max_position=5_005.0)
        D.enter(s, v)
        D.run(s, v, v.t, 1_100, 50_000.0, 10)  # first slice filled, second still working
        order = next(o for o in v.o.values() if o["k"] == "LIMIT" and not o["r"])
        assert 0.0 < order["z"] < order["q"]
        exposure, reason = s._native_gate_existing_exposure_result(50_000.0, strict=True)
        assert reason is None
        assert exposure > 5_000.0 and exposure <= order["q"] * 50_050.0 + 1e-6
        # The position cap counts the open slice plus the working remainder.
        assert gate.allow_entry(
            symbol="BTCUSDT-PERP.BINANCE", notional_usdt=200.0, leverage=1,
            current_equity=100_000.0, existing_exposure_usdt=exposure,
            open_loss_usdt=0.0,
        ) is False
        assert gate.last_block_reason == "over_position_cap"
    finally:
        ledger.close()


def test_daily_loss_counts_event_partial_close_and_trips(tmp_path):
    from backend_nautilus.tests import _t9_live_venue_double as D
    from backend_nautilus.tests import test_verifier_round8 as R8

    s, v = R8._make(tmp_path, "LONG", eo="limit_ioc", stop=lambda q: [(4, q / 2), (2000, q / 2)])
    ledger = _open_ledger(tmp_path)
    try:
        gate = _attach(s, ledger, max_loss=0.5)
        D.enter(s, v)
        R8._run(s, v, 2_000)
        assert v.pos != 0
        # Price through the 0.5% stop: only the first stop slice fills yet.
        v.price(49_700.0)
        D.run(s, v, v.t, v.t + 150, 49_700.0, 10)
        assert v.pos != 0, "the second stop slice should still be pending"
        assert _ledger_total(ledger) < 0.0
        assert gate._tripped is True
        # The remaining slice closes later; the ledger keeps the exact total.
        R8._run(s, v, v.t + 3_000, 49_700.0)
        assert v.pos == 0
        assert _ledger_total(ledger) == pytest.approx(s._native_current_equity - 100_000.0, abs=0.05)
    finally:
        ledger.close()


def test_position_net_counts_for_daily_loss_and_works_after_kill_switch(tmp_path):
    from backend_nautilus.live import position_net as PN
    from backend_nautilus.tests import _t9_live_venue_double as D
    from backend_nautilus.tests import test_verifier_round8 as R8
    from backend_nautilus.tests.test_t38_position_net import NetVenue

    original, D.Venue = D.Venue, NetVenue
    try:
        s, v = R8._make(tmp_path, "LONG", eo="limit_ioc", entry=[(5, .04), (10, .04)])
    finally:
        D.Venue = original
    v.sign = 1
    PN.install_position_net(s, v.client, v.loop)
    ledger = _open_ledger(tmp_path)
    try:
        gate = _attach(s, ledger, max_loss=1_000.0)
        D.enter(s, v)
        R8._run(s, v, 2_000)
        assert s._live_position_net.state == "working"
        # Trip the kill switch while the position is open (ledger open loss).
        gate.check_daily_loss_and_maybe_trip(100_000.0, open_loss_usdt=1_500.0)
        assert gate._tripped is True and gate.enabled is False
        # The net keeps working after the trip: remove the working stops and
        # let the closePosition net fire at a loss.
        for stop in [o for o in v.o.values() if o.get("algo") and not o.get("cp")]:
            stop["live"] = False
        net = s._live_position_net
        v.price(net and next(o for o in v.o.values() if o.get("cp"))["sp"] - 100.0)
        R8._run(s, v, v.t + 30_000, v.px)
        assert v.pos == 0
        assert [r["exit_reason"] for r in s.native_trade_history] == ["position_net"]
        assert _ledger_total(ledger) == pytest.approx(s._native_current_equity - 100_000.0, abs=0.05)
        assert _ledger_total(ledger) < 0.0
    finally:
        ledger.close()


def test_hand_touch_result_counts_for_daily_loss_and_trips(tmp_path):
    from backend_nautilus.tests import _t9_live_venue_double as D
    from backend_nautilus.tests import test_t22_live as T22
    from backend_nautilus.tests import test_verifier_round8 as R8

    s, v = R8._make(tmp_path, "LONG")
    ledger = _open_ledger(tmp_path)
    try:
        gate = _attach(s, ledger, max_loss=0.01)
        D.enter(s, v)
        R8._run(s, v, 16_500)
        v.px = 50_000.0 - 100.0
        T22._hand(v, "SELL", .15, "web_rev", price=v.px)
        R8._run(s, v, v.t + 4_000, v.px)
        assert v.pos == 0
        assert any(r.get("intervened") for r in s.native_trade_history)
        assert _ledger_total(ledger) < 0.0
        assert _ledger_total(ledger) == pytest.approx(s._native_current_equity - 100_000.0, abs=0.05)
        assert gate._tripped is True
    finally:
        ledger.close()


def test_stops_and_closes_keep_working_after_kill_switch_trip(tmp_path):
    from backend_nautilus.tests import _t9_live_venue_double as D
    from backend_nautilus.tests import test_verifier_round8 as R8

    s, v = R8._make(tmp_path, "LONG")
    ledger = _open_ledger(tmp_path)
    try:
        gate = _attach(s, ledger, max_loss=1_000.0)
        D.enter(s, v)
        R8._run(s, v, 2_000)
        assert v.pos != 0
        gate.check_daily_loss_and_maybe_trip(100_000.0, open_loss_usdt=1_500.0)
        assert gate._tripped is True
        # Explicit close is allowed after the trip.
        s._submit_native_exit(D.ExitSignal("max_hold_time", v.px), v.px, D.B + v.t)
        R8._run(s, v, v.t + 5_000, v.px)
        assert v.pos == 0
        assert not gate.allow_entry(
            symbol="BTCUSDT-PERP.BINANCE", notional_usdt=100.0, leverage=1,
            current_equity=100_000.0,
        )
    finally:
        ledger.close()
