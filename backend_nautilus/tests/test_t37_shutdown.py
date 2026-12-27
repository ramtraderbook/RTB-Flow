"""T37/S6: no blocked disk or log sink delays a stop, a close or the last state."""
from __future__ import annotations

import json
import logging
import threading
import time
import weakref
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import scripts.run_live_nautilus as runner
from backend_nautilus.live import loop_stall
from backend_nautilus.live.fill_recorder import LiveFillRecorder
from backend_nautilus.live.live_recorder import LiveTradeRecorder
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_t37_loop_never_waits as H


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
@pytest.mark.parametrize("mode", ["on_change", "bar_close"])
def test_ctrl_c_with_an_open_position_and_a_blocked_disk(tmp_path, monkeypatch, direction, mode):
    D.EXQ.clear()
    s, v = H._make(tmp_path, direction, mode, monkeypatch)
    publisher = H._publisher(s, tmp_path / "snapshot.json")
    fills = LiveFillRecorder(capture_root=str(tmp_path / "rec"), session_id="t37")
    trades = LiveTradeRecorder(capture_root=str(tmp_path / "rec"), session_id="t37")
    released = threading.Event()
    calls = []
    try:
        H._enter(s, v, mode)
        assert abs(v.pos) > 1e-9, v.exc
        real = runner._atomic_write_json
        monkeypatch.setattr(runner, "_atomic_write_json",
                            lambda *a, **k: (released.wait(H.BLOCK_S), real(*a, **k))[1])
        for recorder, name in ((fills, "_write_jsonl"), (trades, "_write_shards")):
            entered = threading.Event()
            inner = getattr(recorder, name)

            def blocked(rows, inner=inner, entered=entered):
                entered.set()
                released.wait(H.BLOCK_S)
                return inner(rows)

            setattr(recorder, name, blocked)
            recorder._buffer.append({"timestamp": 0, "price": 1.0, "quantity": 1.0,
                                     "is_buyer_maker": True})
            recorder._executor.submit(recorder._flush_locked)
            assert entered.wait(2.0)
        for name in ("new_order", "new_algo_order"):
            send = getattr(v, name)

            async def sent(send=send, **kw):
                calls.append(time.perf_counter())
                return await send(**kw)

            monkeypatch.setattr(v, name, sent)
        publisher.stop()  # the launcher path where the publisher ends first
        publisher.join(timeout=0.01)
        started = time.perf_counter()
        trades.on_stop()  # Nautilus stops actors before strategies
        fills.on_stop()
        s.on_stop()
        v.pump()
        assert calls, (v.exc, v.reqt[-8:])
        assert calls[0] - started < H.LIMIT_S, calls[0] - started
    finally:
        released.set()
        publisher.stop()
        publisher.join(timeout=H.BLOCK_S + 2)
        fills.flush()
        trades.flush()


def test_recorder_rows_survive_a_deferred_stop(tmp_path):
    recorder = LiveFillRecorder(capture_root=str(tmp_path), session_id="t37")
    release = threading.Event()
    real = recorder._write_jsonl
    recorder._write_jsonl = lambda rows: (release.wait(3), real(rows))[1]
    recorder._buffer.append({"n": 0})
    started = time.perf_counter()
    recorder.on_stop()
    assert time.perf_counter() - started < 0.3
    recorder._buffer.append({"n": 1})  # the close fill, booked after the actor stopped
    release.set()
    recorder.flush()
    rows = (tmp_path / "t37" / "fills" / "fills.jsonl").read_text().splitlines()
    assert [json.loads(row)["n"] for row in rows] == [0, 1]


def test_the_row_evicted_by_a_requeue_is_warned(tmp_path, caplog):
    from collections import deque

    recorder = LiveFillRecorder(capture_root=str(tmp_path), session_id="t37")
    recorder._buffer = deque([{"n": 0}, {"n": 1}], maxlen=2)

    def fail(rows):
        recorder._buffer.append({"n": 2})
        raise OSError("disk")

    recorder._write_jsonl = fail
    with caplog.at_level(logging.WARNING, "backend_nautilus.live.fill_recorder"):
        recorder.flush()
    assert [r["n"] for r in recorder._buffer] == [1, 2]
    assert any(r.levelno == logging.WARNING and "1 oldest" in r.getMessage() for r in caplog.records)


class _Gate(logging.Handler):
    def __init__(self):
        super().__init__()
        self.entered, self.go, self.lines = threading.Event(), threading.Event(), []

    def emit(self, record):
        if record.getMessage() == "first":
            self.entered.set()
            self.go.wait(5)
        self.lines.append(record.getMessage())


def _logger(name, handler):
    target = logging.getLogger(name)
    target.setLevel(logging.DEBUG)
    target.propagate = False
    target.addHandler(handler)
    return target


def test_a_blocked_sink_keeps_bounded_memory_and_drops_the_least_severe(monkeypatch):
    monkeypatch.setattr(loop_stall, "LOG_QUEUE_LIMIT", 4)
    gate = _Gate()
    target = _logger("t37.bound", gate)
    ours = _Gate()
    reports = _logger("live.loop_stall", ours)
    queued = loop_stall.install_queued_logging()
    try:
        target.info("first")
        assert gate.entered.wait(2)
        target.critical("c1")
        target.warning("w1")
        for index in range(20):
            target.debug("d%d", index)
        target.warning("w2")
        target.info("i1")
    finally:
        gate.go.set()
        queued.close()
        target.removeHandler(gate)
        reports.removeHandler(ours)
        reports.propagate = True
    assert gate.lines == ["first", "c1", "w1", "w2", "i1"]
    assert len(ours.lines) == 1 and "20" in ours.lines[0] and "DEBUG=20" in ours.lines[0]


def test_logging_shutdown_does_not_wait_for_a_blocked_handler():
    entered, release, done = threading.Event(), threading.Event(), threading.Event()

    class Stream:
        def write(self, text):
            entered.set()
            release.wait(5)

        def flush(self):
            pass

    handler = logging.StreamHandler(Stream())
    target = _logger("t37.stuckwrite", handler)
    queued = loop_stall.install_queued_logging()
    thread = threading.Thread(
        target=lambda: (logging.shutdown([weakref.ref(handler)]), done.set()), daemon=True)
    try:
        target.info("x")
        assert entered.wait(2)
        queued.close(timeout_s=0.03)
        thread.start()
        assert done.wait(0.3)
    finally:
        release.set()
        queued._thread.join(2)
        target.removeHandler(handler)
    assert "handle" not in handler.__dict__ and logging.Logger.addHandler.__module__ == "logging"


def test_mutable_arguments_are_formatted_when_logged():
    gate = _Gate()
    target = _logger("t37.mutable", gate)
    queued = loop_stall.install_queued_logging()
    try:
        target.info("first")
        assert gate.entered.wait(2)
        state = {"side": "LONG"}
        target.info("position %s", state)
        state["side"] = "SHORT"
    finally:
        gate.go.set()
        queued.close()
        target.removeHandler(gate)
    assert gate.lines[1] == "position {'side': 'LONG'}"


@pytest.mark.parametrize("status", ["running", "starting"])
def test_a_session_without_an_ordered_end_is_unknown_not_flat(tmp_path, status):
    snapshot = tmp_path / "snapshot.json"
    snapshot.write_text(json.dumps({"status": status, "position": None, "capital": 900.0,
                                    "gate_status": {"kill_switch_tripped": True}}))
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"capital": 1000.0, "position": None}))
    got = runner._read_crash_recovery_state_mainnet(str(state), str(snapshot), 500.0)
    assert got["position"] is None and got["capital"] == 900.0 and got["kill_switch_tripped"]
    got["kill_switch_tripped"] = False  # that refusal is another rule
    for reconcile, refusal in (
        (runner._reconcile_testnet_state, runner.TestnetReconciliationRefusedError),
        (runner._reconcile_real_state, runner.RealReconciliationRefusedError),
    ):
        strategy = MagicMock()
        with pytest.raises(refusal, match="ambiguous"):
            reconcile(strategy, got)
        assert not strategy.method_calls


def test_an_ordered_flat_end_still_arms(tmp_path):
    snapshot = tmp_path / "snapshot.json"
    snapshot.write_text(json.dumps({"status": "offline", "position": None}))
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"capital": 1000.0, "position": None}))
    got = runner._read_crash_recovery_state_mainnet(str(state), str(snapshot), 500.0)
    strategy = SimpleNamespace(
        reconcile_flat_restart=lambda **_: None, _pending_native_exit=None,
        _pending_native_exit_reason=None, _current_position=None, _native_open_trade=None,
    )
    out = runner._reconcile_testnet_state(strategy, got)
    assert out["outcome"] == "fresh_start"


def test_main_ends_the_publisher_and_l2_recorder_after_the_close_is_booked():
    import inspect

    source = inspect.getsource(runner.main)
    end = source[source.index("\n        node.run()"):]
    booked = end.index("_wait_for_shutdown_close_booking(")
    for call in ("publisher.stop()", "publisher.join(", "l2_recorder.close()",
                 "publisher.write_final_snapshot()", "recorder.flush()"):
        assert end.index(call) > booked, call
