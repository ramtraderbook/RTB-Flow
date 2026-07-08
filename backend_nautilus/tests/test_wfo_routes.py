"""Tests for backend_nautilus/api/wfo_routes.py (Paso 6B).

Smoke tests using FastAPI TestClient (httpx under the hood). Mirrors
`backend_nautilus/tests/test_robustness_api.py`'s structure and mocking
conventions -- the subprocess is always stubbed, no real Nautilus replay is
launched.

Run:
    pytest backend_nautilus/tests/test_wfo_routes.py -v
"""
from __future__ import annotations

import json
import os
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

pytest.importorskip("fastapi")

_BASE = "/api/robustness/wfo"


def _make_test_app():
    from fastapi import FastAPI
    from backend_nautilus.api.wfo_routes import router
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
def _isolate_manager(tmp_path):
    """Every test gets its own results_root/logs_dir AND a clean in-memory
    job dict -- otherwise jobs launched by one test would leak into the
    next (the module-level `_manager` singleton is shared across tests)."""
    import backend_nautilus.api.wfo_routes as wfo_mod

    results_root = tmp_path / "results"
    results_root.mkdir()
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()

    with (
        patch.object(wfo_mod._manager, "results_root", results_root),
        patch.object(wfo_mod._manager, "logs_dir", logs_dir),
    ):
        wfo_mod._manager.jobs.clear()
        yield
        wfo_mod._manager.jobs.clear()


# ── Honesty guard: strategy/from/to REQUIRED at the API boundary ───────────

def test_run_without_strategy_returns_422(client):
    body = {"from": "2026-02-13", "to": "2026-05-31"}
    resp = client.post(f"{_BASE}/run", json=body)
    assert resp.status_code == 422


def test_run_without_from_returns_422(client):
    body = {"strategy": "momentum_long", "to": "2026-05-31"}
    resp = client.post(f"{_BASE}/run", json=body)
    assert resp.status_code == 422


def test_run_without_to_returns_422(client):
    body = {"strategy": "momentum_long", "from": "2026-02-13"}
    resp = client.post(f"{_BASE}/run", json=body)
    assert resp.status_code == 422


# ── Security: `strategy` path-traversal + numeric field guards ─────────────
# `strategy` is forwarded verbatim into a `--strategy <value>` CLI arg that
# `scripts/run_wfo_nautilus.py` joins into a filesystem path with no
# traversal check -- the API boundary MUST reject unsafe values (422)
# before they ever reach the subprocess (judgment-day security finding).

def test_run_strategy_path_traversal_returns_422(client):
    body = {
        "strategy": "../../../../etc/passwd",
        "from": "2026-02-13",
        "to": "2026-05-31",
    }
    resp = client.post(f"{_BASE}/run", json=body)
    assert resp.status_code == 422


def test_run_strategy_with_slash_returns_422(client):
    body = {"strategy": "sub/dir", "from": "2026-02-13", "to": "2026-05-31"}
    resp = client.post(f"{_BASE}/run", json=body)
    assert resp.status_code == 422


def test_run_non_positive_capital_returns_422(client):
    body = {
        "strategy": "momentum_long",
        "from": "2026-02-13",
        "to": "2026-05-31",
        "capital": 0,
    }
    resp = client.post(f"{_BASE}/run", json=body)
    assert resp.status_code == 422


def test_run_non_positive_leverage_returns_422(client):
    body = {
        "strategy": "momentum_long",
        "from": "2026-02-13",
        "to": "2026-05-31",
        "leverage": 0,
    }
    resp = client.post(f"{_BASE}/run", json=body)
    assert resp.status_code == 422


def test_run_negative_fees_pct_returns_422(client):
    body = {
        "strategy": "momentum_long",
        "from": "2026-02-13",
        "to": "2026-05-31",
        "fees_pct": -0.1,
    }
    resp = client.post(f"{_BASE}/run", json=body)
    assert resp.status_code == 422


# ── Launch with mocked subprocess ────────────────────────────────────────────

def _valid_body(**overrides) -> dict:
    body = {"strategy": "momentum_long", "from": "2026-02-13", "to": "2026-05-31"}
    body.update(overrides)
    return body


def test_run_launches_subprocess_and_returns_job_id(client):
    mock_proc = MagicMock()
    mock_proc.pid = 11111
    with patch("subprocess.Popen", return_value=mock_proc):
        resp = client.post(f"{_BASE}/run", json=_valid_body())
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert "job_id" in data
    assert data["job_id"].startswith("wfo_")
    assert data["status"] == "running"


# ── FIDELITY GUARD (inviolable): no cache flag in the built cmd ────────────

def test_built_cmd_never_carries_cache_flag(client):
    """CLAUDE.md: 'Cribado NUNCA para PnL/WR'. WFO validates strategy PnL --
    it MUST run as fresh Replay Nautilus. Assert the assembled subprocess cmd
    contains no `--use-nautilus-cache` (nor any other cache token)."""
    captured_cmd = {}

    def fake_popen(cmd, **kwargs):
        captured_cmd["cmd"] = cmd
        proc = MagicMock()
        proc.pid = 22222
        return proc

    with patch("subprocess.Popen", side_effect=fake_popen):
        resp = client.post(f"{_BASE}/run", json=_valid_body(optimize=True, n_trials=5))
    assert resp.status_code == 200, resp.text

    cmd = captured_cmd["cmd"]
    assert "--use-nautilus-cache" not in cmd
    assert not any("cache" in str(tok).lower() for tok in cmd)
    # --output and --yes MUST be present (non-interactive, per-job scratch file)
    assert "--output" in cmd
    assert "--yes" in cmd
    # optimize params propagate when requested
    assert "--optimize" in cmd
    assert "--n-trials" in cmd


def test_spawn_raises_runtime_error_on_injected_cache_flag(client):
    """FIDELITY GUARD (fix 2): must be an explicit runtime `raise`, not
    `assert` -- `assert` is stripped under `python -O`, which would
    silently defeat the guard. Exercise `JobManager.spawn` directly with an
    injected cache-flag arg (bypassing the router, which never emits one
    itself) to prove the guard actually fires."""
    import asyncio

    import backend_nautilus.api.wfo_routes as wfo_mod

    async def _run():
        await wfo_mod._manager.spawn(
            cli_script=wfo_mod._CLI_SCRIPT,
            cmd_args=["--use-nautilus-cache"],
            output_filename_prefix="wfo",
            log_label="wfo",
        )

    with pytest.raises(RuntimeError, match="Cribado cache flag"):
        asyncio.run(_run())


def test_built_cmd_omits_optuna_flags_when_not_optimizing(client):
    captured_cmd = {}

    def fake_popen(cmd, **kwargs):
        captured_cmd["cmd"] = cmd
        proc = MagicMock()
        proc.pid = 22223
        return proc

    with patch("subprocess.Popen", side_effect=fake_popen):
        resp = client.post(f"{_BASE}/run", json=_valid_body())
    assert resp.status_code == 200, resp.text
    assert "--optimize" not in captured_cmd["cmd"]


# ── Status / result lifecycle ────────────────────────────────────────────────

def test_status_missing_job_returns_404(client):
    resp = client.get(f"{_BASE}/status/nonexistent_job_xyz")
    assert resp.status_code == 404


def test_result_missing_job_returns_404(client):
    resp = client.get(f"{_BASE}/result/nonexistent_job_xyz")
    assert resp.status_code == 404


def test_result_pending_job_returns_404(client):
    """GET /result/{job_id} for a job still running -> 404 (not ready)."""
    release = threading.Event()
    mock_proc = MagicMock()
    mock_proc.pid = 33333
    mock_proc.wait = MagicMock(side_effect=lambda: (release.wait(timeout=10), 0)[1])

    with patch("subprocess.Popen", return_value=mock_proc):
        run_resp = client.post(f"{_BASE}/run", json=_valid_body())
        job_id = run_resp.json()["job_id"]

    result_resp = client.get(f"{_BASE}/result/{job_id}")
    assert result_resp.status_code == 404

    release.set()


def test_job_lifecycle_run_status_result(client, tmp_path):
    """Full run -> status -> result lifecycle with a stubbed subprocess that
    writes a fake WfoReport JSON to the `--output` path itself (simulating
    what the real CLI does), then exits 0."""
    import backend_nautilus.api.wfo_routes as wfo_mod

    fake_report = {
        "schema_version": "familia_b_wfo/4",
        "verdict": "PASS",
        "oos_profitable_count": 3,
        "median_decay_pct": -0.1,
        "folds": [],
    }

    class _FakeProc:
        def __init__(self, output_path: str):
            self.pid = 44444
            self._output_path = output_path
            self._waited = False

        def wait(self):
            if not self._waited:
                self._waited = True
                with open(self._output_path, "w", encoding="utf-8") as fh:
                    json.dump(fake_report, fh)
            return 0

    def fake_popen(cmd, **kwargs):
        output_idx = cmd.index("--output")
        output_path = cmd[output_idx + 1]
        return _FakeProc(output_path)

    with patch("subprocess.Popen", side_effect=fake_popen):
        run_resp = client.post(f"{_BASE}/run", json=_valid_body())
        assert run_resp.status_code == 200, run_resp.text
        job_id = run_resp.json()["job_id"]

    deadline = time.time() + 10
    status = "running"
    while time.time() < deadline:
        status_resp = client.get(f"{_BASE}/status/{job_id}")
        assert status_resp.status_code == 200
        status = status_resp.json()["status"]
        if status != "running":
            break
        time.sleep(0.05)

    assert status == "done", f"job did not finish in time (last status={status})"

    result_resp = client.get(f"{_BASE}/result/{job_id}")
    assert result_resp.status_code == 200, result_resp.text
    data = result_resp.json()
    assert data["schema_version"] == "familia_b_wfo/4"
    assert data["verdict"] == "PASS"
    assert data["oos_profitable_count"] == 3


# ── Single-flight guard (fix 4): one running job per feed at a time ────────

def test_second_concurrent_run_returns_409(client):
    """While a WFO job is still `running`, a second POST /run on the same
    feed must be rejected with 409 (DoS hardening -- unbounded concurrent
    heavyweight replay subprocesses)."""
    release = threading.Event()
    mock_proc = MagicMock()
    mock_proc.pid = 66666
    mock_proc.wait = MagicMock(side_effect=lambda: (release.wait(timeout=10), 0)[1])

    with patch("subprocess.Popen", return_value=mock_proc):
        first_resp = client.post(f"{_BASE}/run", json=_valid_body())
        assert first_resp.status_code == 200, first_resp.text

        second_resp = client.post(f"{_BASE}/run", json=_valid_body())
        assert second_resp.status_code == 409

    release.set()


def test_run_after_terminal_job_is_not_409(client):
    """A DONE (terminal) job on the same feed must NOT block a subsequent
    POST /run -- the single-flight guard only protects against a job that is
    still `running`, never a finished one."""
    fake_report = {
        "schema_version": "familia_b_wfo/4",
        "verdict": "PASS",
        "oos_profitable_count": 1,
        "median_decay_pct": 0.0,
        "folds": [],
    }

    class _FakeProc:
        def __init__(self, output_path: str):
            self.pid = 77777
            self._output_path = output_path
            self._waited = False

        def wait(self):
            if not self._waited:
                self._waited = True
                with open(self._output_path, "w", encoding="utf-8") as fh:
                    json.dump(fake_report, fh)
            return 0

    def fake_popen(cmd, **kwargs):
        output_idx = cmd.index("--output")
        output_path = cmd[output_idx + 1]
        return _FakeProc(output_path)

    with patch("subprocess.Popen", side_effect=fake_popen):
        first_resp = client.post(f"{_BASE}/run", json=_valid_body())
        assert first_resp.status_code == 200, first_resp.text
        job_id = first_resp.json()["job_id"]

        deadline = time.time() + 10
        status = "running"
        while time.time() < deadline:
            status_resp = client.get(f"{_BASE}/status/{job_id}")
            status = status_resp.json()["status"]
            if status != "running":
                break
            time.sleep(0.05)
        assert status == "done", f"job did not finish in time (last status={status})"

        second_resp = client.post(f"{_BASE}/run", json=_valid_body())
        assert second_resp.status_code == 200, second_resp.text


def test_job_error_status_on_nonzero_exit(client):
    """A subprocess exiting non-zero flips status to 'error' with an
    error detail, never silently 'done'."""
    class _FakeFailProc:
        pid = 55555

        def wait(self):
            return 1

    with patch("subprocess.Popen", return_value=_FakeFailProc()):
        run_resp = client.post(f"{_BASE}/run", json=_valid_body())
        job_id = run_resp.json()["job_id"]

    deadline = time.time() + 10
    status = "running"
    while time.time() < deadline:
        status_resp = client.get(f"{_BASE}/status/{job_id}")
        status = status_resp.json()["status"]
        if status != "running":
            break
        time.sleep(0.05)

    assert status == "error"
    assert status_resp.json().get("returncode") == 1

    result_resp = client.get(f"{_BASE}/result/{job_id}")
    assert result_resp.status_code == 404
