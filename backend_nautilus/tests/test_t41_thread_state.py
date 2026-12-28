"""T41: a stall records the loop thread's Windows state and hard page faults."""
from __future__ import annotations

import asyncio
import logging
import sys
import time

import pytest

from backend_nautilus.live import loop_stall
from backend_nautilus.live.loop_stall import LoopStallRecorder


def _record(block):
    loop = asyncio.new_event_loop()
    recorder = LoopStallRecorder(loop)

    async def session():
        recorder.start()
        await asyncio.sleep(0.3)
        block()
        await asyncio.sleep(0.4)

    try:
        loop.run_until_complete(session())
    finally:
        recorder.stop()
        loop.close()
    return recorder.stats()


def _busy_block():
    end = time.thread_time() + 1.2
    while time.thread_time() < end:
        pass


@pytest.mark.skipif(sys.platform != "win32", reason="Windows thread state query")
def test_blocking_sleep_reports_waiting_with_its_reason(caplog):
    with caplog.at_level(logging.WARNING, logger="live.loop_stall"):
        stats = _record(lambda: time.sleep(1.2))
    episode = stats["episodes"][0]
    assert episode["thread_states"].get("Waiting", 0) >= 1
    assert episode["wait_reasons"].get("UserRequest", 0) >= 1
    warning = [r for r in caplog.records if r.name == "live.loop_stall"][0]
    assert "Waiting" in warning.getMessage()
    assert "UserRequest" in warning.getMessage()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows thread state query")
def test_busy_python_thread_is_running_or_ready():
    stats = _record(_busy_block)
    episode = stats["episodes"][0]
    states = episode["thread_states"]
    assert states.get("Running", 0) + states.get("Ready", 0) >= 1
    assert episode["thread_state_query_ms"] is not None


@pytest.mark.parametrize("failure", ["missing", "failing"])
def test_missing_or_failing_api_is_unknown_and_never_raises(monkeypatch, caplog, failure):
    if failure == "missing":
        def load():
            raise OSError("ntdll unavailable")
    else:
        def load():
            def query(_tid):
                raise OSError("query failed")
            return query

    monkeypatch.setattr(loop_stall, "_load_ntdll", load)
    with caplog.at_level(logging.WARNING, logger="live.loop_stall"):
        stats = _record(lambda: time.sleep(1.2))
    episode = stats["episodes"][0]
    assert episode["thread_states"].get("unknown", 0) >= 1
    assert episode["wait_reasons"].get("unknown", 0) >= 1
    assert episode["hard_page_faults"] is None
    warning = [r for r in caplog.records if r.name == "live.loop_stall"][0]
    assert "unknown" in warning.getMessage()


def test_hard_page_faults_are_differenced_over_the_stall(monkeypatch):
    calls = []

    def load():
        def query(_tid):
            value = 100 + 7 * len(calls)
            calls.append(value)
            return {"state": "Running", "wait_reason": "Executive",
                    "hard_faults": value}
        return query

    monkeypatch.setattr(loop_stall, "_load_ntdll", load)
    stats = _record(lambda: time.sleep(1.2))
    episode = stats["episodes"][0]
    polls = sum(episode["thread_states"].values())
    assert polls >= 2
    assert episode["hard_page_faults"] == 7 * (polls - 1)
