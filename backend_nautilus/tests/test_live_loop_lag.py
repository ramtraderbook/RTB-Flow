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
