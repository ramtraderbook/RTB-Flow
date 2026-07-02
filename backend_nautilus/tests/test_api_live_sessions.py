"""Tests for the multi-session discovery endpoints added in PR2c.

Tests run without the Nautilus venv — validates session discovery, per-session
state serving, halted detection, and freshness logic.

Run:
    pytest backend_nautilus/tests/test_api_live_sessions.py -v
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from unittest.mock import patch

import pytest

# Skip when FastAPI is unavailable (e.g. in the Nautilus-only venv).
pytest.importorskip("fastapi")


# ── Build a minimal FastAPI test app ──────────────────────────────────────────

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


# ── Fixtures ──────────────────────────────────────────────────────────────────

def _fresh_snapshot(strategy: str = "test_strategy", capital: float = 1000.0) -> dict:
    """Return a snapshot dict with a current heartbeat_ts (looks live)."""
    return {
        "status": "running",
        "strategy": strategy,
        "capital": capital,
        "pnl_pct": 0.5,
        "position": None,
        "heartbeat_ts": int(time.time() * 1000),
    }


def _stale_snapshot(strategy: str = "old_strategy") -> dict:
    """Return a snapshot dict with an old heartbeat_ts (orphan/dead session)."""
    return {
        "status": "running",
        "strategy": strategy,
        "capital": 500.0,
        "pnl_pct": -0.2,
        "position": None,
        "heartbeat_ts": 1748000000000,  # far in the past
    }


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


# ── GET /api/nautilus/live/sessions — empty ───────────────────────────────────

def test_list_sessions_empty_when_no_sessions(client, tmp_path):
    """Returns an empty list when no sessions dir and no legacy snapshot exist."""
    import backend_nautilus.api.live_routes as mod
    sessions_dir = tmp_path / "sessions"  # does not exist
    legacy_file = tmp_path / "nonexistent_snapshot.json"

    with patch.object(mod, "_SESSIONS_DIR", sessions_dir), \
         patch.object(mod, "_SNAPSHOT_FILE", legacy_file):
        resp = client.get("/api/nautilus/live/sessions")

    assert resp.status_code == 200
    assert resp.json() == []


# ── GET /api/nautilus/live/sessions — per-session running ────────────────────

def test_list_sessions_includes_running_per_session(client, tmp_path):
    """A per-session snapshot with a fresh heartbeat is listed as running."""
    import backend_nautilus.api.live_routes as mod
    sessions_dir = tmp_path / "sessions"
    snap_path = sessions_dir / "momentum_long_20260623_091500" / "snapshot.json"
    _write_json(snap_path, _fresh_snapshot("momentum_long"))
    legacy_file = tmp_path / "no_legacy.json"

    with patch.object(mod, "_SESSIONS_DIR", sessions_dir), \
         patch.object(mod, "_SNAPSHOT_FILE", legacy_file):
        resp = client.get("/api/nautilus/live/sessions")

    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    s = data[0]
    assert s["session_id"] == "momentum_long_20260623_091500"
    assert s["strategy"] == "momentum_long"
    assert s["status"] == "running"
    assert s["fresh"] is True
    assert s["capital"] == 1000.0


# ── GET /api/nautilus/live/sessions — per-session offline (stale) ─────────────

def test_list_sessions_marks_stale_session_as_offline(client, tmp_path):
    """A per-session snapshot with an old heartbeat is listed as offline."""
    import backend_nautilus.api.live_routes as mod
    sessions_dir = tmp_path / "sessions"
    snap_path = sessions_dir / "dead_session_001" / "snapshot.json"
    _write_json(snap_path, _stale_snapshot("absorption_fade"))
    legacy_file = tmp_path / "no_legacy.json"

    with patch.object(mod, "_SESSIONS_DIR", sessions_dir), \
         patch.object(mod, "_SNAPSHOT_FILE", legacy_file):
        resp = client.get("/api/nautilus/live/sessions")

    data = resp.json()
    assert len(data) == 1
    assert data[0]["status"] == "offline"
    assert data[0]["fresh"] is False


# ── GET /api/nautilus/live/sessions — halted (gaveup.json present) ────────────

def test_list_sessions_fresh_snapshot_wins_over_stale_gaveup(client, tmp_path):
    """A fresh snapshot wins over a stale gaveup marker from a prior run."""
    import backend_nautilus.api.live_routes as mod
    sessions_dir = tmp_path / "sessions"
    session_dir = sessions_dir / "exhausted_session"
    snap_path = session_dir / "snapshot.json"
    _write_json(snap_path, _fresh_snapshot("scalp_v1"))
    # Create gaveup marker
    (session_dir / "gaveup.json").write_text(
        json.dumps({"reason": "max_restarts_exceeded"}), encoding="utf-8"
    )
    legacy_file = tmp_path / "no_legacy.json"

    with patch.object(mod, "_SESSIONS_DIR", sessions_dir), \
         patch.object(mod, "_SNAPSHOT_FILE", legacy_file):
        resp = client.get("/api/nautilus/live/sessions")

    data = resp.json()
    assert len(data) == 1
    assert data[0]["status"] == "running"
    assert data[0]["fresh"] is True
    assert data[0]["session_id"] == "exhausted_session"


def test_list_sessions_includes_gaveup_only_halted_session(client, tmp_path):
    """A gaveup.json marker without snapshot.json must still be visible as halted."""
    import backend_nautilus.api.live_routes as mod
    sessions_dir = tmp_path / "sessions"
    session_dir = sessions_dir / "gaveup_only_session"
    _write_json(
        session_dir / "gaveup.json",
        {"strategy": "paper_recovery", "session_id": "gaveup_only_session", "last_exit_code": 1},
    )
    legacy_file = tmp_path / "no_legacy.json"

    with patch.object(mod, "_SESSIONS_DIR", sessions_dir), \
         patch.object(mod, "_SNAPSHOT_FILE", legacy_file):
        resp = client.get("/api/nautilus/live/sessions")

    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    assert data[0]["session_id"] == "gaveup_only_session"
    assert data[0]["strategy"] == "paper_recovery"
    assert data[0]["status"] == "halted"
    assert data[0]["fresh"] is False


def test_list_sessions_fresh_snapshot_wins_over_stale_gaveup(client, tmp_path):
    """A successful restarted session must not stay halted due to stale gaveup.json."""
    import time
    import backend_nautilus.api.live_routes as mod

    sessions_dir = tmp_path / "sessions"
    session_dir = sessions_dir / "restarted_session"
    now_ms = int(time.time() * 1000)
    _write_json(
        session_dir / "snapshot.json",
        {"strategy": "paper_recovery", "status": "running", "heartbeat_ts": now_ms},
    )
    _write_json(
        session_dir / "gaveup.json",
        {"strategy": "paper_recovery", "session_id": "restarted_session", "last_exit_code": 1},
    )
    legacy_file = tmp_path / "no_legacy.json"

    with patch.object(mod, "_SESSIONS_DIR", sessions_dir), \
         patch.object(mod, "_SNAPSHOT_FILE", legacy_file):
        resp = client.get("/api/nautilus/live/sessions")

    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    assert data[0]["session_id"] == "restarted_session"
    assert data[0]["status"] == "running"
    assert data[0]["fresh"] is True


# ── GET /api/nautilus/live/sessions — legacy singleton included ───────────────

def test_list_sessions_includes_legacy_singleton(client, tmp_path):
    """The legacy singleton (API-launched via /start) is included as session_id='_legacy'."""
    import backend_nautilus.api.live_routes as mod
    sessions_dir = tmp_path / "sessions"  # no per-session dirs
    legacy_file = tmp_path / "live_state_snapshot.json"
    _write_json(legacy_file, _fresh_snapshot("squeeze_breakout", 2000.0))

    with patch.object(mod, "_SESSIONS_DIR", sessions_dir), \
         patch.object(mod, "_SNAPSHOT_FILE", legacy_file):
        resp = client.get("/api/nautilus/live/sessions")

    data = resp.json()
    assert len(data) == 1
    s = data[0]
    assert s["session_id"] == "_legacy"
    assert s["strategy"] == "squeeze_breakout"
    assert s["status"] == "running"
    assert s["capital"] == 2000.0


# ── GET /api/nautilus/live/sessions — both sources ────────────────────────────

def test_list_sessions_combines_both_sources(client, tmp_path):
    """Both per-session and legacy snapshot are returned when both exist."""
    import backend_nautilus.api.live_routes as mod
    sessions_dir = tmp_path / "sessions"
    snap_path = sessions_dir / "momentum_long_001" / "snapshot.json"
    _write_json(snap_path, _fresh_snapshot("momentum_long"))

    legacy_file = tmp_path / "live_state_snapshot.json"
    _write_json(legacy_file, _fresh_snapshot("squeeze_breakout"))

    with patch.object(mod, "_SESSIONS_DIR", sessions_dir), \
         patch.object(mod, "_SNAPSHOT_FILE", legacy_file):
        resp = client.get("/api/nautilus/live/sessions")

    data = resp.json()
    assert len(data) == 2
    ids = {s["session_id"] for s in data}
    assert "_legacy" in ids
    assert "momentum_long_001" in ids


# ── GET /api/nautilus/live/sessions/{id}/state — legacy ──────────────────────

def test_get_session_state_legacy_returns_snapshot(client, tmp_path):
    """GET /sessions/_legacy/state reads the singleton snapshot."""
    import backend_nautilus.api.live_routes as mod
    legacy_file = tmp_path / "live_state_snapshot.json"
    snap = _fresh_snapshot("momentum_long", capital=1500.0)
    _write_json(legacy_file, snap)

    with patch.object(mod, "_SNAPSHOT_FILE", legacy_file):
        resp = client.get("/api/nautilus/live/sessions/_legacy/state")

    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "running"
    assert data["capital"] == 1500.0


def test_get_session_state_legacy_offline_when_stale(client, tmp_path):
    """GET /sessions/_legacy/state returns offline when legacy snapshot is stale."""
    import backend_nautilus.api.live_routes as mod
    legacy_file = tmp_path / "live_state_snapshot.json"
    _write_json(legacy_file, _stale_snapshot())

    with patch.object(mod, "_SNAPSHOT_FILE", legacy_file):
        resp = client.get("/api/nautilus/live/sessions/_legacy/state")

    assert resp.status_code == 200
    assert resp.json()["status"] == "offline"


def test_get_session_state_legacy_offline_when_missing(client, tmp_path):
    """GET /sessions/_legacy/state returns offline when legacy file does not exist."""
    import backend_nautilus.api.live_routes as mod
    legacy_file = tmp_path / "no_such_file.json"

    with patch.object(mod, "_SNAPSHOT_FILE", legacy_file):
        resp = client.get("/api/nautilus/live/sessions/_legacy/state")

    assert resp.status_code == 200
    assert resp.json()["status"] == "offline"


# ── GET /api/nautilus/live/sessions/{id}/state — per-session ─────────────────

def test_get_session_state_per_session_returns_snapshot(client, tmp_path):
    """GET /sessions/{id}/state returns the per-session snapshot."""
    import backend_nautilus.api.live_routes as mod
    sessions_dir = tmp_path / "sessions"
    session_id = "momentum_long_20260623_091500"
    snap_path = sessions_dir / session_id / "snapshot.json"
    snap = _fresh_snapshot("momentum_long", capital=777.0)
    _write_json(snap_path, snap)

    with patch.object(mod, "_SESSIONS_DIR", sessions_dir):
        resp = client.get(f"/api/nautilus/live/sessions/{session_id}/state")

    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "running"
    assert data["capital"] == 777.0


def test_get_session_state_per_session_offline_when_stale(client, tmp_path):
    """GET /sessions/{id}/state returns offline when the per-session snapshot is stale."""
    import backend_nautilus.api.live_routes as mod
    sessions_dir = tmp_path / "sessions"
    session_id = "old_session_999"
    snap_path = sessions_dir / session_id / "snapshot.json"
    _write_json(snap_path, _stale_snapshot())

    with patch.object(mod, "_SESSIONS_DIR", sessions_dir):
        resp = client.get(f"/api/nautilus/live/sessions/{session_id}/state")

    assert resp.status_code == 200
    assert resp.json()["status"] == "offline"


# ── paper-trade-persistence: offline snapshot round-trips with trade_history ──

def _offline_snapshot_with_trades() -> dict:
    """Simulate the FULL final snapshot write_final_snapshot() persists on
    graceful shutdown: status='offline' but with the full trade_history[]
    (including the final force-closed trade appended by on_stop())."""
    return {
        "status": "offline",
        "strategy": "momentum_long",
        "capital": 1042.50,
        "pnl_pct": 4.25,
        "position": None,
        "heartbeat_ts": int(time.time() * 1000),
        "trade_history": [
            {
                "id": "t1",
                "entry_time": "2026-07-01T10:00:00Z",
                "exit_time": "2026-07-01T10:30:00Z",
                "entry_price": 60000.0,
                "entry_price_raw": 60000.0,
                "exit_price": 60300.0,
                "exit_price_raw": 60300.0,
                "pnl_net": 30.0,
                "pnl_pct": 0.5,
                "duration_seconds": 1800,
                "convergence_score": 3,
                "market_mode": "TRENDING_BULLISH",
                "is_partial": False,
            },
            {
                # The FINAL trade appended by on_stop()'s close_all_positions() —
                # this is exactly what was being dropped by the old slim-sentinel
                # stop() write before the paper-trade-persistence fix.
                "id": "t2_final_forced_close",
                "entry_time": "2026-07-01T11:00:00Z",
                "exit_time": "2026-07-01T11:05:00Z",
                "entry_price": 60300.0,
                "entry_price_raw": 60300.0,
                "exit_price": 60250.0,
                "exit_price_raw": 60250.0,
                "pnl_net": -12.5,
                "pnl_pct": -0.08,
                "duration_seconds": 300,
                "convergence_score": 2,
                "market_mode": "RANGE",
                "is_partial": False,
            },
        ],
    }


def test_list_sessions_offline_session_visible(client, tmp_path):
    """An offline session (persisted by write_final_snapshot) is listed with
    status='offline'."""
    import backend_nautilus.api.live_routes as mod
    sessions_dir = tmp_path / "sessions"
    session_id = "momentum_long_20260701_100000"
    snap_path = sessions_dir / session_id / "snapshot.json"
    _write_json(snap_path, _offline_snapshot_with_trades())
    legacy_file = tmp_path / "no_legacy.json"

    with patch.object(mod, "_SESSIONS_DIR", sessions_dir), \
         patch.object(mod, "_SNAPSHOT_FILE", legacy_file):
        resp = client.get("/api/nautilus/live/sessions")

    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    assert data[0]["session_id"] == session_id
    assert data[0]["status"] == "offline"


def test_get_session_state_offline_returns_full_trade_history(client, tmp_path):
    """GET /sessions/{id}/state round-trips the FULL offline snapshot unchanged,
    including trade_history with the final force-closed trade — guards the
    'offline bypasses _OFFLINE_RESPONSE sentinel' behavior get_session_state()
    relies on (offline is NOT in _ALIVE_STATUSES, so the staleness check that
    would otherwise collapse it to {"status": "offline"} never triggers)."""
    import backend_nautilus.api.live_routes as mod
    sessions_dir = tmp_path / "sessions"
    session_id = "momentum_long_20260701_100000"
    snap_path = sessions_dir / session_id / "snapshot.json"
    snapshot = _offline_snapshot_with_trades()
    _write_json(snap_path, snapshot)

    with patch.object(mod, "_SESSIONS_DIR", sessions_dir):
        resp = client.get(f"/api/nautilus/live/sessions/{session_id}/state")

    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "offline"
    assert data["capital"] == 1042.50
    assert "trade_history" in data
    assert len(data["trade_history"]) == 2
    final_trade = data["trade_history"][1]
    assert final_trade["id"] == "t2_final_forced_close"
    assert final_trade["entry_price"] == 60300.0
    assert final_trade["exit_price"] == 60250.0
    assert final_trade["pnl_net"] == -12.5


def test_get_session_state_per_session_offline_when_missing(client, tmp_path):
    """GET /sessions/{id}/state returns offline when the session directory is absent."""
    import backend_nautilus.api.live_routes as mod
    sessions_dir = tmp_path / "sessions"  # empty dir

    with patch.object(mod, "_SESSIONS_DIR", sessions_dir):
        resp = client.get("/api/nautilus/live/sessions/nonexistent_session/state")

    assert resp.status_code == 200
    assert resp.json()["status"] == "offline"


# ── Router structure ──────────────────────────────────────────────────────────

def test_router_has_sessions_list_route():
    """live_routes exposes GET /api/nautilus/live/sessions."""
    from backend_nautilus.api import live_routes
    paths = [r.path for r in live_routes.router.routes]
    assert "/api/nautilus/live/sessions" in paths


def test_router_has_session_state_route():
    """live_routes exposes GET /api/nautilus/live/sessions/{session_id}/state."""
    from backend_nautilus.api import live_routes
    paths = [r.path for r in live_routes.router.routes]
    assert "/api/nautilus/live/sessions/{session_id}/state" in paths


# ── Backward compatibility: existing /live/state unaffected ──────────────────

def test_existing_live_state_still_works(client, tmp_path):
    """GET /api/nautilus/live/state continues to work after PR2c changes."""
    import backend_nautilus.api.live_routes as mod
    snap_file = tmp_path / "live_state_snapshot.json"
    _write_json(snap_file, _fresh_snapshot("existing_strategy", capital=888.0))

    with patch.object(mod, "_SNAPSHOT_FILE", snap_file):
        resp = client.get("/api/nautilus/live/state")

    assert resp.status_code == 200
    assert resp.json()["status"] == "running"
    assert resp.json()["capital"] == 888.0


# ── _read_snapshot path parameter ─────────────────────────────────────────────

def test_read_snapshot_with_explicit_path(tmp_path):
    """_read_snapshot(path) reads the specified file, not the global _SNAPSHOT_FILE."""
    import backend_nautilus.api.live_routes as mod
    custom_path = tmp_path / "custom_snapshot.json"
    payload = {"status": "running", "capital": 42.0, "heartbeat_ts": int(time.time() * 1000)}
    custom_path.write_text(json.dumps(payload), encoding="utf-8")

    result = mod._read_snapshot(custom_path)
    assert result["capital"] == 42.0
    assert result["status"] == "running"


def test_read_snapshot_without_path_uses_default(tmp_path):
    """_read_snapshot() without path falls back to _SNAPSHOT_FILE."""
    import backend_nautilus.api.live_routes as mod
    snap_file = tmp_path / "fallback.json"
    snap_file.write_text(json.dumps({"status": "offline"}), encoding="utf-8")
    with patch.object(mod, "_SNAPSHOT_FILE", snap_file):
        result = mod._read_snapshot()
    assert result["status"] == "offline"


# ── _snapshot_is_fresh path parameter ────────────────────────────────────────

def test_snapshot_is_fresh_with_explicit_path(tmp_path):
    """_snapshot_is_fresh uses the supplied path for the mtime fallback."""
    import backend_nautilus.api.live_routes as mod
    snap_file = tmp_path / "fresh_snapshot.json"
    snap_file.write_text(json.dumps({"status": "running"}), encoding="utf-8")
    # No heartbeat_ts → falls back to file mtime (just written = fresh)
    assert mod._snapshot_is_fresh({"status": "running"}, snap_file) is True


# ── FIX 1: path traversal guard in get_session_state ─────────────────────────

@pytest.mark.parametrize("bad_id", [
    "%2e%2e",           # URL-encoded ".." — Starlette decodes to "..", fails regex
    "%2e%2e%5c%2e%2e",  # encoded "..\..": no "/" so routing reaches handler; "%" fails regex
    ".hidden",          # leading dot — not [A-Za-z0-9], fails regex
    "foo%5C..",         # backslash variant encoded — "%" fails regex
])
def test_get_session_state_rejects_traversal_ids(client, bad_id):
    """GET /sessions/{id}/state returns 400 for path traversal candidate IDs."""
    resp = client.get(f"/api/nautilus/live/sessions/{bad_id}/state")
    assert resp.status_code == 400, (
        f"Expected 400 for id={bad_id!r}, got {resp.status_code}"
    )


def test_get_session_state_traversal_valid_id_not_rejected(client, tmp_path):
    """A correctly-formed session_id still gets its snapshot (no regression)."""
    import backend_nautilus.api.live_routes as mod
    sessions_dir = tmp_path / "sessions"
    session_id = "momentum_long_20260624_120000"
    snap_path = sessions_dir / session_id / "snapshot.json"
    _write_json(snap_path, _fresh_snapshot("momentum_long", capital=999.0))

    with patch.object(mod, "_SESSIONS_DIR", sessions_dir):
        resp = client.get(f"/api/nautilus/live/sessions/{session_id}/state")

    assert resp.status_code == 200
    assert resp.json()["capital"] == 999.0


# ── FIX 2: halted sessions must report fresh=false ───────────────────────────

def test_list_sessions_fresh_running_snapshot_reports_fresh_true_with_gaveup(client, tmp_path):
    """A fresh running snapshot is authoritative over a stale gaveup marker."""
    import backend_nautilus.api.live_routes as mod
    sessions_dir = tmp_path / "sessions"
    session_dir = sessions_dir / "halted_fresh_session"
    snap_path = session_dir / "snapshot.json"
    # Snapshot looks alive (fresh heartbeat)
    _write_json(snap_path, _fresh_snapshot("scalp_v2"))
    # But gaveup marker is present
    (session_dir / "gaveup.json").write_text(
        json.dumps({"reason": "max_restarts_exceeded"}), encoding="utf-8"
    )
    legacy_file = tmp_path / "no_legacy.json"

    with patch.object(mod, "_SESSIONS_DIR", sessions_dir), \
         patch.object(mod, "_SNAPSHOT_FILE", legacy_file):
        resp = client.get("/api/nautilus/live/sessions")

    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    entry = data[0]
    assert entry["status"] == "running"
    assert entry["fresh"] is True


# ── exit_wedged status surfaced for per-session nodes ─────────────────────

def test_list_sessions_per_session_exit_wedged_preserved(client, tmp_path):
    """A per-session snapshot with status 'exit_wedged' must NOT be masked as 'running'."""
    import backend_nautilus.api.live_routes as mod
    sessions_dir = tmp_path / "sessions"
    session_dir = sessions_dir / "momentum_long_20260623_091500"
    snap_path = session_dir / "snapshot.json"
    now_ms = int(time.time() * 1000)
    _write_json(snap_path, {
        "status": "exit_wedged",
        "strategy": "momentum_long",
        "heartbeat_ts": now_ms,
        "capital": 1000.0,
    })
    legacy_file = tmp_path / "no_legacy.json"

    with patch.object(mod, "_SESSIONS_DIR", sessions_dir), \
         patch.object(mod, "_SNAPSHOT_FILE", legacy_file):
        resp = client.get("/api/nautilus/live/sessions")

    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    session = data[0]
    assert session["status"] == "exit_wedged", (
        f"Expected 'exit_wedged', got '{session['status']}' — "
        "exit_wedged must be surfaced to operator"
    )
    assert session["fresh"] is True, (
        "exit_wedged with fresh heartbeat must report fresh=true"
    )


def test_list_sessions_per_session_fresh_exit_wedged_wins_over_gaveup(client, tmp_path):
    """A fresh exit_wedged snapshot must win over a stale gaveup.json (restarted session)."""
    import backend_nautilus.api.live_routes as mod
    sessions_dir = tmp_path / "sessions"
    session_dir = sessions_dir / "restarted_wedged"
    now_ms = int(time.time() * 1000)
    _write_json(session_dir / "snapshot.json", {
        "status": "exit_wedged",
        "strategy": "momentum_long",
        "heartbeat_ts": now_ms,
        "capital": 1000.0,
    })
    _write_json(session_dir / "gaveup.json", {
        "strategy": "momentum_long", "session_id": "restarted_wedged", "last_exit_code": 1,
    })
    legacy_file = tmp_path / "no_legacy.json"

    with patch.object(mod, "_SESSIONS_DIR", sessions_dir), \
         patch.object(mod, "_SNAPSHOT_FILE", legacy_file):
        resp = client.get("/api/nautilus/live/sessions")

    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    assert data[0]["session_id"] == "restarted_wedged"
    assert data[0]["status"] == "exit_wedged", (
        "Fresh exit_wedged must win over stale gaveup — not masked as halted"
    )


# ── POST /api/nautilus/live/stop — per-session ─────────────────────────────

def test_stop_per_session_with_stale_snapshot_writes_stop_file(client, tmp_path):
    """A per-session node with a stale/orphan snapshot (not fresh) must still be
    stoppable: stop.request is written when the session directory exists."""
    import backend_nautilus.api.live_routes as mod
    sessions_dir = tmp_path / "sessions"
    session_id = "dead_session_001"
    session_dir = sessions_dir / session_id
    session_dir.mkdir(parents=True, exist_ok=True)
    stop_path = session_dir / "stop.request"

    with patch.object(mod, "_SESSIONS_DIR", sessions_dir):
        resp = client.post(
            "/api/nautilus/live/stop",
            params={"session_id": session_id},
        )

    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "stop_requested", (
        f"Expected stop_requested, got {data}"
    )
    assert data["session_id"] == session_id
    assert stop_path.exists(), (
        "stop.request must be written when session dir exists, "
        "even if snapshot is stale/missing"
    )


def test_stop_per_session_no_evidence_returns_not_running(client, tmp_path):
    """When no session directory exists at all, stop returns not_running."""
    import backend_nautilus.api.live_routes as mod
    sessions_dir = tmp_path / "sessions"
    # sessions_dir exists but has no child dir for this session_id
    sessions_dir.mkdir(exist_ok=True)

    with patch.object(mod, "_SESSIONS_DIR", sessions_dir):
        resp = client.post(
            "/api/nautilus/live/stop",
            params={"session_id": "nonexistent_session"},
        )

    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "not_running", (
        f"Expected not_running, got {data}"
    )
    assert data["session_id"] == "nonexistent_session"


@pytest.mark.parametrize("bad_id", [
    "%2e%2e",       # URL-encoded ".." — fails regex
    ".hidden",      # leading dot — not [A-Za-z0-9]
    "foo%5C..",     # backslash variant — % fails regex
    "foo bar",      # space — fails regex
])
def test_stop_rejects_invalid_session_id(client, bad_id):
    """POST /stop with an invalid session_id must return 400."""
    resp = client.post("/api/nautilus/live/stop", params={"session_id": bad_id})
    assert resp.status_code == 400, (
        f"Expected 400 for id={bad_id!r}, got {resp.status_code}"
    )


def test_stop_per_session_with_gaveup_only_writes_stop_file(client, tmp_path):
    """A session with only gaveup.json (no snapshot) must still be stoppable."""
    import backend_nautilus.api.live_routes as mod
    sessions_dir = tmp_path / "sessions"
    session_id = "gaveup_only_stop"
    session_dir = sessions_dir / session_id
    session_dir.mkdir(parents=True, exist_ok=True)
    _write_json(session_dir / "gaveup.json", {
        "strategy": "scalp_v1", "session_id": session_id, "reason": "max_restarts",
    })

    with patch.object(mod, "_SESSIONS_DIR", sessions_dir):
        resp = client.post(
            "/api/nautilus/live/stop",
            params={"session_id": session_id},
        )

    assert resp.status_code == 200
    assert resp.json()["status"] == "stop_requested"
    assert (session_dir / "stop.request").exists(), (
        "stop.request must be written when gaveup-only session dir exists"
    )
