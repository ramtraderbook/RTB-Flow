"""Opt-in token guard on MUTATING live endpoints (/start, /stop, /flatten).

Backward-compatibility contract: with `RTB_LIVE_API_TOKEN` unset, all three
mutating endpoints and every read-only GET behave EXACTLY as before (no auth,
local tool default). Setting the env var requires the caller to present the
token via `X-RTB-Live-Token` or `Authorization: Bearer <token>` before any
side effect (subprocess spawn / stop-file / flatten-file write) runs.

Runs without the Nautilus venv (FastAPI TestClient + os.environ patching
only). Skips cleanly when FastAPI is unavailable.
"""
from __future__ import annotations

import os
from unittest.mock import MagicMock, patch

import pytest

pytest.importorskip("fastapi")


def _make_test_app():
    from fastapi import FastAPI
    from backend_nautilus.api.live_routes import router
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
    """Reset the one-time unauth warning flag between tests so each test's
    assertions about it are independent."""
    import backend_nautilus.api.live_routes as mod
    mod._unauth_warning_emitted = False
    yield
    mod._unauth_warning_emitted = False


@pytest.fixture
def _no_token_env(monkeypatch):
    monkeypatch.delenv("RTB_LIVE_API_TOKEN", raising=False)


@pytest.fixture
def _token_env(monkeypatch):
    monkeypatch.setenv("RTB_LIVE_API_TOKEN", "s3cr3t-token")
    yield "s3cr3t-token"


# ── Token unset (default) — mutating endpoints work exactly as before ────────

def test_start_works_without_token_when_env_unset(client, tmp_path, _no_token_env):
    import backend_nautilus.api.live_routes as mod
    mock_proc = MagicMock()
    mock_proc.pid = 5001

    with patch.object(mod, "_get_paper_venv_python", return_value="python"), \
         patch.object(mod, "_session_is_live", return_value=False), \
         patch.object(mod, "_SESSION_LOG", tmp_path / "session.log"), \
         patch.object(mod, "_STOP_FILE", tmp_path / "stop.request"), \
         patch("subprocess.Popen", return_value=mock_proc):
        resp = client.post("/api/nautilus/live/start", json={"strategy": "momentum_long"})

    assert resp.status_code == 200
    assert resp.json()["status"] == "started"


def test_stop_works_without_token_when_env_unset(client, tmp_path, _no_token_env):
    import backend_nautilus.api.live_routes as mod
    with patch.object(mod, "_session_is_live", return_value=True), \
         patch.object(mod, "_STOP_FILE", tmp_path / "stop.request"):
        resp = client.post("/api/nautilus/live/stop")

    assert resp.status_code == 200
    assert resp.json()["status"] == "stop_requested"


def test_flatten_works_without_token_when_env_unset(client, tmp_path, _no_token_env):
    import backend_nautilus.api.live_routes as mod
    with patch.object(mod, "_session_is_live", return_value=True), \
         patch.object(mod, "_FLATTEN_FILE", tmp_path / "flatten.request"):
        resp = client.post("/api/nautilus/live/flatten")

    assert resp.status_code == 200
    assert resp.json()["status"] == "flatten_requested"


def test_readonly_endpoints_never_gated_regardless_of_token_state(client, tmp_path, _token_env):
    """Read-only GETs (state/sessions/strategies/gate-status/account-status)
    must never require the token, even when RTB_LIVE_API_TOKEN is set."""
    import backend_nautilus.api.live_routes as mod
    with patch.object(mod, "_SNAPSHOT_FILE", tmp_path / "nonexistent.json"), \
         patch.object(mod, "_SESSIONS_DIR", tmp_path / "sessions"), \
         patch.object(mod, "_STRATEGIES_DIR", tmp_path):
        for path in (
            "/api/nautilus/live/state",
            "/api/nautilus/live/sessions",
            "/api/nautilus/live/strategies",
            "/api/nautilus/live/gate-status",
            "/api/nautilus/live/account-status",
        ):
            resp = client.get(path)
            assert resp.status_code == 200, f"{path} must not require a token, got {resp.status_code}"


def test_unauth_warning_emitted_once_not_per_request(client, tmp_path, _no_token_env, caplog):
    """A one-time warning is logged on the FIRST mutating call while the token
    is unset — subsequent calls must not repeat it."""
    import logging
    import backend_nautilus.api.live_routes as mod

    with patch.object(mod, "_session_is_live", return_value=True), \
         patch.object(mod, "_STOP_FILE", tmp_path / "stop.request"), \
         caplog.at_level(logging.WARNING, logger="backend_nautilus.api.live_routes"):
        client.post("/api/nautilus/live/stop")
        client.post("/api/nautilus/live/stop")
        client.post("/api/nautilus/live/stop")

    warnings = [r for r in caplog.records if "UNAUTHENTICATED" in r.message]
    assert len(warnings) == 1, f"Expected exactly 1 one-time warning, got {len(warnings)}"


# ── Token set — correct header (both forms) allowed ──────────────────────────

def test_start_allowed_with_correct_x_rtb_live_token_header(client, tmp_path, _token_env):
    import backend_nautilus.api.live_routes as mod
    mock_proc = MagicMock()
    mock_proc.pid = 5002

    with patch.object(mod, "_get_paper_venv_python", return_value="python"), \
         patch.object(mod, "_session_is_live", return_value=False), \
         patch.object(mod, "_SESSION_LOG", tmp_path / "session.log"), \
         patch.object(mod, "_STOP_FILE", tmp_path / "stop.request"), \
         patch("subprocess.Popen", return_value=mock_proc):
        resp = client.post(
            "/api/nautilus/live/start",
            json={"strategy": "momentum_long"},
            headers={"X-RTB-Live-Token": _token_env},
        )

    assert resp.status_code == 200
    assert resp.json()["status"] == "started"


def test_start_allowed_with_correct_bearer_authorization_header(client, tmp_path, _token_env):
    import backend_nautilus.api.live_routes as mod
    mock_proc = MagicMock()
    mock_proc.pid = 5003

    with patch.object(mod, "_get_paper_venv_python", return_value="python"), \
         patch.object(mod, "_session_is_live", return_value=False), \
         patch.object(mod, "_SESSION_LOG", tmp_path / "session.log"), \
         patch.object(mod, "_STOP_FILE", tmp_path / "stop.request"), \
         patch("subprocess.Popen", return_value=mock_proc):
        resp = client.post(
            "/api/nautilus/live/start",
            json={"strategy": "momentum_long"},
            headers={"Authorization": f"Bearer {_token_env}"},
        )

    assert resp.status_code == 200
    assert resp.json()["status"] == "started"


def test_stop_allowed_with_correct_token(client, tmp_path, _token_env):
    import backend_nautilus.api.live_routes as mod
    with patch.object(mod, "_session_is_live", return_value=True), \
         patch.object(mod, "_STOP_FILE", tmp_path / "stop.request"):
        resp = client.post(
            "/api/nautilus/live/stop",
            headers={"X-RTB-Live-Token": _token_env},
        )
    assert resp.status_code == 200
    assert resp.json()["status"] == "stop_requested"


def test_flatten_allowed_with_correct_token(client, tmp_path, _token_env):
    import backend_nautilus.api.live_routes as mod
    with patch.object(mod, "_session_is_live", return_value=True), \
         patch.object(mod, "_FLATTEN_FILE", tmp_path / "flatten.request"):
        resp = client.post(
            "/api/nautilus/live/flatten",
            headers={"X-RTB-Live-Token": _token_env},
        )
    assert resp.status_code == 200
    assert resp.json()["status"] == "flatten_requested"


# ── Token set — missing header → 401, no side effect ─────────────────────────

def test_start_missing_token_401_no_subprocess_spawned(client, tmp_path, _token_env):
    import backend_nautilus.api.live_routes as mod
    with patch.object(mod, "_get_paper_venv_python", return_value="python"), \
         patch.object(mod, "_session_is_live", return_value=False), \
         patch.object(mod, "_SESSION_LOG", tmp_path / "session.log"), \
         patch.object(mod, "_STOP_FILE", tmp_path / "stop.request"), \
         patch("subprocess.Popen") as popen:
        resp = client.post("/api/nautilus/live/start", json={"strategy": "momentum_long"})

    assert resp.status_code == 401
    popen.assert_not_called()


def test_stop_missing_token_401_no_file_written(client, tmp_path, _token_env):
    import backend_nautilus.api.live_routes as mod
    stop_file = tmp_path / "stop.request"
    with patch.object(mod, "_session_is_live", return_value=True), \
         patch.object(mod, "_STOP_FILE", stop_file):
        resp = client.post("/api/nautilus/live/stop")

    assert resp.status_code == 401
    assert not stop_file.exists()


def test_flatten_missing_token_401_no_file_written(client, tmp_path, _token_env):
    import backend_nautilus.api.live_routes as mod
    flatten_file = tmp_path / "flatten.request"
    with patch.object(mod, "_session_is_live", return_value=True), \
         patch.object(mod, "_FLATTEN_FILE", flatten_file):
        resp = client.post("/api/nautilus/live/flatten")

    assert resp.status_code == 401
    assert not flatten_file.exists()


# ── Token set — wrong token → 401 ─────────────────────────────────────────────

def test_start_wrong_token_401_no_subprocess_spawned(client, tmp_path, _token_env):
    import backend_nautilus.api.live_routes as mod
    with patch.object(mod, "_get_paper_venv_python", return_value="python"), \
         patch.object(mod, "_session_is_live", return_value=False), \
         patch.object(mod, "_SESSION_LOG", tmp_path / "session.log"), \
         patch.object(mod, "_STOP_FILE", tmp_path / "stop.request"), \
         patch("subprocess.Popen") as popen:
        resp = client.post(
            "/api/nautilus/live/start",
            json={"strategy": "momentum_long"},
            headers={"X-RTB-Live-Token": "wrong-token"},
        )

    assert resp.status_code == 401
    popen.assert_not_called()


def test_stop_wrong_bearer_token_401(client, tmp_path, _token_env):
    import backend_nautilus.api.live_routes as mod
    stop_file = tmp_path / "stop.request"
    with patch.object(mod, "_session_is_live", return_value=True), \
         patch.object(mod, "_STOP_FILE", stop_file):
        resp = client.post(
            "/api/nautilus/live/stop",
            headers={"Authorization": "Bearer wrong-token"},
        )

    assert resp.status_code == 401
    assert not stop_file.exists()


# ── Auth composes with mainnet refusal — auth-first, never spawns ────────────

def test_start_mode_mainnet_still_400_when_token_correct(client, _token_env):
    """The mainnet-refusal behavior still holds when auth passes."""
    with patch("subprocess.Popen") as popen:
        resp = client.post(
            "/api/nautilus/live/start",
            json={"strategy": "momentum_long", "mode": "mainnet"},
            headers={"X-RTB-Live-Token": _token_env},
        )
    assert resp.status_code == 400
    popen.assert_not_called()


def test_start_mode_mainnet_401_before_400_when_token_missing(client, _token_env):
    """Auth-first: a missing token yields 401 even for a mode=mainnet body —
    the guard runs before the route body's mode allow-list check, so no
    subprocess is spawned and the mainnet refusal reason is never reached."""
    with patch("subprocess.Popen") as popen:
        resp = client.post(
            "/api/nautilus/live/start",
            json={"strategy": "momentum_long", "mode": "mainnet"},
        )
    assert resp.status_code == 401
    popen.assert_not_called()


# ── clear-diagnostic is a mutating endpoint — same token guard applies ───────

def test_clear_diagnostic_works_without_token_when_env_unset(client, tmp_path, _no_token_env):
    import backend_nautilus.api.live_routes as mod
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text('{"status": "reconciliation_refused"}', encoding="utf-8")

    with patch.object(mod, "_SNAPSHOT_FILE", snap_file):
        resp = client.post("/api/nautilus/live/clear-diagnostic")

    assert resp.status_code == 200
    assert resp.json() == {"status": "cleared"}


def test_clear_diagnostic_missing_token_401_no_delete(client, tmp_path, _token_env):
    import backend_nautilus.api.live_routes as mod
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text('{"status": "reconciliation_refused"}', encoding="utf-8")

    with patch.object(mod, "_SNAPSHOT_FILE", snap_file):
        resp = client.post("/api/nautilus/live/clear-diagnostic")

    assert resp.status_code == 401
    assert snap_file.exists(), "must not delete the diagnostic before auth passes"


def test_clear_diagnostic_allowed_with_correct_token(client, tmp_path, _token_env):
    import backend_nautilus.api.live_routes as mod
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text('{"status": "reconciliation_refused"}', encoding="utf-8")

    with patch.object(mod, "_SNAPSHOT_FILE", snap_file):
        resp = client.post(
            "/api/nautilus/live/clear-diagnostic",
            headers={"X-RTB-Live-Token": _token_env},
        )

    assert resp.status_code == 200
    assert resp.json() == {"status": "cleared"}
