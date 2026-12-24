"""T5e — cheap per-session event-loop lag measurement exposed in the snapshot."""
from __future__ import annotations

import asyncio
import argparse
import threading
import time
from types import SimpleNamespace

from backend_nautilus.live.loop_lag import LoopLagMonitor


def test_loop_lag_monitor_measures_a_blocked_event_loop():
    loop = asyncio.new_event_loop()
    ready = threading.Event()

    def runner():
        asyncio.set_event_loop(loop)
        ready.set()
        loop.run_forever()

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    assert ready.wait(2.0)
    monitor = LoopLagMonitor(loop, interval_s=0.05)
    monitor.start()
    try:
        time.sleep(0.15)
        loop.call_soon_threadsafe(time.sleep, 0.20)
        time.sleep(0.45)
        stats = monitor.stats()
    finally:
        monitor.stop()
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=2.0)
        loop.close()
    assert stats["samples"] >= 1
    assert stats["max_ms"] >= 120.0, stats
    assert stats["p99_ms"] >= 0.0
    assert set(stats) >= {"max_ms", "p99_ms", "samples"}


def test_snapshot_exposes_loop_lag_stats(tmp_path):
    from scripts.run_live_nautilus import _PublisherThread

    stats = {"max_ms": 42.5, "p99_ms": 12.0, "samples": 30}
    strategy = SimpleNamespace(
        _sim=None, _native_current_equity=10_000.0,
        native_trade_history=[], native_trades_for_metrics=lambda: [],
        _current_position=None, signals=[],
        evaluation_result_metadata=lambda: {"evaluation_mode": "on_change"},
        entry_execution_result_metadata=lambda: {},
    )
    args = argparse.Namespace(strategy="loop_lag_probe", testnet=False)
    registry = SimpleNamespace(get=lambda _k: None)
    publisher = _PublisherThread(
        strategy=strategy, registry=registry, args=args,
        start_ts=time.time(), initial_capital=10_000.0,
        snapshot_file=str(tmp_path / "snap.json"),
        snapshot_file_tmp=str(tmp_path / "snap.tmp"),
        loop_lag_monitor=SimpleNamespace(stats=lambda: dict(stats)),
    )
    snap = publisher._build_snapshot()
    assert snap["loop_lag"] == stats


def test_loop_lag_partitions_startup_from_session_measurement():
    """Start-up seeding lag is reported separately from the session window."""
    loop = asyncio.new_event_loop()
    ready = threading.Event()

    def runner():
        asyncio.set_event_loop(loop)
        ready.set()
        loop.run_forever()

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    assert ready.wait(2.0)
    monitor = LoopLagMonitor(loop, interval_s=0.02)
    monitor.start()
    try:
        time.sleep(0.06)
        loop.call_soon_threadsafe(time.sleep, 0.18)
        time.sleep(0.30)
        startup_only = monitor.stats()
        assert startup_only["max_ms"] >= 120.0, startup_only
        monitor.mark_ready()
        time.sleep(0.08)
        loop.call_soon_threadsafe(time.sleep, 0.06)
        time.sleep(0.20)
        live = monitor.stats()
        startup = monitor.startup_stats()
    finally:
        monitor.stop()
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=2.0)
        loop.close()
    assert startup["max_ms"] >= 120.0, startup
    assert startup["samples"] >= 1
    assert live["samples"] >= 1
    # The 180 ms seed stall must not inflate the post-startup session maximum.
    assert live["max_ms"] < 120.0, live


def test_snapshot_reports_startup_separately_and_waits_for_running_book(tmp_path):
    from scripts.run_live_nautilus import _PublisherThread

    live_stats = {"max_ms": 18.0, "p99_ms": 7.0, "samples": 9}
    startup_stats = {"max_ms": 22000.0, "p99_ms": 1000.0, "samples": 40}

    class _Monitor:
        def __init__(self):
            self.ready = False
            self.ready_calls = 0

        def mark_ready(self):
            self.ready = True
            self.ready_calls += 1

        def stats(self):
            return dict(live_stats if self.ready else startup_stats)

        def startup_stats(self):
            return dict(startup_stats)

    monitor = _Monitor()
    node = SimpleNamespace(is_running=False)
    depth_state = {"book_valid": False}
    strategy = SimpleNamespace(
        _sim=None, _native_current_equity=10_000.0,
        native_trade_history=[], native_trades_for_metrics=lambda: [],
        _current_position=None, signals=[],
        evaluation_result_metadata=lambda: {"evaluation_mode": "on_change"},
        entry_execution_result_metadata=lambda: {},
        _live_depth_status_provider=lambda now_ms=None: dict(depth_state),
    )
    args = argparse.Namespace(strategy="loop_lag_gate_probe", testnet=False)
    registry = SimpleNamespace(get=lambda _k: None)
    publisher = _PublisherThread(
        strategy=strategy, registry=registry, args=args,
        start_ts=time.time(), initial_capital=10_000.0,
        snapshot_file=str(tmp_path / "snap.json"),
        snapshot_file_tmp=str(tmp_path / "snap.tmp"),
        node=node, loop_lag_monitor=monitor,
    )
    snap = publisher._build_snapshot()
    assert monitor.ready_calls == 0
    assert snap["loop_lag_startup"] == startup_stats
    node.is_running = True
    snap = publisher._build_snapshot()
    assert monitor.ready_calls == 0, "node running alone is not a valid first book"
    depth_state["book_valid"] = True
    snap = publisher._build_snapshot()
    assert monitor.ready_calls == 1
    snap = publisher._build_snapshot()
    assert monitor.ready_calls == 1, "ready latch must be one-shot"
    assert snap["loop_lag"] == live_stats
    assert snap["loop_lag_startup"] == startup_stats
