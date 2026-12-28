"""T41: live sessions raise their own Windows process priority to ABOVE_NORMAL."""
from __future__ import annotations

import inspect
import logging
import sys

import pytest

import scripts.run_live_nautilus as runner
from backend_nautilus.live import loop_stall
from backend_nautilus.live.loop_stall import raise_live_priority

IDLE = 0x40
BELOW_NORMAL = 0x4000
NORMAL = 0x20
ABOVE_NORMAL = 0x8000
HIGH = 0x80
REALTIME = 0x100


def _fake_api(start):
    state = {"value": start}
    calls = []

    def get_priority():
        return state["value"]

    def set_priority(value):
        calls.append(value)
        state["value"] = value
        return True

    return (get_priority, set_priority), calls, state


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process priority")
def test_normal_priority_is_raised_to_above_normal_and_logged(monkeypatch, caplog):
    monkeypatch.delenv("RTB_LIVE_ABOVE_NORMAL", raising=False)
    api, calls, state = _fake_api(NORMAL)
    monkeypatch.setattr(loop_stall, "_load_priority_api", lambda: api)
    with caplog.at_level(logging.INFO, logger="live.loop_stall"):
        raise_live_priority()
    assert calls == [ABOVE_NORMAL]
    assert state["value"] == ABOVE_NORMAL
    messages = [r.getMessage() for r in caplog.records if r.name == "live.loop_stall"]
    assert len(messages) == 1
    assert "NORMAL_PRIORITY_CLASS" in messages[0]
    assert "ABOVE_NORMAL_PRIORITY_CLASS" in messages[0]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process priority")
@pytest.mark.parametrize("start", [IDLE, BELOW_NORMAL])
def test_started_below_normal_is_left_and_said(monkeypatch, caplog, start):
    monkeypatch.delenv("RTB_LIVE_ABOVE_NORMAL", raising=False)
    api, calls, state = _fake_api(start)
    monkeypatch.setattr(loop_stall, "_load_priority_api", lambda: api)
    with caplog.at_level(logging.INFO, logger="live.loop_stall"):
        raise_live_priority()
    assert calls == []
    assert state["value"] == start
    message = [r.getMessage() for r in caplog.records if r.name == "live.loop_stall"][0]
    assert "left unchanged" in message
    assert "IDLE_PRIORITY_CLASS" in message or "BELOW_NORMAL_PRIORITY_CLASS" in message


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process priority")
@pytest.mark.parametrize("start", [HIGH, REALTIME])
def test_high_or_realtime_is_never_set_or_demoted(monkeypatch, caplog, start):
    monkeypatch.delenv("RTB_LIVE_ABOVE_NORMAL", raising=False)
    api, calls, state = _fake_api(start)
    monkeypatch.setattr(loop_stall, "_load_priority_api", lambda: api)
    with caplog.at_level(logging.INFO, logger="live.loop_stall"):
        raise_live_priority()
    assert calls == []
    assert state["value"] == start


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process priority")
@pytest.mark.parametrize("value", ["0", "off", "false"])
def test_environment_variable_switches_it_off(monkeypatch, caplog, value):
    monkeypatch.setenv("RTB_LIVE_ABOVE_NORMAL", value)
    api, calls, state = _fake_api(NORMAL)
    monkeypatch.setattr(loop_stall, "_load_priority_api", lambda: api)
    with caplog.at_level(logging.INFO, logger="live.loop_stall"):
        raise_live_priority()
    assert calls == []
    assert state["value"] == NORMAL
    message = [r.getMessage() for r in caplog.records if r.name == "live.loop_stall"][0]
    assert "NORMAL_PRIORITY_CLASS" in message and "RTB_LIVE_ABOVE_NORMAL" in message


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process priority")
def test_priority_api_failure_is_best_effort(monkeypatch, caplog):
    monkeypatch.delenv("RTB_LIVE_ABOVE_NORMAL", raising=False)
    state = {"value": NORMAL}

    def get_priority():
        return state["value"]

    def set_priority(_value):
        raise OSError("denied")

    monkeypatch.setattr(loop_stall, "_load_priority_api",
                        lambda: (get_priority, set_priority))
    with caplog.at_level(logging.INFO, logger="live.loop_stall"):
        raise_live_priority()
    assert state["value"] == NORMAL
    assert [r for r in caplog.records if r.name == "live.loop_stall"]


def test_the_live_runner_calls_it_once_before_node_run():
    source = inspect.getsource(runner.main)
    assert source.count("raise_live_priority()") == 1
    assert source.index("raise_live_priority()") < source.index("\n        node.run()")
