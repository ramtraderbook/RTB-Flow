"""T37/S6: nothing between an entry fill and its stop waits for disk, a pipe or a lock."""
from __future__ import annotations

import argparse
import logging
import os
import threading
import time

import pytest

import scripts.run_live_nautilus as runner
from backend_nautilus.live.fill_recorder import LiveFillRecorder
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_intrabar_partial_entries as H
from backend_nautilus.tests import test_verifier_round8 as R8

BLOCK_S = 3.0
LIMIT_S = 0.3


class _Registry:
    def get(self, key):
        return None


def _make(tmp_path, direction, mode, monkeypatch):
    if mode == "bar_close":
        build = H._build
        monkeypatch.setattr(H, "_build", lambda *a, **k: build(*a, mode="bar_close", **k))
        s, v = R8._make(tmp_path / "venue", direction, cool=10**7, eo="market")
    else:
        s, v = R8._make(tmp_path / "venue", direction, cool=10**7)
    return s, v


def _publisher(s, path):
    args = argparse.Namespace(strategy="bd", testnet=True, session_id="t37")
    publisher = runner._PublisherThread(
        strategy=s, registry=_Registry(), args=args, start_ts=time.time(),
        initial_capital=1000.0, snapshot_file=str(path),
        snapshot_file_tmp=str(path) + ".tmp", reconciliation=None,
    )
    publisher.start()
    s._config.live_snapshot_flush_callback = publisher.flush_now
    return publisher


class _SlowStream:
    def __init__(self):
        self.blocked = False
        self.text = []

    def write(self, value):
        if not self.blocked:
            self.blocked = True
            time.sleep(BLOCK_S)
        self.text.append(value)

    def flush(self):
        pass


def _enter(s, v, mode):
    if mode == "bar_close":
        s._bridge._adapter.set("ohlcv_close", 50_000.0)
        D.tick(s, v, 1_000, 50_000.0)
        s._evaluate(D.B + v.t)
        v.pump()
        D.run(s, v, v.t, v.t + 200, 50_000.0, 20)
    else:
        D.enter(s, v)
        D.run(s, v, v.t, v.t + 200, 50_000.0, 20)


def _fill_to_stop_seconds(s, v, mode):
    times = {}

    def stamp(event):
        if type(event).__name__ == "OrderFilled":
            times.setdefault("fill", time.perf_counter())

    s.msgbus.subscribe("events.order.*", stamp, priority=100)
    send = v.new_algo_order

    async def new_algo_order(**kw):
        times.setdefault("stop", time.perf_counter())
        return await send(**kw)

    v.new_algo_order = new_algo_order
    _enter(s, v, mode)
    assert "fill" in times and "stop" in times, (times, v.exc, v.reqt[-8:])
    return times["stop"] - times["fill"]


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
@pytest.mark.parametrize("mode", ["on_change", "bar_close"])
@pytest.mark.parametrize("blocked", ["os_replace", "write", "stdout", "fills"])
def test_stop_leaves_while_io_is_blocked(tmp_path, monkeypatch, direction, mode, blocked):
    D.EXQ.clear()
    s, v = _make(tmp_path, direction, mode, monkeypatch)
    snapshot = tmp_path / "snapshot.json"
    publisher = _publisher(s, snapshot)
    queued = handler = recorder = None
    target = logging.getLogger("signals.yaml_signal_strategy")
    hit = threading.Event()
    real_replace, real_write = os.replace, runner._atomic_write_json
    try:
        if blocked == "os_replace":
            def replace(src, dst):
                if str(dst).endswith("snapshot.json") and not hit.is_set():
                    hit.set()
                    time.sleep(BLOCK_S)
                return real_replace(src, dst)
            monkeypatch.setattr(runner.os, "replace", replace)
        elif blocked == "write":
            def write(path, payload, **kw):
                if str(path).endswith("snapshot.json") and not hit.is_set():
                    hit.set()
                    time.sleep(BLOCK_S)
                return real_write(path, payload, **kw)
            monkeypatch.setattr(runner, "_atomic_write_json", write)
        elif blocked == "stdout":
            from backend_nautilus.live.loop_stall import install_queued_logging

            handler = logging.StreamHandler(_SlowStream())
            target.addHandler(handler)
            target.setLevel(logging.INFO)
            queued = install_queued_logging()
        else:
            recorder = LiveFillRecorder(capture_root=str(tmp_path / "fills"), session_id="t37")
            recorder._periodic_flush_s = 0.0
            real_jsonl = recorder._write_jsonl

            def write_jsonl(rows):
                if not hit.is_set():
                    hit.set()
                    time.sleep(BLOCK_S)
                return real_jsonl(rows)

            recorder._write_jsonl = write_jsonl
            recorder._buffer.append({"client_order_id": "earlier"})
            recorder._executor.submit(recorder._flush_locked)
            assert hit.wait(2.0)
            s.msgbus.subscribe("events.order.*", recorder._on_order_event, priority=50)
        elapsed = _fill_to_stop_seconds(s, v, mode)
        assert elapsed < LIMIT_S, elapsed
    finally:
        publisher.stop()
        publisher.join(timeout=BLOCK_S + 2)
        if queued is not None:
            queued.close()
        if handler is not None:
            target.removeHandler(handler)
        if recorder is not None:
            recorder.on_stop()
