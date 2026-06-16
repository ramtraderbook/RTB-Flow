"""Smoke tests for backend_nautilus/api/live_routes.py.

Tests run without the Nautilus venv — validates routing, file-absent behavior,
and snapshot serving. WebSocket endpoint is tested with a mock mtime.

Run:
    pytest backend_nautilus/tests/test_api_live.py -v
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# The API layer requires FastAPI, which lives in the main backend venv — not in
# .venv-nautilus. Skip this module cleanly when FastAPI is unavailable instead of
# erroring at runtime, so the Nautilus venv suite stays green.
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


# ── GET /api/nautilus/live/state — file absent ────────────────────────────────

def test_get_state_offline_when_no_file(client):
    """Returns offline sentinel when snapshot file does not exist."""
    import backend_nautilus.api.live_routes as mod
    with patch.object(mod, "_SNAPSHOT_FILE", Path("/nonexistent/path/snapshot.json")):
        resp = client.get("/api/nautilus/live/state")
    assert resp.status_code == 200
    assert resp.json()["status"] == "offline"


# ── GET /api/nautilus/live/state — file present ───────────────────────────────

def test_get_state_returns_snapshot(client, tmp_path):
    """Returns snapshot JSON when file exists, is valid, and the heartbeat is fresh."""
    snapshot = {
        "status": "running",
        "strategy": "test_strategy",
        "capital": 510.0,
        "heartbeat_ts": int(time.time() * 1000),  # fresh: now
    }
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text(json.dumps(snapshot), encoding="utf-8")

    import backend_nautilus.api.live_routes as mod
    with patch.object(mod, "_SNAPSHOT_FILE", snap_file):
        resp = client.get("/api/nautilus/live/state")

    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "running"
    assert data["strategy"] == "test_strategy"
    assert data["capital"] == 510.0


# ── Freshness guard — stale/orphan snapshot served as offline ─────────────────

def test_get_state_offline_when_stale_heartbeat(client, tmp_path):
    """REGRESSION: a 'running' snapshot with an old heartbeat (orphan file from a
    dead session) must be reported as offline, not served as live frozen data."""
    snapshot = {
        "status": "running",
        "strategy": "old_session",
        "capital": 500.0,
        # Heartbeat far in the past — the exact shape of the observed bug
        # (May-26 orphan file shown behind a green LIVE badge).
        "heartbeat_ts": 1748000000000,
    }
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text(json.dumps(snapshot), encoding="utf-8")

    import backend_nautilus.api.live_routes as mod
    with patch.object(mod, "_SNAPSHOT_FILE", snap_file):
        resp = client.get("/api/nautilus/live/state")

    assert resp.status_code == 200
    assert resp.json()["status"] == "offline"


def test_snapshot_is_fresh_truth_table(tmp_path):
    """_snapshot_is_fresh: running+recent → True; offline/stale/no-hb-old-file → False."""
    import backend_nautilus.api.live_routes as mod

    now_ms = int(time.time() * 1000)
    # running + recent heartbeat → fresh
    assert mod._snapshot_is_fresh({"status": "running", "heartbeat_ts": now_ms}) is True
    # running + old heartbeat → stale
    assert mod._snapshot_is_fresh({"status": "running", "heartbeat_ts": 1748000000000}) is False
    # not running → never fresh
    assert mod._snapshot_is_fresh({"status": "offline"}) is False
    assert mod._snapshot_is_fresh({}) is False

    # No heartbeat field → fall back to file mtime. Fresh file → True.
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text(json.dumps({"status": "running"}), encoding="utf-8")
    with patch.object(mod, "_SNAPSHOT_FILE", snap_file):
        assert mod._snapshot_is_fresh({"status": "running"}) is True
        # Old file mtime → stale
        old = time.time() - (mod._HEARTBEAT_STALE_S + 5)
        os.utime(snap_file, (old, old))
        assert mod._snapshot_is_fresh({"status": "running"}) is False


def test_session_is_live_false_on_stale_orphan(tmp_path):
    """_session_is_live must not treat a stale orphan snapshot as a live session."""
    import backend_nautilus.api.live_routes as mod
    snapshot = {"status": "running", "heartbeat_ts": 1748000000000}
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text(json.dumps(snapshot), encoding="utf-8")
    with patch.object(mod, "_paper_process", None), \
         patch.object(mod, "_SNAPSHOT_FILE", snap_file):
        assert mod._session_is_live() is False


# ── GET /api/nautilus/live/state — corrupted file ─────────────────────────────

def test_get_state_offline_when_corrupted(client, tmp_path):
    """Returns offline sentinel when snapshot file is not valid JSON."""
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text("{broken json{{", encoding="utf-8")

    import backend_nautilus.api.live_routes as mod
    with patch.object(mod, "_SNAPSHOT_FILE", snap_file):
        resp = client.get("/api/nautilus/live/state")

    assert resp.status_code == 200
    assert resp.json()["status"] == "offline"


# ── Router structure ──────────────────────────────────────────────────────────

def test_router_has_ws_route():
    """live_routes exposes the WebSocket endpoint."""
    from backend_nautilus.api import live_routes
    paths = [r.path for r in live_routes.router.routes]
    assert "/ws/nautilus/live" in paths


def test_router_has_rest_route():
    """live_routes exposes the REST endpoint."""
    from backend_nautilus.api import live_routes
    paths = [r.path for r in live_routes.router.routes]
    assert "/api/nautilus/live/state" in paths


# ── FIX #5: list_strategies returns bare stem names (no .yaml suffix) ─────────

def test_list_strategies_returns_bare_names(client, tmp_path):
    """list_strategies must return stems without .yaml so /start does not
    receive 'foo.yaml' and the runner never constructs 'foo.yaml.yaml'."""
    (tmp_path / "momentum_long.yaml").write_text("name: momentum_long", encoding="utf-8")
    (tmp_path / "absorption_fade.yaml").write_text("name: absorption_fade", encoding="utf-8")

    import backend_nautilus.api.live_routes as mod
    with patch.object(mod, "_STRATEGIES_DIR", tmp_path):
        resp = client.get("/api/nautilus/live/strategies")

    assert resp.status_code == 200
    names = resp.json()["strategies"]
    # Must be bare stems, not 'momentum_long.yaml'
    for name in names:
        assert not name.endswith(".yaml"), (
            f"list_strategies returned '{name}' with .yaml suffix — "
            "runner would construct '{name}.yaml' which does not exist"
        )
    assert set(names) == {"momentum_long", "absorption_fade"}
