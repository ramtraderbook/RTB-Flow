"""T10 (S6/S12, W2): periodic full execution mass status on a real venue.

Covers the exchange-time cadence (30 s flat / 10 s exposed), fail-closed
completeness (any failed or partial query changes nothing), serialization with
the adapter's own reconnect mass status, a non-blocking event loop, the bounded
request weight, the single WARNING when a repair happens and the snapshot
observability (last time, result, count).
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import logging
import time
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest
from nautilus_trader.model.identifiers import ClientOrderId, InstrumentId

from backend_nautilus.live.mass_status import (
    BINANCE_FUTURES_REQUEST_WEIGHT_PER_MINUTE,
    MASS_STATUS_EXPOSURE_INTERVAL_S,
    MASS_STATUS_INTERVAL_S,
    MASS_STATUS_MAX_QUERIES_PER_PASS,
    MASS_STATUS_WEIGHT_BOUND_PER_PASS,
    PeriodicMassStatusReconciler,
    install_periodic_mass_status,
    query_accounts,
    worst_case_requests_per_minute,
)
from backend_nautilus.signals.exit_manager import ExitSignal
from backend_nautilus.tests import _t9_live_venue_double as D


def _runner_config():
    path = Path(__file__).resolve().parents[2] / "scripts" / "run_live_nautilus.py"
    spec = importlib.util.spec_from_file_location("_t10_runner", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module._intrabar_real_venue_exec_engine_config()


@pytest.fixture
def make(tmp_path, monkeypatch):
    config, engine_cls = _runner_config(), D.LiveExecutionEngine
    monkeypatch.setattr(D, "LiveExecutionEngine", lambda **k: engine_cls(config=config, **k))

    def build(direction="LONG", **k):
        D.EXQ.clear()
        s, v = D.make(tmp_path, direction, **k)
        v.sign = 1 if direction == "LONG" else -1
        v.due = {"o": 10_000, "p": 10_000}
        v.config = config
        return s, v

    return build


def _run(s, v, until, px=50_000.0, dt=100):
    def checks(_t):
        for key, secs, fn in (
            ("o", v.config.open_check_interval_secs, v.ee._check_orders_consistency),
            ("p", v.config.position_check_interval_secs, v.ee._check_positions_consistency),
        ):
            if secs and v.t >= v.due[key] + secs * 1000:
                v.due[key] = v.t
                v.loop.create_task(fn())
                for _ in range(6):
                    v.pump()

    D.run(s, v, v.t, until, px, dt, checks)


def _stop(v):
    return next(o for o in v.o.values() if o.get("algo") and o["live"])


def _open(make, direction="LONG"):
    s, v = make(direction)
    D.enter(s, v)
    _run(s, v, 2_000)
    return s, v


# ── cadence and repair ────────────────────────────────────────────────────

@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_lost_stop_report_is_repaired_within_the_exposure_interval(
    make, direction, caplog,
):
    s, v = _open(make, direction)
    reconciler = s.__dict__["_live_mass_status_reconciler"]
    _run(s, v, 12_500)
    assert reconciler.status()["count"] >= 1
    stop = _stop(v)
    stop["live"] = False  # its fill/cancel report is lost
    t0 = v.t
    caplog.clear()
    while v.t < t0 + 12_500 and v.stops() + 1e-9 < abs(v.pos):
        D.tick(s, v, v.t + 100, 50_000.0)
    assert v.stops() + 1e-9 >= abs(v.pos)
    # Worst uncovered time: at most the 10 s exposure cadence plus the query
    # round trip and the next tick.
    # 10 s exposure cadence plus the short confirmation/repair reads.
    assert v.t - t0 <= 12_000, v.t - t0
    warnings = [
        r for r in caplog.records
        if r.levelno == logging.WARNING and "mass status" in r.getMessage()
    ]
    assert len(warnings) == 1, [r.getMessage() for r in warnings]
    status = reconciler.status()
    assert status["result"] == "repaired"
    assert status["repaired_count"] == 1
    assert status["count"] >= 2
    assert D.B + t0 <= status["last_ts"] <= D.B + v.t
    assert not D.problems(s, v)


def test_flat_session_waits_for_the_30s_cadence(make):
    s, v = _open(make, "LONG")
    reconciler = s.__dict__["_live_mass_status_reconciler"]
    s._submit_native_exit(ExitSignal("max_hold_time", 50_000.0), 50_000.0, D.B + v.t)
    v.pump()
    _run(s, v, 3_000)
    assert v.pos == 0
    assert reconciler.status()["count"] == 0
    _run(s, v, 30_500)
    assert reconciler.status()["count"] == 0  # still under 30 s of exchange time
    _run(s, v, 32_000)
    status = reconciler.status()
    assert status["count"] == 1
    assert status["result"] == "unchanged"
    assert status["interval_s"] == MASS_STATUS_INTERVAL_S
    assert status["exposure_interval_s"] == MASS_STATUS_EXPOSURE_INTERVAL_S


# ── completeness: a failed or partial query changes nothing ───────────────

@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
@pytest.mark.parametrize(
    "failing_query",
    [
        "query_open_orders",
        "query_open_algo_orders",
        "query_futures_position_risk",
    ],
)
def test_any_failed_query_discards_the_pass_and_changes_nothing(
    make, direction, failing_query,
):
    s, v = _open(make, direction)
    reconciler = s.__dict__["_live_mass_status_reconciler"]
    stop = _stop(v)
    stop_cid = stop["c"]
    stop["live"] = False  # a complete mass status would cancel/replace it
    original = getattr(v, failing_query)

    async def failing(symbol=None, **k):
        raise D.err(-1021, "Timestamp for this request is outside of the recvWindow.")

    setattr(v, failing_query, failing)
    before_status = v.cache.order(ClientOrderId(stop_cid)).status
    before_req = Counter(v.req)
    _run(s, v, 13_000)
    status = reconciler.status()
    assert status["count"] >= 1
    assert status["result"] == "incomplete"
    assert status["discarded_reads"] >= 1
    assert status["last_discarded_reason"] == "incomplete"
    assert v.req == before_req  # no order was sent from a partial read
    assert v.stops() == 0
    assert v.cache.order(ClientOrderId(stop_cid)).status == before_status
    assert v.cache.positions_open(instrument_id=v.inst.id) is not None

    # Complete answers again: two complete reads repair the stop.
    setattr(v, failing_query, original)
    _run(s, v, 25_000)
    assert v.stops() + 1e-9 >= abs(v.pos)
    assert reconciler.status()["repaired_count"] == 1
    assert not D.problems(s, v)


def test_discarded_pass_logs_no_repair_warning(make, caplog):
    s, v = _open(make, "LONG")
    stop = _stop(v)
    stop["live"] = False
    original = v.query_futures_position_risk

    async def failing(symbol=None, **k):
        raise D.err(-1021, "Timestamp for this request is outside of the recvWindow.")

    v.query_futures_position_risk = failing
    caplog.clear()
    _run(s, v, 13_000)
    assert s.__dict__["_live_mass_status_reconciler"].status()["result"] == "incomplete"
    warnings = [
        r for r in caplog.records
        if r.levelno == logging.WARNING and "mass status" in r.getMessage()
    ]
    assert warnings == []
    v.query_futures_position_risk = original


# ── serialization with the reconnect's own mass status, non-blocking loop ─

class _FakeCache:
    def orders(self, instrument_id=None):
        return []

    def positions(self, instrument_id=None):
        return []


class _FakeStrategy:
    cache = _FakeCache()
    portfolio = SimpleNamespace(net_position=lambda _iid: 0.0)


class _FakeEngine:
    def __init__(self):
        self.reconciled = []

    def reconcile_execution_mass_status(self, report):
        self.reconciled.append(report)


class _SlowAccount:
    def __init__(self) -> None:
        self.running = 0
        self.max_running = 0
        self.report_queries = 0
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def query_futures_position_risk(self, symbol=None, **k):
        self.running += 1
        self.max_running = max(self.max_running, self.running)
        self.report_queries += 1
        self.started.set()
        try:
            await self.release.wait()
        finally:
            self.running -= 1
        return []

    async def query_open_orders(self, symbol=None, **k):
        return []

    async def query_open_algo_orders(self, symbol=None, **k):
        return []


class _SlowClient:
    def __init__(self):
        from nautilus_trader.model.identifiers import AccountId, ClientId, Venue

        self.id = ClientId("BINANCE")
        self.account_id = AccountId("BINANCE-USDT_FUTURES-master")
        self.venue = Venue("BINANCE")
        self._account = _SlowAccount()
        self._http_account = self._account
        self._futures_http_account = self._account
        self.running = 0
        self.max_running = 0
        self.started = self._account.started
        self.release = self._account.release
        self.reconnect_started = asyncio.Event()
        self.reconnect_release = asyncio.Event()
        self.reconnect_calls = 0

    @property
    def report_queries(self):
        return self._account.report_queries

    async def generate_mass_status(self, lookback_mins=None):
        self.reconnect_calls += 1
        self.running += 1
        self.max_running = max(self.max_running, self.running + self._account.running)
        try:
            self.reconnect_started.set()
            await self.reconnect_release.wait()
            return "reconnect-mass-status"
        finally:
            self.running -= 1


def _drain(loop, turns=6):
    for _ in range(turns):
        loop.run_until_complete(asyncio.sleep(0))


def test_pass_and_reconnect_mass_status_never_overlap():
    loop = asyncio.new_event_loop()
    try:
        client = _SlowClient()
        engine = _FakeEngine()
        reconciler = install_periodic_mass_status(
            _FakeStrategy(), engine, client, loop=loop, instrument_id=InstrumentId.from_str("BTCUSDT-PERP.BINANCE"),
        )
        reconciler.poll(1_000.0, exposed=True)  # initialize the cadence
        reconciler.poll(11_500.0, exposed=True)  # first pass is due
        _drain(loop)
        assert client.started.is_set()
        # While our read awaits its queries, the adapter's reconnect path
        # requests its own mass status: it must wait, never run concurrently.
        reconnect_task = loop.create_task(client.generate_mass_status(lookback_mins=None))
        _drain(loop)
        assert not reconnect_task.done()
        assert client.reconnect_calls == 0
        assert client.running + client._account.running == 1
        # A second poll while the pass is in flight does nothing.
        reconciler.poll(25_000.0, exposed=True)
        _drain(loop)
        assert client.report_queries == 1
        client.release.set()
        _drain(loop)
        assert reconciler.status()["count"] == 1
        # Our pass released the lock; only now may the reconnect's own mass
        # status start (serialized, never overlapping).
        assert not reconnect_task.done()
        client.reconnect_release.set()
        _drain(loop)
        loop.run_until_complete(asyncio.wait_for(reconnect_task, 1.0))
        assert reconnect_task.result() == "reconnect-mass-status"
        assert reconciler.status()["result"] == "unchanged"
    finally:
        loop.close()


def test_adapter_mass_status_in_flight_makes_the_pass_skip_busy():
    loop = asyncio.new_event_loop()
    try:
        client = _SlowClient()
        engine = _FakeEngine()
        reconciler = install_periodic_mass_status(
            _FakeStrategy(), engine, client, loop=loop, instrument_id=InstrumentId.from_str("BTCUSDT-PERP.BINANCE"),
        )
        reconnect_task = loop.create_task(client.generate_mass_status(lookback_mins=None))
        _drain(loop)
        assert client.reconnect_started.is_set()
        reconciler.poll(1_000.0, exposed=True)
        reconciler.poll(11_500.0, exposed=True)
        _drain(loop)
        assert client.report_queries == 0  # never two reads/reconciliations at once
        assert reconciler.status()["busy_skips"] == 1
        assert reconciler.status()["count"] == 0
        client.reconnect_release.set()
        loop.run_until_complete(asyncio.wait_for(reconnect_task, 1.0))
        assert engine.reconciled == []
    finally:
        loop.close()


def test_pass_does_not_block_the_event_loop():
    loop = asyncio.new_event_loop()
    try:
        client = _SlowClient()
        engine = _FakeEngine()
        reconciler = install_periodic_mass_status(
            _FakeStrategy(), engine, client, loop=loop, instrument_id=InstrumentId.from_str("BTCUSDT-PERP.BINANCE"),
        )
        reconciler.poll(1_000.0, exposed=True)
        reconciler.poll(11_500.0, exposed=True)
        _drain(loop)
        assert client.started.is_set()
        ticks = {"n": 0}

        async def ticker():
            for _ in range(5):
                ticks["n"] += 1
                await asyncio.sleep(0)
            return "ran"

        assert loop.run_until_complete(asyncio.wait_for(ticker(), 1.0)) == "ran"
        assert ticks["n"] == 5
        assert reconciler.status()["count"] == 0  # our read is still awaiting queries
        client.release.set()
        _drain(loop)
        assert reconciler.status()["count"] == 1
        assert reconciler.status()["result"] == "unchanged"
    finally:
        loop.close()


# ── request weight and HTTP account observer ──────────────────────────────

def test_request_weight_is_bounded_against_the_2400_per_minute_budget(make):
    flat = worst_case_requests_per_minute(MASS_STATUS_INTERVAL_S)
    exposed = worst_case_requests_per_minute(MASS_STATUS_EXPOSURE_INTERVAL_S)
    assert flat == MASS_STATUS_WEIGHT_BOUND_PER_PASS * 2.0
    assert exposed == MASS_STATUS_WEIGHT_BOUND_PER_PASS * 6.0
    assert flat / BINANCE_FUTURES_REQUEST_WEIGHT_PER_MINUTE <= 0.05
    assert exposed / BINANCE_FUTURES_REQUEST_WEIGHT_PER_MINUTE <= 0.15
    with pytest.raises(ValueError):
        worst_case_requests_per_minute(0.0)

    s, v = _open(make, "LONG")
    calls = Counter()
    for name in (
        "query_open_orders", "query_all_orders", "query_open_algo_orders",
        "query_all_algo_orders", "query_futures_position_risk", "query_user_trades",
    ):
        original = getattr(v, name)

        def wrapper(*a, _orig=original, _name=name, **k):
            calls[_name] += 1
            return _orig(*a, **k)

        setattr(v, name, wrapper)
    _run(s, v, 13_000)  # one read while exposed (at ~11 s)
    assert s.__dict__["_live_mass_status_reconciler"].status()["count"] == 1
    assert calls["query_open_orders"] == 1
    assert calls["query_open_algo_orders"] == 1
    assert calls["query_futures_position_risk"] == 1
    assert calls["query_all_orders"] == 0
    assert calls["query_all_algo_orders"] == 0
    assert calls["query_user_trades"] == 0
    assert sum(calls.values()) == 3 <= MASS_STATUS_MAX_QUERIES_PER_PASS


def test_http_account_observer_targets_exist_on_the_real_binance_client(make):
    s, v = _open(make, "LONG")
    accounts = query_accounts(v.client)
    assert accounts, "Nautilus no longer exposes the HTTP account attributes"
    for name in ("_http_account", "_futures_http_account"):
        assert hasattr(v.client, name), f"Nautilus changed {name}"
    # Every query failure inside the client is observed, even one the adapter
    # swallows into an empty report list.
    from backend_nautilus.live import mass_status as mod

    original = v.query_all_orders

    async def failing(symbol=None, **k):
        raise D.err(-1021, "Timestamp for this request is outside of the recvWindow.")

    v.query_all_orders = failing
    with mod._record_query_failures(v.client) as failures:
        v.loop.run_until_complete(
            mod.build_execution_mass_status(
                v.client, v.inst.id, (D.B + v.t) * 1_000_000,
            )
        )
    assert failures, "swallowed BinanceError was not observed"
    v.query_all_orders = original


# ── snapshot observability ────────────────────────────────────────────────

def test_snapshot_reports_mass_status_last_time_result_and_count(tmp_path):
    from scripts.run_live_nautilus import _PublisherThread

    status = {
        "last_ts": 1700000022000.0, "result": "repaired", "count": 3,
        "repaired_count": 1, "last_repaired_ts": 1700000022000.0,
        "busy_skips": 0, "interval_s": 30.0, "exposure_interval_s": 10.0,
    }
    strategy = SimpleNamespace(
        _sim=None, _native_current_equity=10_000.0,
        native_trade_history=[], native_trades_for_metrics=lambda: [],
        _current_position=None, signals=[],
        evaluation_result_metadata=lambda: {"evaluation_mode": "on_change"},
        entry_execution_result_metadata=lambda: {},
        _live_mass_status_reconciler=SimpleNamespace(status=lambda: dict(status)),
    )
    args = argparse.Namespace(strategy="mass_status_probe", testnet=False)
    publisher = _PublisherThread(
        strategy=strategy, registry=SimpleNamespace(get=lambda _k: None), args=args,
        start_ts=time.time(), initial_capital=10_000.0,
        snapshot_file=str(tmp_path / "snap.json"),
        snapshot_file_tmp=str(tmp_path / "snap.tmp"),
    )
    snap = publisher._build_snapshot()
    assert snap["mass_status_reconciliation"] == status
    assert snap["mass_status_reconciliation"]["last_ts"] == 1700000022000.0
    assert snap["mass_status_reconciliation"]["result"] == "repaired"
    assert snap["mass_status_reconciliation"]["count"] == 3

    # Without a reconciler (paper/bar_close) the key is absent.
    strategy._live_mass_status_reconciler = None
    snap = publisher._build_snapshot()
    assert "mass_status_reconciliation" not in snap


def test_install_is_not_for_paper_sessions():
    """The reconciler is only installed on the shared real-venue builder."""
    import inspect
    from scripts import run_live_nautilus as runner

    src = Path(runner.__file__).read_text(encoding="utf-8")
    # One definition + one call, inside the builder shared by testnet/mainnet.
    assert src.count("_install_intrabar_mass_status(") == 2
    assert "_install_intrabar_mass_status(" in inspect.getsource(
        runner._build_real_venue_session,
    )
    main_src = inspect.getsource(runner.main)
    assert main_src.count("_build_real_venue_session(") == 2
    paper_start = main_src.index("# ── Paper (Sandbox) path — native by default")
    paper_end = main_src.index(
        "Register actors and strategy with the trader", paper_start,
    )
    paper_block = main_src[paper_start:paper_end]
    assert "_build_real_venue_session(" not in paper_block
    assert "_install_intrabar_mass_status(" not in paper_block
    assert "_live_mass_status_reconciler" not in paper_block
    assert runner._intrabar_real_venue_exec_engine_config().reconciliation is True
