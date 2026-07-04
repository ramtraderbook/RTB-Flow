"""Tests for backend_nautilus/api/robustness_routes.py (A8).

Smoke tests using FastAPI TestClient (httpx under the hood). Mirrors
`backend_nautilus/tests/test_api_backtest.py`'s structure and mocking
conventions.

Run:
    pytest backend_nautilus/tests/test_robustness_api.py -v

Note: like test_api_backtest.py, this module requires FastAPI (not installed
in .venv-nautilus) — it is skipped cleanly there via importorskip, and would
require an environment with both fastapi and nautilus_trader available (the
session-scoped `_nautilus_logging_guard` autouse fixture in conftest.py
requires nautilus_trader) to actually execute. Structurally correct and
exercised in such an environment (e.g. CI).
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

pytest.importorskip("fastapi")

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FIXTURE_DIR = os.path.join(os.path.dirname(__file__), "fixtures", "robustness_min_run")

_BASE = "/api/robustness"


def _make_test_app():
    from fastapi import FastAPI
    from backend_nautilus.api.robustness_routes import router
    app = FastAPI()
    app.include_router(router)
    return app


@pytest.fixture
def client():
    """FastAPI TestClient for the robustness router."""
    from fastapi.testclient import TestClient
    app = _make_test_app()
    with TestClient(app) as c:
        yield c


# ── Honesty guard: n_trials REQUIRED at the API boundary ────────────────────

def test_run_without_n_trials_returns_422(client):
    """POST /run without n_trials in the body -> HTTP 422 (pydantic required-field
    validation). Mirrors the CLI's argparse required=True honesty guard at the
    API layer — no layer may silently default n_trials."""
    body = {"source_dir": FIXTURE_DIR}
    resp = client.post(f"{_BASE}/run", json=body)
    assert resp.status_code == 422


def test_run_missing_source_dir_returns_400(client):
    """POST /run with a nonexistent source_dir returns 400."""
    body = {"source_dir": "does/not/exist/zzzz", "n_trials": 10}
    resp = client.post(f"{_BASE}/run", json=body)
    assert resp.status_code == 400


def test_run_n_trials_below_2_returns_422(client):
    """G7 — n_trials<2 makes DSR degenerate (dsr=None, see stats/dsr.py's
    n_trials<2 guard). The API must reject it at the boundary (422), not
    silently launch a job whose DSR will never be numeric."""
    body = {"source_dir": FIXTURE_DIR, "n_trials": 1}
    resp = client.post(f"{_BASE}/run", json=body)
    assert resp.status_code == 422


def test_run_n_trials_zero_returns_422(client):
    body = {"source_dir": FIXTURE_DIR, "n_trials": 0}
    resp = client.post(f"{_BASE}/run", json=body)
    assert resp.status_code == 422


# ── Launch with mocked subprocess ────────────────────────────────────────────

def test_run_launches_subprocess_and_returns_job_id(client, tmp_path):
    """POST /run with valid params returns job_id and status=running."""
    import backend_nautilus.api.robustness_routes as routes_mod

    mock_proc = MagicMock()
    mock_proc.pid = 54321

    with (
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch("subprocess.Popen", return_value=mock_proc),
    ):
        body = {"source_dir": FIXTURE_DIR, "n_trials": 10}
        resp = client.post(f"{_BASE}/run", json=body)
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert "job_id" in data
        assert data["job_id"].startswith("rob_")
        assert data["status"] == "running"


def test_run_win32_subprocess_parity(client, tmp_path):
    """Popen call includes CREATE_NEW_PROCESS_GROUP on win32 — mirrors
    backtest_routes.py:676 exactly. Regression guard so job cancellation /
    cleanup does not silently diverge between the two subprocess-worker
    routes."""
    import backend_nautilus.api.robustness_routes as routes_mod

    mock_proc = MagicMock()
    mock_proc.pid = 54322

    with (
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch("subprocess.Popen", return_value=mock_proc) as mock_popen,
    ):
        body = {"source_dir": FIXTURE_DIR, "n_trials": 10}
        resp = client.post(f"{_BASE}/run", json=body)
        assert resp.status_code == 200, resp.text

    assert mock_popen.called
    _, kwargs = mock_popen.call_args
    expected_flags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
    assert kwargs.get("creationflags") == expected_flags


# ── Status / result 404 on missing job ───────────────────────────────────────

def test_status_missing_job_returns_404(client):
    resp = client.get(f"{_BASE}/status/nonexistent_job_xyz")
    assert resp.status_code == 404


def test_result_missing_job_returns_404(client):
    resp = client.get(f"{_BASE}/result/nonexistent_job_xyz")
    assert resp.status_code == 404


def test_result_pending_job_returns_404(client, tmp_path):
    """GET /result/{job_id} for a job that is still running -> 404 (not ready)."""
    import backend_nautilus.api.robustness_routes as routes_mod

    # Blocks proc.wait() in the watcher's worker thread until released below (or
    # a 10s safety timeout), so status stays "running" for the check — without
    # leaking a long-lived background thread past this test's lifetime.
    release = threading.Event()
    mock_proc = MagicMock()
    mock_proc.pid = 54323
    mock_proc.wait = MagicMock(side_effect=lambda: (release.wait(timeout=10), 0)[1])

    with (
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch("subprocess.Popen", return_value=mock_proc),
    ):
        body = {"source_dir": FIXTURE_DIR, "n_trials": 10}
        run_resp = client.post(f"{_BASE}/run", json=body)
        job_id = run_resp.json()["job_id"]

    result_resp = client.get(f"{_BASE}/result/{job_id}")
    assert result_resp.status_code == 404

    release.set()


# ── End-to-end: launch, poll, retrieve (real subprocess) ────────────────────

def test_end_to_end_launch_poll_result(client, tmp_path):
    """Real subprocess run against a COPY of the frozen fixture dir (the API
    writes robustness.json inside source_dir — never write into the tracked
    fixture itself): launch, poll status until done, retrieve result,
    spot-check montecarlo/overfit_stats/whatif keys are present (spec scenario
    'Launch, poll, and retrieve a run')."""
    import shutil

    import backend_nautilus.api.robustness_routes as routes_mod

    source_dir = tmp_path / "source"
    shutil.copytree(FIXTURE_DIR, source_dir)

    with patch.object(routes_mod, "_LOGS_DIR", tmp_path):
        body = {
            "source_dir": str(source_dir),
            "n_trials": 10,
            "seed": 42,
            "n_resamples": 200,
            "n_permutations": 200,
        }
        run_resp = client.post(f"{_BASE}/run", json=body)
        assert run_resp.status_code == 200, run_resp.text
        job_id = run_resp.json()["job_id"]

    deadline = time.time() + 60
    status = "running"
    while time.time() < deadline:
        status_resp = client.get(f"{_BASE}/status/{job_id}")
        assert status_resp.status_code == 200
        status = status_resp.json()["status"]
        if status != "running":
            break
        time.sleep(0.5)

    assert status == "done", f"job did not finish in time (last status={status})"

    result_resp = client.get(f"{_BASE}/result/{job_id}")
    assert result_resp.status_code == 200, result_resp.text
    data = result_resp.json()
    assert "montecarlo" in data
    assert "overfit_stats" in data
    assert "whatif" in data
    assert data["seed"] == 42
    assert data["overfit_stats"]["n_trials"] == 10
