"""Tests for /recorder/depth-l2-raw/{start,stop} route honesty — PR4 (D1, D2).

Scenario -> task mapping:
  test_stop_already_stopped_returns_409       -> D1 (idempotent path unchanged)
  test_stop_stop_failed_state_is_retriable    -> D1 (retriable, NOT blanket 409)
  test_stop_success_returns_stopped_body      -> D1 (control: happy path unchanged)
  test_start_already_running_returns_409      -> D2 (idempotent "already active")
  test_start_writer_lock_busy_is_not_409      -> D2 (no false "already active" success)

Uses a minimal FastAPI app with only the router mounted, and a fake
`_app_state` whose `depth_l2_raw_recorder` is a MagicMock/AsyncMock double —
no real DepthL2RawRecorder instance, no disk I/O.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import backend.api.routes as routes_mod
from backend.api.routes import router


@pytest.fixture()
def app():
    _app = FastAPI()
    _app.include_router(router)
    return _app


@pytest.fixture()
def client(app):
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture(autouse=True)
def reset_app_state():
    yield
    routes_mod.set_app_state(None)


def _set_fake_state(recorder) -> None:
    routes_mod.set_app_state(SimpleNamespace(depth_l2_raw_recorder=recorder, symbol="btcusdt"))


# ── D1: stop endpoint honesty ────────────────────────────────────────────────

def test_stop_already_stopped_returns_409(client):
    """True idempotent case: not running, no prior failure -> 409, stop() not called."""
    recorder = MagicMock()
    recorder._running = False
    recorder._stop_failure = None
    recorder.stop = AsyncMock()
    _set_fake_state(recorder)

    resp = client.post("/api/recorder/depth-l2-raw/stop")

    assert resp.status_code == 409
    recorder.stop.assert_not_called()


def test_stop_stop_failed_state_is_retriable(client):
    """Recorder is not running but has a dangling stop_failure (dirty buffer).

    A blanket 409 here would BLOCK a legitimate retry — the API must let the
    retry through to l2.stop() and surface a retriable failure status, not
    409 "recorder no está activo".
    """
    recorder = MagicMock()
    recorder._running = False
    recorder._stop_failure = {"status": "stop_failed", "reason": "final_flush_failed"}
    recorder.stop = AsyncMock(return_value={
        "status": "stop_failed",
        "reason": "final_flush_failed",
        "dirty_buffer": True,
        "pending_diff_count": 3,
    })
    _set_fake_state(recorder)

    resp = client.post("/api/recorder/depth-l2-raw/stop")

    recorder.stop.assert_awaited_once()
    assert resp.status_code != 409
    assert resp.status_code == 500
    body = resp.json()
    assert body["detail"]["status"] == "stop_failed"
    assert body["detail"]["dirty_buffer"] is True


def test_stop_success_returns_stopped_body(client):
    """Control: happy path (running -> stop() succeeds) is unchanged."""
    recorder = MagicMock()
    recorder._running = True
    recorder._stop_failure = None
    recorder.stop = AsyncMock(return_value={"status": "stopped", "session_diffs": 10})
    _set_fake_state(recorder)

    resp = client.post("/api/recorder/depth-l2-raw/stop")

    assert resp.status_code == 200
    assert resp.json()["status"] == "stopped"


# ── D2: start endpoint honesty ───────────────────────────────────────────────

def test_start_already_running_returns_409(client):
    """True idempotent case: already running -> 409, start() not called."""
    recorder = MagicMock()
    recorder._running = True
    recorder._recording_since = None
    recorder.start = AsyncMock()
    _set_fake_state(recorder)

    resp = client.post("/api/recorder/depth-l2-raw/start")

    assert resp.status_code == 409
    recorder.start.assert_not_called()


def test_start_lost_concurrent_race_returns_409_not_500(client):
    """W5 (JD round 2, espejo del test HF): el perdedor de un doble-POST
    concurrente recibe False de start() mientras el recorder SÍ está
    grabando — es 'ya activo' (409), no una falla de adquisición (500)."""
    recorder = MagicMock()
    recorder._running = False
    recorder._recording_since = None

    async def losing_start():
        recorder._running = True  # el otro request ganó durante el await
        return False

    recorder.start = AsyncMock(side_effect=losing_start)
    _set_fake_state(recorder)

    resp = client.post("/api/recorder/depth-l2-raw/start")

    assert resp.status_code == 409


def test_start_writer_lock_busy_is_not_409(client):
    """Writer-lock-busy (real failure, l2.start() returns False) must NOT
    reuse the "already active" 409 — a caller (e.g. the supervisor) that
    treats 409 as benign success would falsely believe recording started.
    """
    recorder = MagicMock()
    recorder._running = False
    recorder.start = AsyncMock(return_value=False)
    _set_fake_state(recorder)

    resp = client.post("/api/recorder/depth-l2-raw/start")

    recorder.start.assert_awaited_once()
    assert resp.status_code != 409
    assert resp.status_code == 500
