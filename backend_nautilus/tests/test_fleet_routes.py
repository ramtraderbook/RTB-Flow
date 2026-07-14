"""Tests for backend_nautilus/api/fleet_routes.py (Paso 11 fleet control MVP).

Design: docs/MULTIBOT_FLEET_DASHBOARD_DESIGN.md.

Runs without the Nautilus venv (FastAPI TestClient + patched module paths
only — no real supervisor process, no real subprocess). Skips cleanly when
FastAPI is unavailable, same pattern as test_live_routes_api_token_guard.py.
"""
from __future__ import annotations

import json
import time
from unittest.mock import patch

import pytest

pytest.importorskip("fastapi")


def _make_test_app():
    from fastapi import FastAPI
    from backend_nautilus.api.fleet_routes import router
    app = FastAPI()
    app.include_router(router)
    return app


@pytest.fixture
def client():
    from fastapi.testclient import TestClient
    app = _make_test_app()
    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=True)
def _reset_warning_flag():
    """Reset live_routes' one-time unauth warning flag between tests —
    fleet_routes reuses require_live_api_token from live_routes."""
    import backend_nautilus.api.live_routes as live_mod
    live_mod._unauth_warning_emitted = False
    yield
    live_mod._unauth_warning_emitted = False


@pytest.fixture
def _no_token_env(monkeypatch):
    monkeypatch.delenv("RTB_LIVE_API_TOKEN", raising=False)


@pytest.fixture
def _token_env(monkeypatch):
    monkeypatch.setenv("RTB_LIVE_API_TOKEN", "s3cr3t-token")
    yield "s3cr3t-token"


def _write_fleet_state(path, nodes, heartbeat_ts=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "supervisor_pid": 12345,
        "heartbeat_ts": heartbeat_ts if heartbeat_ts is not None else time.time(),
        "nodes": nodes,
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


def _node_entry(session_id, state="RUNNING", **overrides):
    entry = {
        "name": session_id,
        "strategy": "momentum_long",
        "session_id": session_id,
        "state": state,
        "restarts_in_window": 0,
        "backoff_index": 0,
        "restart_due_at": None,
        "last_exit_code": None,
    }
    entry.update(overrides)
    return entry


# ── GET /state ─────────────────────────────────────────────────────────────────

def test_get_state_offline_when_file_absent(client, tmp_path, _no_token_env):
    import backend_nautilus.api.fleet_routes as mod
    with patch.object(mod, "_FLEET_STATE_FILE", tmp_path / "nonexistent.json"):
        resp = client.get("/api/nautilus/fleet/state")
    assert resp.status_code == 200
    assert resp.json()["status"] == "offline"


def test_get_state_offline_when_heartbeat_stale(client, tmp_path, _no_token_env):
    import backend_nautilus.api.fleet_routes as mod
    state_file = tmp_path / "fleet_state.json"
    _write_fleet_state(state_file, [_node_entry("sid_a")], heartbeat_ts=1.0)  # ancient
    with patch.object(mod, "_FLEET_STATE_FILE", state_file):
        resp = client.get("/api/nautilus/fleet/state")
    assert resp.status_code == 200
    assert resp.json()["status"] == "offline"


def test_get_state_fresh_returns_payload(client, tmp_path, _no_token_env):
    import backend_nautilus.api.fleet_routes as mod
    state_file = tmp_path / "fleet_state.json"
    _write_fleet_state(state_file, [_node_entry("sid_a")])
    with patch.object(mod, "_FLEET_STATE_FILE", state_file):
        resp = client.get("/api/nautilus/fleet/state")
    data = resp.json()
    assert data["supervisor_pid"] == 12345
    assert data["nodes"][0]["session_id"] == "sid_a"


def test_get_nodes_lists_declared_nodes(client, tmp_path, _no_token_env):
    import backend_nautilus.api.fleet_routes as mod
    state_file = tmp_path / "fleet_state.json"
    _write_fleet_state(state_file, [_node_entry("sid_a"), _node_entry("sid_b", state="HALTED")])
    with patch.object(mod, "_FLEET_STATE_FILE", state_file):
        resp = client.get("/api/nautilus/fleet/nodes")
    ids = {n["session_id"] for n in resp.json()["nodes"]}
    assert ids == {"sid_a", "sid_b"}


def test_get_nodes_empty_when_offline(client, tmp_path, _no_token_env):
    import backend_nautilus.api.fleet_routes as mod
    with patch.object(mod, "_FLEET_STATE_FILE", tmp_path / "nonexistent.json"):
        resp = client.get("/api/nautilus/fleet/nodes")
    assert resp.json() == {"nodes": []}


# ── POST /start ──────────────────────────────────────────────────────────────

def test_start_404_when_not_declared(client, tmp_path, _no_token_env):
    import backend_nautilus.api.fleet_routes as mod
    state_file = tmp_path / "fleet_state.json"
    sessions_dir = tmp_path / "sessions"
    _write_fleet_state(state_file, [_node_entry("sid_a", state="STOPPED")])
    with patch.object(mod, "_FLEET_STATE_FILE", state_file), \
         patch.object(mod, "_SESSIONS_DIR", sessions_dir):
        resp = client.post("/api/nautilus/fleet/nodes/sid_unknown/start")
    assert resp.status_code == 404


def test_start_503_when_supervisor_offline(client, tmp_path, _no_token_env):
    import backend_nautilus.api.fleet_routes as mod
    sessions_dir = tmp_path / "sessions"
    with patch.object(mod, "_FLEET_STATE_FILE", tmp_path / "nonexistent.json"), \
         patch.object(mod, "_SESSIONS_DIR", sessions_dir):
        resp = client.post("/api/nautilus/fleet/nodes/sid_a/start")
    assert resp.status_code == 503


def test_start_writes_start_request_and_clears_stale_stop(client, tmp_path, _no_token_env):
    import backend_nautilus.api.fleet_routes as mod
    state_file = tmp_path / "fleet_state.json"
    sessions_dir = tmp_path / "sessions"
    _write_fleet_state(state_file, [_node_entry("sid_a", state="STOPPED")])
    session_dir = sessions_dir / "sid_a"
    session_dir.mkdir(parents=True)
    stale_stop = session_dir / "stop.request"
    stale_stop.write_text("stop", encoding="utf-8")

    with patch.object(mod, "_FLEET_STATE_FILE", state_file), \
         patch.object(mod, "_SESSIONS_DIR", sessions_dir):
        resp = client.post("/api/nautilus/fleet/nodes/sid_a/start")

    assert resp.status_code == 200
    assert resp.json() == {"status": "start_requested", "session_id": "sid_a"}
    assert not stale_stop.exists(), "stale stop.request must be cleared before start"
    assert (session_dir / "start.request").exists()


def test_start_503_when_stale_stop_unlink_fails(client, tmp_path, _no_token_env, monkeypatch):
    """WARNING regression: if a coexisting stop.request cannot be cleared, the
    endpoint must fail loudly (503) and NOT write start.request — otherwise it
    would report a misleading 'start_requested' while the supervisor's stop-wins
    precedence silently discards the start."""
    import pathlib
    import backend_nautilus.api.fleet_routes as mod
    state_file = tmp_path / "fleet_state.json"
    sessions_dir = tmp_path / "sessions"
    _write_fleet_state(state_file, [_node_entry("sid_a", state="STOPPED")])
    session_dir = sessions_dir / "sid_a"
    session_dir.mkdir(parents=True)
    (session_dir / "stop.request").write_text("stop", encoding="utf-8")

    _orig_unlink = pathlib.Path.unlink

    def _boom_on_stop(self, *a, **k):
        if self.name == "stop.request":
            raise OSError("simulated stop.request unlink failure")
        return _orig_unlink(self, *a, **k)

    monkeypatch.setattr(pathlib.Path, "unlink", _boom_on_stop)

    with patch.object(mod, "_FLEET_STATE_FILE", state_file), \
         patch.object(mod, "_SESSIONS_DIR", sessions_dir):
        resp = client.post("/api/nautilus/fleet/nodes/sid_a/start")

    assert resp.status_code == 503
    assert not (session_dir / "start.request").exists(), (
        "start.request must NOT be written when the stale stop cannot be cleared"
    )


def test_start_409_when_node_not_terminal(client, tmp_path, _no_token_env):
    """CRITICAL regression: a start.request must never be written against a
    non-terminal node — that would deposit an orphan request a LATER
    crash-ceiling HALT could auto-consume with no fresh operator intent
    (time-bomb). This is the API-side half of the defense-in-depth fix."""
    import backend_nautilus.api.fleet_routes as mod
    state_file = tmp_path / "fleet_state.json"
    sessions_dir = tmp_path / "sessions"
    _write_fleet_state(state_file, [_node_entry("sid_a", state="RUNNING")])
    session_dir = sessions_dir / "sid_a"
    session_dir.mkdir(parents=True)

    with patch.object(mod, "_FLEET_STATE_FILE", state_file), \
         patch.object(mod, "_SESSIONS_DIR", sessions_dir):
        resp = client.post("/api/nautilus/fleet/nodes/sid_a/start")

    assert resp.status_code == 409
    assert not (session_dir / "start.request").exists(), (
        "start.request must NOT be written when the node is not terminal"
    )


@pytest.mark.parametrize("state", ["STARTING", "RESTARTING", "STOPPING"])
def test_start_409_for_every_non_terminal_state(client, tmp_path, _no_token_env, state):
    import backend_nautilus.api.fleet_routes as mod
    state_file = tmp_path / "fleet_state.json"
    sessions_dir = tmp_path / "sessions"
    _write_fleet_state(state_file, [_node_entry("sid_a", state=state)])
    session_dir = sessions_dir / "sid_a"
    session_dir.mkdir(parents=True)

    with patch.object(mod, "_FLEET_STATE_FILE", state_file), \
         patch.object(mod, "_SESSIONS_DIR", sessions_dir):
        resp = client.post("/api/nautilus/fleet/nodes/sid_a/start")

    assert resp.status_code == 409
    assert not (session_dir / "start.request").exists()


def test_start_invalid_session_id_400(client, tmp_path, _no_token_env):
    import backend_nautilus.api.fleet_routes as mod
    with patch.object(mod, "_SESSIONS_DIR", tmp_path / "sessions"):
        resp = client.post("/api/nautilus/fleet/nodes/..%2Fescape/start")
    assert resp.status_code in (400, 404)  # regex/containment reject before any file touch


# ── POST /stop ───────────────────────────────────────────────────────────────

def test_stop_not_running_when_dir_absent(client, tmp_path, _no_token_env):
    import backend_nautilus.api.fleet_routes as mod
    with patch.object(mod, "_SESSIONS_DIR", tmp_path / "sessions"):
        resp = client.post("/api/nautilus/fleet/nodes/sid_ghost/stop")
    assert resp.status_code == 200
    assert resp.json()["status"] == "not_running"


def test_stop_writes_stop_request(client, tmp_path, _no_token_env):
    import backend_nautilus.api.fleet_routes as mod
    sessions_dir = tmp_path / "sessions"
    (sessions_dir / "sid_a").mkdir(parents=True)

    with patch.object(mod, "_SESSIONS_DIR", sessions_dir):
        resp = client.post("/api/nautilus/fleet/nodes/sid_a/stop")

    assert resp.status_code == 200
    assert resp.json() == {"status": "stop_requested", "session_id": "sid_a"}
    assert (sessions_dir / "sid_a" / "stop.request").exists()


def test_stop_invalid_session_id_400(client, tmp_path, _no_token_env):
    import backend_nautilus.api.fleet_routes as mod
    with patch.object(mod, "_SESSIONS_DIR", tmp_path / "sessions"):
        resp = client.post("/api/nautilus/fleet/nodes/..escape/stop")
    assert resp.status_code == 400


# ── POST /restart ────────────────────────────────────────────────────────────

def test_restart_equivalent_to_start_when_already_stopped(client, tmp_path, _no_token_env):
    import backend_nautilus.api.fleet_routes as mod
    state_file = tmp_path / "fleet_state.json"
    sessions_dir = tmp_path / "sessions"
    _write_fleet_state(state_file, [_node_entry("sid_a", state="STOPPED")])
    (sessions_dir / "sid_a").mkdir(parents=True)

    with patch.object(mod, "_FLEET_STATE_FILE", state_file), \
         patch.object(mod, "_SESSIONS_DIR", sessions_dir):
        resp = client.post("/api/nautilus/fleet/nodes/sid_a/restart")

    assert resp.status_code == 200
    assert resp.json()["status"] == "start_requested"
    assert (sessions_dir / "sid_a" / "start.request").exists()


def test_restart_running_node_times_out_without_writing_start(client, tmp_path, _no_token_env, monkeypatch):
    import backend_nautilus.api.fleet_routes as mod
    state_file = tmp_path / "fleet_state.json"
    sessions_dir = tmp_path / "sessions"
    _write_fleet_state(state_file, [_node_entry("sid_a", state="RUNNING")])
    (sessions_dir / "sid_a").mkdir(parents=True)

    # Speed up the bounded poll for the test.
    monkeypatch.setattr(mod, "_RESTART_POLL_TIMEOUT_S", 0.05)
    monkeypatch.setattr(mod, "_RESTART_POLL_INTERVAL_S", 0.01)

    with patch.object(mod, "_FLEET_STATE_FILE", state_file), \
         patch.object(mod, "_SESSIONS_DIR", sessions_dir):
        resp = client.post("/api/nautilus/fleet/nodes/sid_a/restart")

    assert resp.status_code == 202
    assert resp.json()["status"] == "stop_requested"
    assert not (sessions_dir / "sid_a" / "start.request").exists()
    assert (sessions_dir / "sid_a" / "stop.request").exists()


def test_restart_running_node_succeeds_once_state_flips_to_stopped(client, tmp_path, _no_token_env, monkeypatch):
    import backend_nautilus.api.fleet_routes as mod
    state_file = tmp_path / "fleet_state.json"
    sessions_dir = tmp_path / "sessions"
    _write_fleet_state(state_file, [_node_entry("sid_a", state="RUNNING")])
    (sessions_dir / "sid_a").mkdir(parents=True)

    monkeypatch.setattr(mod, "_RESTART_POLL_TIMEOUT_S", 2.0)
    monkeypatch.setattr(mod, "_RESTART_POLL_INTERVAL_S", 0.01)

    calls = {"n": 0}
    real_find = mod._find_declared_node

    def flipping_find(state, session_id):
        # First couple polls report RUNNING, then flip to STOPPED.
        calls["n"] += 1
        node = real_find(state, session_id)
        if node is not None and calls["n"] >= 3:
            node = dict(node, state="STOPPED")
        return node

    with patch.object(mod, "_FLEET_STATE_FILE", state_file), \
         patch.object(mod, "_SESSIONS_DIR", sessions_dir), \
         patch.object(mod, "_find_declared_node", side_effect=flipping_find):
        resp = client.post("/api/nautilus/fleet/nodes/sid_a/restart")

    assert resp.status_code == 200
    assert resp.json()["status"] == "start_requested"
    assert resp.json()["restarted"] is True
    assert (sessions_dir / "sid_a" / "start.request").exists()


# ── Auth guard: reuses live_routes' require_live_api_token ───────────────────

def test_start_missing_token_401_no_file_written(client, tmp_path, _token_env):
    import backend_nautilus.api.fleet_routes as mod
    state_file = tmp_path / "fleet_state.json"
    sessions_dir = tmp_path / "sessions"
    _write_fleet_state(state_file, [_node_entry("sid_a", state="STOPPED")])
    (sessions_dir / "sid_a").mkdir(parents=True)

    with patch.object(mod, "_FLEET_STATE_FILE", state_file), \
         patch.object(mod, "_SESSIONS_DIR", sessions_dir):
        resp = client.post("/api/nautilus/fleet/nodes/sid_a/start")

    assert resp.status_code == 401
    assert not (sessions_dir / "sid_a" / "start.request").exists()


def test_stop_missing_token_401_no_file_written(client, tmp_path, _token_env):
    import backend_nautilus.api.fleet_routes as mod
    sessions_dir = tmp_path / "sessions"
    (sessions_dir / "sid_a").mkdir(parents=True)

    with patch.object(mod, "_SESSIONS_DIR", sessions_dir):
        resp = client.post("/api/nautilus/fleet/nodes/sid_a/stop")

    assert resp.status_code == 401
    assert not (sessions_dir / "sid_a" / "stop.request").exists()


def test_start_allowed_with_correct_token(client, tmp_path, _token_env):
    import backend_nautilus.api.fleet_routes as mod
    state_file = tmp_path / "fleet_state.json"
    sessions_dir = tmp_path / "sessions"
    _write_fleet_state(state_file, [_node_entry("sid_a", state="STOPPED")])
    (sessions_dir / "sid_a").mkdir(parents=True)

    with patch.object(mod, "_FLEET_STATE_FILE", state_file), \
         patch.object(mod, "_SESSIONS_DIR", sessions_dir):
        resp = client.post(
            "/api/nautilus/fleet/nodes/sid_a/start",
            headers={"X-RTB-Live-Token": _token_env},
        )

    assert resp.status_code == 200
    assert (sessions_dir / "sid_a" / "start.request").exists()


def test_get_state_never_requires_token(client, tmp_path, _token_env):
    import backend_nautilus.api.fleet_routes as mod
    with patch.object(mod, "_FLEET_STATE_FILE", tmp_path / "nonexistent.json"):
        resp = client.get("/api/nautilus/fleet/state")
    assert resp.status_code == 200


# ── Auth guard: reuses live_routes' require_mainnet_token (fail-closed) ──────

def test_stop_mainnet_session_requires_token_even_when_live_token_unset(client, tmp_path, _no_token_env):
    """A mainnet-mode session's snapshot must fail-closed-require the token
    for stop/start/restart even when RTB_LIVE_API_TOKEN is otherwise unset
    for require_live_api_token — require_mainnet_token still demands it."""
    import backend_nautilus.api.fleet_routes as mod
    import backend_nautilus.api.live_routes as live_mod

    sessions_dir = tmp_path / "sessions"
    session_dir = sessions_dir / "sid_mainnet"
    session_dir.mkdir(parents=True)
    (session_dir / "snapshot.json").write_text(
        json.dumps({"status": "running", "mode": "mainnet", "heartbeat_ts": time.time() * 1000}),
        encoding="utf-8",
    )

    with patch.object(mod, "_SESSIONS_DIR", sessions_dir), \
         patch.object(live_mod, "_SESSIONS_DIR", sessions_dir):
        resp = client.post("/api/nautilus/fleet/nodes/sid_mainnet/stop")

    assert resp.status_code == 403


def test_stop_mainnet_session_allowed_with_token(client, tmp_path, monkeypatch):
    import backend_nautilus.api.fleet_routes as mod
    import backend_nautilus.api.live_routes as live_mod

    monkeypatch.setenv("RTB_LIVE_API_TOKEN", "mainnet-tok")

    sessions_dir = tmp_path / "sessions"
    session_dir = sessions_dir / "sid_mainnet"
    session_dir.mkdir(parents=True)
    (session_dir / "snapshot.json").write_text(
        json.dumps({"status": "running", "mode": "mainnet", "heartbeat_ts": time.time() * 1000}),
        encoding="utf-8",
    )

    with patch.object(mod, "_SESSIONS_DIR", sessions_dir), \
         patch.object(live_mod, "_SESSIONS_DIR", sessions_dir):
        resp = client.post(
            "/api/nautilus/fleet/nodes/sid_mainnet/stop",
            headers={"X-RTB-Live-Token": "mainnet-tok"},
        )

    assert resp.status_code == 200
    assert (session_dir / "stop.request").exists()
