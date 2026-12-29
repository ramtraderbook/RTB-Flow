"""T41: a stall line says how busy the machine was during the stall."""
from __future__ import annotations

import asyncio
import logging
import sys
import time

import pytest

from backend_nautilus.live import loop_stall
from backend_nautilus.live.loop_stall import LoopStallRecorder


def test_stall_episode_and_warning_report_machine_cpu(monkeypatch, caplog):
    def fake_system_times():
        t = time.monotonic()
        return int(t * 250), int(t * 1000)  # 25 % idle, 75 % busy at all times

    monkeypatch.setattr(loop_stall, "_system_times_reader", lambda: fake_system_times)
    loop = asyncio.new_event_loop()
    recorder = LoopStallRecorder(loop)

    async def session():
        recorder.start()
        await asyncio.sleep(0.4)
        time.sleep(1.2)
        await asyncio.sleep(0.5)

    with caplog.at_level(logging.WARNING, logger="live.loop_stall"):
        try:
            loop.run_until_complete(session())
        finally:
            recorder.stop()
            loop.close()
    episode = recorder.stats()["episodes"][0]
    assert episode["machine_cpu_pct"] == pytest.approx(75.0, abs=1.0)
    warnings = [r for r in caplog.records if r.name == "live.loop_stall"]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    expected_cpu = f"{episode['machine_cpu_pct']:.1f}%"
    assert "machine CPU" in message and expected_cpu in message


@pytest.mark.skipif(sys.platform != "win32", reason="GetSystemTimes is Windows only")
def test_windows_system_times_reader_advances():
    reader = loop_stall._system_times_reader()
    first = reader()
    assert first is not None and first[1] >= first[0]
    time.sleep(0.05)
    second = reader()
    assert second is not None and second[1] > first[1]
