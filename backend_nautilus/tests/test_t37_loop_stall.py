"""T37: the stall recorder, the queued log writer and what they must not lose."""
from __future__ import annotations

import asyncio
import inspect
import io
import json
import logging
import time

import scripts.run_live_nautilus as runner
from backend_nautilus.live.fill_recorder import LiveFillRecorder
from backend_nautilus.live.loop_stall import LoopStallRecorder, install_queued_logging
from backend_nautilus.tests import test_live_shutdown_persistence as P


def _stalls(block):
    loop = asyncio.new_event_loop()
    recorder = LoopStallRecorder(loop)

    async def session():
        recorder.start()
        await asyncio.sleep(0.4)
        block()
        await asyncio.sleep(0.5)

    try:
        loop.run_until_complete(session())
    finally:
        recorder.stop()
        loop.close()
    return recorder.stats()


def _waiting_callback():
    time.sleep(1.2)


def _working_callback():
    end = time.thread_time() + 1.0
    while time.thread_time() < end:
        pass


def test_one_warning_with_stack_duration_and_cpu_per_episode(caplog):
    with caplog.at_level(logging.WARNING, logger="live.loop_stall"):
        stats = _stalls(_waiting_callback)
    assert stats["count"] == 1 and stats["in_progress"] is None
    episode = stats["episodes"][0]
    assert 1.1 <= episode["duration_s"] <= 2.0
    assert "_waiting_callback" in episode["stack"]
    assert episode["loop_thread_cpu_s"] < 0.2  # it waited, it did not work
    assert episode["process_cpu_s"] is not None and episode["gc_count"]
    warnings = [r for r in caplog.records if r.name == "live.loop_stall"]
    assert len(warnings) == 1 and "_waiting_callback" in warnings[0].getMessage()
    json.dumps(stats, allow_nan=False)


def test_work_is_told_apart_from_waiting():
    stats = _stalls(_working_callback)
    assert stats["count"] == 1
    assert stats["episodes"][0]["loop_thread_cpu_s"] > 0.7


def test_a_healthy_loop_records_nothing(caplog):
    with caplog.at_level(logging.WARNING, logger="live.loop_stall"):
        stats = _stalls(lambda: time.sleep(0.2))
    assert stats["count"] == 0 and stats["episodes"] == []
    assert not [r for r in caplog.records if r.name == "live.loop_stall"]


def test_queued_log_lines_are_all_written_in_order_at_close():
    class Slow(io.StringIO):
        def write(self, value):
            time.sleep(0.01)
            return super().write(value)

    stream = Slow()
    handler = logging.StreamHandler(stream)
    log = logging.getLogger("t37.order")
    log.addHandler(handler)
    log.propagate = False
    queued = install_queued_logging()
    try:
        started = time.perf_counter()
        for index in range(50):
            log.warning("line %d", index)
        assert time.perf_counter() - started < 0.2
    finally:
        queued.close()
        log.removeHandler(handler)
    assert stream.getvalue().split("\n")[:-1] == [f"line {i}" for i in range(50)]
    assert "handle" not in handler.__dict__


def test_a_failed_fills_write_keeps_the_rows_in_order_and_writes_them_once(tmp_path):
    recorder = LiveFillRecorder(capture_root=str(tmp_path), session_id="t37")
    real = recorder._write_jsonl

    def fail_once(rows):
        recorder._buffer.append({"n": 3})  # arrives while the write is failing
        recorder._write_jsonl = real
        raise OSError("disk")

    recorder._write_jsonl = fail_once
    recorder._buffer.extend([{"n": 1}, {"n": 2}])
    recorder.flush()
    recorder.on_stop()
    rows = (tmp_path / "t37" / "fills" / "fills.jsonl").read_text().splitlines()
    assert [json.loads(row)["n"] for row in rows] == [1, 2, 3]


def test_the_running_publisher_writes_an_event_flush_at_once_and_the_final_wins(tmp_path):
    path = tmp_path / "snapshot.json"
    publisher = P._make_publisher(runner, path, [])
    publisher._INTERVAL_S = 60.0
    publisher.start()
    try:
        publisher.flush_now()
        end = time.monotonic() + 3.0
        while not path.exists() and time.monotonic() < end:
            time.sleep(0.01)
        assert path.exists()
    finally:
        publisher.stop()
        publisher.join(timeout=2.0)
    assert not publisher.is_alive()
    publisher.write_final_snapshot()
    assert json.loads(path.read_text())["status"] == "offline"


def test_only_the_live_launcher_starts_the_recorder():
    source = inspect.getsource(runner.main)
    assert source.index("LoopStallRecorder(") < source.index("\n        node.run()")
    assert source.index("loop_stall.stop()") > source.index("\n        node.run()")
    assert source.index("queued_logging.close()") > source.index("write_final_snapshot()")
