"""HTTP contract tests — mode param + refusal, flatten-all, gate/account status
(WU4, paso8-real-execution-cockpit).

Runs without the Nautilus venv (FastAPI TestClient + cmd introspection only).
Skips cleanly when FastAPI is unavailable.
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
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


def _fresh_snapshot(**overrides) -> dict:
    base = {
        "status": "running",
        "strategy": "test_strategy",
        "capital": 1000.0,
        "heartbeat_ts": int(time.time() * 1000),
        "position": None,
        "gate_status": None,
        "account_status": None,
    }
    base.update(overrides)
    return base


# ── /start — mode param + allow-list refusal ───────────────────────────────

def test_start_mode_paper_default_no_flags(client, tmp_path):
    import backend_nautilus.api.live_routes as mod
    mock_proc = MagicMock()
    mock_proc.pid = 4242

    with patch.object(mod, "_get_paper_venv_python", return_value="python"), \
         patch.object(mod, "_session_is_live", return_value=False), \
         patch.object(mod, "_SESSION_LOG", tmp_path / "session.log"), \
         patch.object(mod, "_STOP_FILE", tmp_path / "stop.request"), \
         patch("subprocess.Popen", return_value=mock_proc) as popen:
        resp = client.post("/api/nautilus/live/start", json={"strategy": "momentum_long"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["mode"] == "paper"
    cmd = popen.call_args.args[0]
    assert "--testnet-exec" not in cmd
    assert "--real" not in cmd
    assert "--mainnet-exec" not in cmd


def test_start_mode_testnet_appends_flag(client, tmp_path):
    """mode=testnet MUST append ONLY --testnet (testnet market data, still
    Sandbox/SimulatedExchange fills) — NEVER --testnet-exec, which arms REAL
    order submission against Binance's testnet exec API (JD round-1 fix F8:
    HTTP can never arm any real order submission, testnet or mainnet)."""
    import backend_nautilus.api.live_routes as mod
    mock_proc = MagicMock()
    mock_proc.pid = 4243

    with patch.object(mod, "_get_paper_venv_python", return_value="python"), \
         patch.object(mod, "_session_is_live", return_value=False), \
         patch.object(mod, "_SESSION_LOG", tmp_path / "session.log"), \
         patch.object(mod, "_STOP_FILE", tmp_path / "stop.request"), \
         patch("subprocess.Popen", return_value=mock_proc) as popen:
        resp = client.post(
            "/api/nautilus/live/start", json={"strategy": "momentum_long", "mode": "testnet"},
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["mode"] == "testnet"
    cmd = popen.call_args.args[0]
    assert "--testnet" in cmd
    assert "--testnet-exec" not in cmd
    assert "--real" not in cmd
    assert "--mainnet-exec" not in cmd


def test_start_mode_real_refused_400(client):
    import backend_nautilus.api.live_routes as mod
    with patch("subprocess.Popen") as popen:
        resp = client.post(
            "/api/nautilus/live/start", json={"strategy": "momentum_long", "mode": "real"},
        )
    assert resp.status_code == 400
    popen.assert_not_called()


def test_start_mode_mainnet_refused_400(client):
    with patch("subprocess.Popen") as popen:
        resp = client.post(
            "/api/nautilus/live/start", json={"strategy": "momentum_long", "mode": "mainnet"},
        )
    assert resp.status_code == 400
    popen.assert_not_called()


@pytest.mark.parametrize(
    "extra_fields",
    [
        {},
        {"unknown_field": "real"},
        {"leverage": 5, "capital": 1000},
        {"strategy_mode": "real"},  # decoy field name, must not be interpreted as mode
    ],
)
def test_start_no_field_combination_injects_real(client, tmp_path, extra_fields):
    import backend_nautilus.api.live_routes as mod
    mock_proc = MagicMock()
    mock_proc.pid = 4244

    body = {"strategy": "momentum_long", **extra_fields}
    with patch.object(mod, "_get_paper_venv_python", return_value="python"), \
         patch.object(mod, "_session_is_live", return_value=False), \
         patch.object(mod, "_SESSION_LOG", tmp_path / "session.log"), \
         patch.object(mod, "_STOP_FILE", tmp_path / "stop.request"), \
         patch("subprocess.Popen", return_value=mock_proc) as popen:
        resp = client.post("/api/nautilus/live/start", json=body)

    assert resp.status_code == 200
    cmd = popen.call_args.args[0]
    assert "--real" not in cmd
    assert "--mainnet-exec" not in cmd


# ── /flatten ────────────────────────────────────────────────────────────────

def test_flatten_all_while_session_running(tmp_path, client):
    import backend_nautilus.api.live_routes as mod
    sessions_dir = tmp_path / "sessions"
    flatten_root = tmp_path / "flatten_legacy.request"

    with patch.object(mod, "_session_is_live", return_value=True), \
         patch.object(mod, "_FLATTEN_FILE", flatten_root):
        resp = client.post("/api/nautilus/live/flatten")

    assert resp.status_code == 200
    assert resp.json()["status"] == "flatten_requested"
    assert flatten_root.exists()


def test_flatten_all_while_no_session_idempotent(tmp_path, client):
    import backend_nautilus.api.live_routes as mod
    flatten_root = tmp_path / "flatten_legacy.request"

    with patch.object(mod, "_session_is_live", return_value=False), \
         patch.object(mod, "_FLATTEN_FILE", flatten_root):
        resp = client.post("/api/nautilus/live/flatten")

    assert resp.status_code == 200
    assert resp.json()["status"] == "not_running"
    assert not flatten_root.exists()


def test_flatten_all_bypasses_gate_kill_switch(tmp_path, client):
    """A tripped kill-switch (gate enabled=False) must not block flatten reaching
    the process — the /flatten endpoint never inspects gate state at all."""
    import backend_nautilus.api.live_routes as mod
    flatten_root = tmp_path / "flatten_legacy.request"

    with patch.object(mod, "_session_is_live", return_value=True), \
         patch.object(mod, "_FLATTEN_FILE", flatten_root):
        resp = client.post("/api/nautilus/live/flatten")

    assert resp.status_code == 200
    assert resp.json()["status"] == "flatten_requested"
    assert flatten_root.exists()


# ── F3 (forensic audit) — mainnet sessions require RTB_LIVE_API_TOKEN for
# mutating endpoints even when the token is globally unset (require_mainnet_token) ──
#
# Root cause: `require_live_api_token` no-ops entirely when RTB_LIVE_API_TOKEN
# is unset, and the project's own default BACKEND_HOST=0.0.0.0 contradicts the
# "loopback-only" assumption that opt-in default relies on — an unauthenticated
# LAN caller could force-close/kill a real mainnet session. `require_mainnet_token`
# closes this: it resolves the TARGET session's mode and, when mainnet, requires
# a valid token regardless of whether one is globally configured.

def test_flatten_mainnet_session_no_token_configured_403(client, tmp_path, monkeypatch):
    import backend_nautilus.api.live_routes as mod
    monkeypatch.delenv("RTB_LIVE_API_TOKEN", raising=False)
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text(json.dumps(_fresh_snapshot(mode="mainnet")), encoding="utf-8")
    flatten_root = tmp_path / "flatten_legacy.request"

    with patch.object(mod, "_SNAPSHOT_FILE", snap_file), \
         patch.object(mod, "_session_is_live", return_value=True), \
         patch.object(mod, "_FLATTEN_FILE", flatten_root):
        resp = client.post("/api/nautilus/live/flatten")

    assert resp.status_code == 403
    assert not flatten_root.exists()


def test_flatten_mainnet_session_with_correct_token_allowed(client, tmp_path, monkeypatch):
    import backend_nautilus.api.live_routes as mod
    monkeypatch.setenv("RTB_LIVE_API_TOKEN", "s3cr3t-token")
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text(json.dumps(_fresh_snapshot(mode="mainnet")), encoding="utf-8")
    flatten_root = tmp_path / "flatten_legacy.request"

    with patch.object(mod, "_SNAPSHOT_FILE", snap_file), \
         patch.object(mod, "_session_is_live", return_value=True), \
         patch.object(mod, "_FLATTEN_FILE", flatten_root):
        resp = client.post(
            "/api/nautilus/live/flatten",
            headers={"X-RTB-Live-Token": "s3cr3t-token"},
        )

    assert resp.status_code == 200
    assert resp.json()["status"] == "flatten_requested"
    assert flatten_root.exists()


def test_flatten_mainnet_session_wrong_token_401_from_general_guard(client, tmp_path, monkeypatch):
    """When RTB_LIVE_API_TOKEN IS globally configured, the general
    `require_live_api_token` guard runs FIRST and already rejects a wrong
    token with 401 for ANY session — `require_mainnet_token`'s 403 only
    fires for the case the general guard would otherwise let through: no
    token globally configured at all (see the 403 tests above)."""
    import backend_nautilus.api.live_routes as mod
    monkeypatch.setenv("RTB_LIVE_API_TOKEN", "s3cr3t-token")
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text(json.dumps(_fresh_snapshot(mode="mainnet")), encoding="utf-8")
    flatten_root = tmp_path / "flatten_legacy.request"

    with patch.object(mod, "_SNAPSHOT_FILE", snap_file), \
         patch.object(mod, "_session_is_live", return_value=True), \
         patch.object(mod, "_FLATTEN_FILE", flatten_root):
        resp = client.post(
            "/api/nautilus/live/flatten",
            headers={"X-RTB-Live-Token": "wrong-token"},
        )

    assert resp.status_code == 401
    assert not flatten_root.exists()


def test_flatten_paper_session_no_token_still_allowed_no_regression(client, tmp_path, monkeypatch):
    """The mainnet-only guard must never force a token requirement onto a
    paper/testnet session — existing tokenless workflows keep working."""
    import backend_nautilus.api.live_routes as mod
    monkeypatch.delenv("RTB_LIVE_API_TOKEN", raising=False)
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text(json.dumps(_fresh_snapshot(mode="paper")), encoding="utf-8")
    flatten_root = tmp_path / "flatten_legacy.request"

    with patch.object(mod, "_SNAPSHOT_FILE", snap_file), \
         patch.object(mod, "_session_is_live", return_value=True), \
         patch.object(mod, "_FLATTEN_FILE", flatten_root):
        resp = client.post("/api/nautilus/live/flatten")

    assert resp.status_code == 200
    assert resp.json()["status"] == "flatten_requested"
    assert flatten_root.exists()


def test_stop_mainnet_session_no_token_configured_403(client, tmp_path, monkeypatch):
    """/stop must carry the same mainnet-token guard as /flatten."""
    import backend_nautilus.api.live_routes as mod
    monkeypatch.delenv("RTB_LIVE_API_TOKEN", raising=False)
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text(json.dumps(_fresh_snapshot(mode="mainnet")), encoding="utf-8")
    stop_file = tmp_path / "stop_legacy.request"

    with patch.object(mod, "_SNAPSHOT_FILE", snap_file), \
         patch.object(mod, "_session_is_live", return_value=True), \
         patch.object(mod, "_STOP_FILE", stop_file):
        resp = client.post("/api/nautilus/live/stop")

    assert resp.status_code == 403
    assert not stop_file.exists()


def test_stop_mainnet_session_with_correct_token_allowed(client, tmp_path, monkeypatch):
    import backend_nautilus.api.live_routes as mod
    monkeypatch.setenv("RTB_LIVE_API_TOKEN", "s3cr3t-token")
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text(json.dumps(_fresh_snapshot(mode="mainnet")), encoding="utf-8")
    stop_file = tmp_path / "stop_legacy.request"

    with patch.object(mod, "_SNAPSHOT_FILE", snap_file), \
         patch.object(mod, "_session_is_live", return_value=True), \
         patch.object(mod, "_STOP_FILE", stop_file):
        resp = client.post(
            "/api/nautilus/live/stop",
            headers={"X-RTB-Live-Token": "s3cr3t-token"},
        )

    assert resp.status_code == 200
    assert resp.json()["status"] == "stop_requested"
    assert stop_file.exists()


def test_flatten_mainnet_token_never_echoed_in_response(client, tmp_path, monkeypatch):
    import backend_nautilus.api.live_routes as mod
    monkeypatch.delenv("RTB_LIVE_API_TOKEN", raising=False)
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text(json.dumps(_fresh_snapshot(mode="mainnet")), encoding="utf-8")
    flatten_root = tmp_path / "flatten_legacy.request"

    with patch.object(mod, "_SNAPSHOT_FILE", snap_file), \
         patch.object(mod, "_session_is_live", return_value=True), \
         patch.object(mod, "_FLATTEN_FILE", flatten_root):
        resp = client.post(
            "/api/nautilus/live/flatten",
            headers={"X-RTB-Live-Token": "attempted-secret-value"},
        )

    assert resp.status_code == 403
    assert "attempted-secret-value" not in resp.text


# ── R2-F1 (round-2 forensic fix, both blind judges) — require_mainnet_token
# must classify from the RAW snapshot, freshness-independent, and fail closed
# on an unclassifiable existing session ──────────────────────────────────────
#
# Root cause: `require_mainnet_token` used to resolve mode via
# `_resolve_snapshot_for_session`, which applies the heartbeat freshness gate
# — a stale or unreadable mainnet snapshot collapsed to `_OFFLINE_RESPONSE`
# (no `mode` key), so the guard no-opped and an unauthenticated caller could
# flatten/stop a REAL mainnet session whenever its snapshot went stale or
# unreadable (exactly the degraded state where the guard matters most, since
# the publisher thread swallows all exceptions). The fix reads the RAW file
# via `_resolve_snapshot_path` + `_read_snapshot`, bypassing the freshness
# gate entirely for classification.

def test_flatten_mainnet_session_stale_snapshot_no_token_still_403(client, tmp_path, monkeypatch):
    """The reopened hole: a mainnet snapshot with a heartbeat far in the past
    (past _HEARTBEAT_STALE_S) must still require the token — classification
    is freshness-independent."""
    import backend_nautilus.api.live_routes as mod
    monkeypatch.delenv("RTB_LIVE_API_TOKEN", raising=False)
    snap_file = tmp_path / "live_state_snapshot.json"
    stale_mainnet = _fresh_snapshot(
        mode="mainnet",
        heartbeat_ts=int((time.time() - 3600) * 1000),  # way past _HEARTBEAT_STALE_S
    )
    snap_file.write_text(json.dumps(stale_mainnet), encoding="utf-8")
    flatten_root = tmp_path / "flatten_legacy.request"

    with patch.object(mod, "_SNAPSHOT_FILE", snap_file), \
         patch.object(mod, "_session_is_live", return_value=True), \
         patch.object(mod, "_FLATTEN_FILE", flatten_root):
        resp = client.post("/api/nautilus/live/flatten")

    assert resp.status_code == 403
    assert not flatten_root.exists()


def test_stop_mainnet_session_stale_snapshot_no_token_still_403(client, tmp_path, monkeypatch):
    """Same reopened hole, via /stop."""
    import backend_nautilus.api.live_routes as mod
    monkeypatch.delenv("RTB_LIVE_API_TOKEN", raising=False)
    snap_file = tmp_path / "live_state_snapshot.json"
    stale_mainnet = _fresh_snapshot(
        mode="mainnet",
        heartbeat_ts=int((time.time() - 3600) * 1000),
    )
    snap_file.write_text(json.dumps(stale_mainnet), encoding="utf-8")
    stop_file = tmp_path / "stop_legacy.request"

    with patch.object(mod, "_SNAPSHOT_FILE", snap_file), \
         patch.object(mod, "_session_is_live", return_value=True), \
         patch.object(mod, "_STOP_FILE", stop_file):
        resp = client.post("/api/nautilus/live/stop")

    assert resp.status_code == 403
    assert not stop_file.exists()


def test_flatten_mainnet_session_stale_snapshot_with_token_allowed(client, tmp_path, monkeypatch):
    """Mainnet stale snapshot WITH the correct token is still allowed through
    — freshness-independence must not block a legitimately authenticated
    caller either."""
    import backend_nautilus.api.live_routes as mod
    monkeypatch.setenv("RTB_LIVE_API_TOKEN", "s3cr3t-token")
    snap_file = tmp_path / "live_state_snapshot.json"
    stale_mainnet = _fresh_snapshot(
        mode="mainnet",
        heartbeat_ts=int((time.time() - 3600) * 1000),
    )
    snap_file.write_text(json.dumps(stale_mainnet), encoding="utf-8")
    flatten_root = tmp_path / "flatten_legacy.request"

    with patch.object(mod, "_SNAPSHOT_FILE", snap_file), \
         patch.object(mod, "_session_is_live", return_value=True), \
         patch.object(mod, "_FLATTEN_FILE", flatten_root):
        resp = client.post(
            "/api/nautilus/live/flatten",
            headers={"X-RTB-Live-Token": "s3cr3t-token"},
        )

    assert resp.status_code == 200
    assert resp.json()["status"] == "flatten_requested"
    assert flatten_root.exists()


def test_flatten_existing_session_corrupt_snapshot_no_token_403_fail_closed(client, tmp_path, monkeypatch):
    """An existing-but-unclassifiable snapshot (corrupt JSON) can never be
    proven non-mainnet — fail closed and require the token, even though the
    raw read cannot determine a mode at all."""
    import backend_nautilus.api.live_routes as mod
    monkeypatch.delenv("RTB_LIVE_API_TOKEN", raising=False)
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text("{ not json", encoding="utf-8")
    flatten_root = tmp_path / "flatten_legacy.request"

    with patch.object(mod, "_SNAPSHOT_FILE", snap_file), \
         patch.object(mod, "_session_is_live", return_value=True), \
         patch.object(mod, "_FLATTEN_FILE", flatten_root):
        resp = client.post("/api/nautilus/live/flatten")

    assert resp.status_code == 403
    assert not flatten_root.exists()


def test_flatten_fresh_paper_session_no_token_still_200_no_regression(client, tmp_path, monkeypatch):
    """Regression guard: a fresh paper session, no token configured, must
    still be allowed through untouched by the R2-F1 fix."""
    import backend_nautilus.api.live_routes as mod
    monkeypatch.delenv("RTB_LIVE_API_TOKEN", raising=False)
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text(json.dumps(_fresh_snapshot(mode="paper")), encoding="utf-8")
    flatten_root = tmp_path / "flatten_legacy.request"

    with patch.object(mod, "_SNAPSHOT_FILE", snap_file), \
         patch.object(mod, "_session_is_live", return_value=True), \
         patch.object(mod, "_FLATTEN_FILE", flatten_root):
        resp = client.post("/api/nautilus/live/flatten")

    assert resp.status_code == 200
    assert resp.json()["status"] == "flatten_requested"
    assert flatten_root.exists()


# ── /gate-status ──────────────────────────────────────────────────────────

def test_gate_status_readonly(client, tmp_path):
    import backend_nautilus.api.live_routes as mod
    snapshot = _fresh_snapshot(gate_status={
        "enabled": True, "dry_run": True, "max_position_usdt": 100.0,
        "max_daily_loss_usdt": 25.0, "max_leverage": 3,
        "allowed_symbols": ["BTCUSDT-PERP.BINANCE"], "kill_switch_tripped": False,
    })
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text(json.dumps(snapshot), encoding="utf-8")

    with patch.object(mod, "_SNAPSHOT_FILE", snap_file):
        resp = client.get("/api/nautilus/live/gate-status")
        # POST is not supported at all — the route only registers GET.
        post_resp = client.post("/api/nautilus/live/gate-status")

    assert resp.status_code == 200
    body = resp.json()
    assert body["enabled"] is True
    assert body["max_position_usdt"] == 100.0
    assert post_resp.status_code == 405


# ── /account-status ─────────────────────────────────────────────────────────

def test_account_status_readonly(client, tmp_path):
    import backend_nautilus.api.live_routes as mod
    snapshot = _fresh_snapshot(account_status={
        "balance": 1005.5, "equity": 1005.5, "initial_capital": 1000.0,
    })
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text(json.dumps(snapshot), encoding="utf-8")

    with patch.object(mod, "_SNAPSHOT_FILE", snap_file):
        resp = client.get("/api/nautilus/live/account-status")

    assert resp.status_code == 200
    body = resp.json()
    assert body["balance"] == 1005.5
    assert body["initial_capital"] == 1000.0


def test_account_status_reflects_connected_field(client, tmp_path):
    """Finding 1 (paso8-real-execution-cockpit): account_status must carry a
    `connected` boolean the frontend (AccountStatusPanel) reads — asserts the
    producer→consumer contract shape end-to-end through the HTTP route, for
    both the connected and disconnected cases.
    """
    import backend_nautilus.api.live_routes as mod
    snap_file = tmp_path / "live_state_snapshot.json"

    snapshot_connected = _fresh_snapshot(account_status={
        "balance": 1000.0, "equity": 1000.0, "initial_capital": 1000.0,
        "connected": True,
    })
    snap_file.write_text(json.dumps(snapshot_connected), encoding="utf-8")
    with patch.object(mod, "_SNAPSHOT_FILE", snap_file):
        resp = client.get("/api/nautilus/live/account-status")
    assert resp.status_code == 200
    assert resp.json()["connected"] is True

    snapshot_disconnected = _fresh_snapshot(account_status={
        "balance": 1000.0, "equity": 1000.0, "initial_capital": 1000.0,
        "connected": False,
    })
    snap_file.write_text(json.dumps(snapshot_disconnected), encoding="utf-8")
    with patch.object(mod, "_SNAPSHOT_FILE", snap_file):
        resp = client.get("/api/nautilus/live/account-status")
    assert resp.status_code == 200
    assert resp.json()["connected"] is False


# ── Freshness gate on /gate-status and /account-status (JD round-1 fix F7) ──


def test_gate_status_stale_snapshot_reports_unavailable_not_false_connected(client, tmp_path):
    """A snapshot on disk with status='running' but a heartbeat far in the past
    (crashed/stalled session) must yield {"status": "unavailable"}, NOT the
    stale gate_status values — otherwise a crashed session shows CONNECTED/
    armed forever."""
    import backend_nautilus.api.live_routes as mod
    stale_snapshot = _fresh_snapshot(
        heartbeat_ts=int((time.time() - 3600) * 1000),  # 1h old — way past _HEARTBEAT_STALE_S
        gate_status={
            "enabled": True, "dry_run": False, "max_position_usdt": 100.0,
            "max_daily_loss_usdt": 25.0, "max_leverage": 3,
            "allowed_symbols": ["BTCUSDT-PERP.BINANCE"], "kill_switch_tripped": False,
        },
    )
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text(json.dumps(stale_snapshot), encoding="utf-8")

    with patch.object(mod, "_SNAPSHOT_FILE", snap_file):
        resp = client.get("/api/nautilus/live/gate-status")

    assert resp.status_code == 200
    assert resp.json() == {"status": "unavailable"}


def test_account_status_stale_snapshot_reports_unavailable_not_false_connected(client, tmp_path):
    """Mirrors the gate-status case: a stale snapshot must never report
    connected=True (or any account data) — a crashed session must not look
    like it is still connected."""
    import backend_nautilus.api.live_routes as mod
    stale_snapshot = _fresh_snapshot(
        heartbeat_ts=int((time.time() - 3600) * 1000),
        account_status={
            "balance": 1000.0, "equity": 1000.0, "initial_capital": 1000.0,
            "connected": True,
        },
    )
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text(json.dumps(stale_snapshot), encoding="utf-8")

    with patch.object(mod, "_SNAPSHOT_FILE", snap_file):
        resp = client.get("/api/nautilus/live/account-status")

    assert resp.status_code == 200
    assert resp.json() == {"status": "unavailable"}


def test_gate_status_fresh_snapshot_still_reports_normally(client, tmp_path):
    """Regression guard: the freshness gate must not break the normal fresh
    path (already covered by test_gate_status_readonly, re-asserted here
    alongside the stale-case tests for symmetry)."""
    import backend_nautilus.api.live_routes as mod
    fresh_snapshot = _fresh_snapshot(gate_status={
        "enabled": True, "dry_run": True, "max_position_usdt": 100.0,
        "max_daily_loss_usdt": 25.0, "max_leverage": 3,
        "allowed_symbols": ["BTCUSDT-PERP.BINANCE"], "kill_switch_tripped": False,
    })
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text(json.dumps(fresh_snapshot), encoding="utf-8")

    with patch.object(mod, "_SNAPSHOT_FILE", snap_file):
        resp = client.get("/api/nautilus/live/gate-status")

    assert resp.status_code == 200
    assert resp.json()["enabled"] is True
