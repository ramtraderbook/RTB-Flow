"""S6/S7 open-orders snapshot and whole-chain dead-session detection (T3).

No network, no real orders, no credential file.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest


class _IdValue:
    def __init__(self, value):
        self.value = value


class _FakeOrder:
    def __init__(
        self,
        *,
        client_order_id,
        venue_order_id=None,
        order_type="STOP_MARKET",
        side="SELL",
        quantity=0.01,
        is_reduce_only=True,
        price=None,
        trigger_price=95000.0,
    ):
        self.client_order_id = _IdValue(client_order_id)
        self.venue_order_id = (
            _IdValue(venue_order_id) if venue_order_id is not None else None
        )
        self.order_type = SimpleNamespace(name=order_type)
        self.side = SimpleNamespace(name=side)
        self.quantity = quantity
        self.is_reduce_only = is_reduce_only
        self.price = price
        self.trigger_price = trigger_price


class _FakeCache:
    def __init__(self, orders, *, thread_guard=None, loop_thread_id=None):
        self.orders = list(orders)
        self.calls = []
        self._thread_guard = thread_guard
        self._loop_thread_id = loop_thread_id

    def orders_open(self, *, instrument_id=None):
        self.calls.append((instrument_id, threading.get_ident()))
        if self._thread_guard is not None and threading.get_ident() != self._loop_thread_id:
            self._thread_guard.append("wrong-thread")
        return list(self.orders)


class _FakeStrategy:
    def __init__(self, orders, *, thread_guard=None, loop_thread_id=None):
        self._sim = None
        self._instrument_id = "BTCUSDT-PERP.BINANCE"
        self.cache = _FakeCache(
            orders, thread_guard=thread_guard, loop_thread_id=loop_thread_id,
        )
        self._native_current_equity = 1000.0
        self.native_trade_history = []
        self.native_trades_for_metrics = lambda: []
        self._current_position = None
        self.signals = []
        self._config = SimpleNamespace(execution_gate=None)


def _args(strategy="momentum_long"):
    return SimpleNamespace(
        strategy=strategy,
        mode="testnet",
        session_id="sid-open-orders",
        strategy_yaml_sha256=None,
        campaign_id=None,
        candidate_id=None,
        mainnet_exec=False,
    )


def _make_publisher(tmp_path, strategy, *, node=None):
    from scripts.run_live_nautilus import _PublisherThread

    return _PublisherThread(
        strategy=strategy,
        registry=SimpleNamespace(get=lambda _key: None),
        args=_args(),
        start_ts=time.time(),
        initial_capital=1000.0,
        snapshot_file=str(tmp_path / "snapshot.json"),
        snapshot_file_tmp=str(tmp_path / "snapshot.json.tmp"),
        node=node,
        instrument_id="BTCUSDT-PERP.BINANCE",
        execution_venue="binance_testnet",
    )


def test_snapshot_publishes_open_orders_shape_from_strategy_cache(tmp_path):
    orders = [
        _FakeOrder(
            client_order_id="cid-stop",
            venue_order_id="vid-stop",
            order_type="STOP_MARKET",
            side="SELL",
            quantity=0.02,
            is_reduce_only=True,
            price=None,
            trigger_price=95000.0,
        ),
        _FakeOrder(
            client_order_id="cid-limit",
            venue_order_id=None,
            order_type="LIMIT",
            side="BUY",
            quantity="0.01",
            is_reduce_only=False,
            price=94000.0,
            trigger_price=None,
        ),
    ]
    publisher = _make_publisher(tmp_path, _FakeStrategy(orders))
    snapshot = publisher._build_snapshot()
    published = snapshot["open_orders"]
    assert len(published) == 2
    by_client = {order["client_order_id"]: order for order in published}
    stop = by_client["cid-stop"]
    assert stop == {
        "client_order_id": "cid-stop",
        "venue_order_id": "vid-stop",
        "type": "STOP_MARKET",
        "side": "SELL",
        "quantity": pytest.approx(0.02),
        "reduce_only": True,
        "price": None,
        "trigger_price": pytest.approx(95000.0),
    }
    limit = by_client["cid-limit"]
    assert limit["venue_order_id"] is None
    assert limit["type"] == "LIMIT"
    assert limit["side"] == "BUY"
    assert limit["quantity"] == pytest.approx(0.01)
    assert limit["reduce_only"] is False
    assert limit["price"] == pytest.approx(94000.0)
    assert limit["trigger_price"] is None


def test_snapshot_bounds_open_orders(tmp_path):
    from scripts.run_live_nautilus import _PublisherThread

    orders = [
        _FakeOrder(client_order_id=f"cid-{i:03d}", venue_order_id=f"vid-{i:03d}")
        for i in range(_PublisherThread._MAX_OPEN_ORDERS + 40)
    ]
    publisher = _make_publisher(tmp_path, _FakeStrategy(orders))
    snapshot = publisher._build_snapshot()
    assert len(snapshot["open_orders"]) == _PublisherThread._MAX_OPEN_ORDERS
    assert len({o["client_order_id"] for o in snapshot["open_orders"]}) == len(
        snapshot["open_orders"]
    )


def test_open_orders_read_is_scheduled_on_event_loop_not_publisher_thread(tmp_path):
    loop = asyncio.new_event_loop()
    loop_thread_id = {}
    started = threading.Event()

    def _run_loop():
        loop_thread_id["id"] = threading.get_ident()
        asyncio.set_event_loop(loop)
        loop.call_soon(started.set)
        loop.run_forever()

    thread = threading.Thread(target=_run_loop, daemon=True)
    thread.start()
    assert started.wait(timeout=5.0)
    wrong_thread = []
    strategy = _FakeStrategy(
        [_FakeOrder(client_order_id="cid-loop", venue_order_id="vid-loop")],
        thread_guard=wrong_thread,
        loop_thread_id=loop_thread_id["id"],
    )
    node = SimpleNamespace(kernel=SimpleNamespace(loop=loop))
    publisher = _make_publisher(tmp_path, strategy, node=node)
    try:
        # Publisher thread (the test caller) schedules the cache read on the loop.
        release = threading.Event()
        loop.call_soon_threadsafe(release.wait, 5.0)  # hold the loop meanwhile
        first = publisher._build_snapshot()
        second = publisher._build_snapshot()  # coalesced: still one pending refresh
        assert strategy.cache.calls == []
        assert wrong_thread == []
        first["open_orders"], second["open_orders"]  # both snapshots built cheaply
        release.set()
        deadline = time.time() + 5.0
        while time.time() < deadline and not strategy.cache.calls:
            time.sleep(0.01)
        assert strategy.cache.calls, "callback on event loop never read the cache"
        assert strategy.cache.calls[0][1] == loop_thread_id["id"]
        assert wrong_thread == []
        # Next snapshot reads the captured result without touching the cache.
        snap = publisher._build_snapshot()
        assert [o["client_order_id"] for o in snap["open_orders"]] == ["cid-loop"]
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5.0)
        loop.close()


def _expected_flatten_command(*, mainnet=False, symbol="BTCUSDT", fresh=False):
    venv = ".venv-nautilus/Scripts/python.exe" if os.name == "nt" else ".venv-nautilus/bin/python"
    if mainnet:
        parts = [
            venv, "scripts/flatten_venue.py", "--mainnet", "--flatten",
            "--confirm", f"FLATTEN-MAINNET-{symbol}",
        ]
    else:
        parts = [
            venv, "scripts/flatten_venue.py", "--flatten",
            "--confirm", f"FLATTEN-{symbol}",
        ]
    if fresh:
        parts.append("--confirm-live-process")
    return " ".join(parts)


def test_whole_chain_dead_process_with_only_open_orders_marks_session_and_fleet(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import backend_nautilus.api.live_routes as live_routes
    import scripts.trading_supervisor as ts
    from scripts.run_live_nautilus import _PublisherThread, _write_signed_session_snapshot

    session_id = "sid-open-only"
    sessions_dir = tmp_path / "logs" / "sessions"
    snapshot_path = sessions_dir / session_id / "snapshot.json"
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    strategy = _FakeStrategy(
        [_FakeOrder(client_order_id="cid-orphan", venue_order_id="vid-orphan")],
    )
    publisher = _PublisherThread(
        strategy=strategy,
        registry=SimpleNamespace(get=lambda _key: None),
        args=_args(),
        start_ts=time.time(),
        initial_capital=1000.0,
        snapshot_file=str(snapshot_path),
        snapshot_file_tmp=str(snapshot_path) + ".tmp",
        node=None,
        instrument_id="BTCUSDT-PERP.BINANCE",
        execution_venue="binance_testnet",
    )
    snapshot = publisher._build_snapshot()
    assert snapshot["position"] is None
    assert snapshot["open_orders"][0]["client_order_id"] == "cid-orphan"
    # Simulate the process dying after writing that snapshot: heartbeat stale.
    snapshot["heartbeat_ts"] = int((time.time() - 3600) * 1000)
    snapshot["status"] = "running"
    _write_signed_session_snapshot(
        str(snapshot_path), snapshot, logging.getLogger("test.t3"), None,
    )
    written = json.loads(snapshot_path.read_text(encoding="utf-8"))
    assert written["open_orders"][0]["client_order_id"] == "cid-orphan"

    app = FastAPI()
    app.include_router(live_routes.router)
    with patch.object(live_routes, "_SESSIONS_DIR", sessions_dir), \
         patch.object(live_routes, "_SNAPSHOT_FILE", tmp_path / "no-legacy.json"):
        with TestClient(app) as client:
            resp = client.get("/api/nautilus/live/sessions")
        assert resp.status_code == 200
        entries = resp.json()
    assert len(entries) == 1
    entry = entries[0]
    assert entry["session_id"] == session_id
    assert entry["status"] == "dead_with_position"
    assert entry["possible_open_position"] is True
    assert entry["died_with_position"] is True
    assert entry["flatten_command"] == _expected_flatten_command(
        mainnet=False, symbol="BTCUSDT", fresh=False,
    )

    proc = SimpleNamespace(poll=lambda: 1, kill=lambda: None)
    spec = ts.NodeSpec(
        name="node-open-only",
        strategy="momentum_long",
        session_id=session_id,
        venv_python="/fake/python",
        extra_args=[],
    )
    node = ts.NodeSupervisor(
        spec,
        str(tmp_path),
        spawn_fn=lambda _cmd: proc,
        read_snapshot_fn=lambda _path: written,
    )
    node.start(100.0)
    node.tick(101.0)
    fleet_entry = node.to_fleet_dict()
    assert fleet_entry["state"] == ts.NodeState.RESTARTING.value
    assert fleet_entry["possible_open_position"] is True
    assert fleet_entry["died_with_position"] is True
    assert fleet_entry["flatten_command"] == _expected_flatten_command(
        mainnet=False, symbol="BTCUSDT", fresh=False,
    )
