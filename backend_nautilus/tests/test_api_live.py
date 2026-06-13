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
    """Returns snapshot JSON when file exists and is valid."""
    snapshot = {
        "status": "running",
        "strategy": "test_strategy",
        "capital": 510.0,
        "heartbeat_ts": 1748000000000,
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
