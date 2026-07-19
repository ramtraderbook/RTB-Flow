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


# ── L-inf-api: +inf/NaN must be rejected at the API boundary (422) ─────────
# Standard JSON has no Infinity/NaN token, but pydantic coerces a numeric
# field from a STRING like "Infinity"/"NaN" -- this is exactly the shape a
# malformed body can smuggle a non-finite value through the strict-JSON
# wire format. `Field(ge=0)` alone lets both through (+inf/NaN satisfy
# `ge=0` under IEEE-754); the added `_validate_finite_nonneg_pct` closes it.

def test_run_infinite_slippage_pct_returns_422(client):
    body = {
        "strategy": "momentum_long",
        "from": "2026-02-13",
        "to": "2026-05-31",
        "slippage_pct": "Infinity",
    }
    resp = client.post(f"{_BASE}/run", json=body)
    assert resp.status_code == 422


def test_run_nan_fees_pct_returns_422(client):
    body = {
        "strategy": "momentum_long",
        "from": "2026-02-13",
        "to": "2026-05-31",
        "fees_pct": "NaN",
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


def test_fail_verdict_nonzero_exit_still_served(client, tmp_path):
    """REGRESSION: a WFO CLI that WROTE a valid report but exited non-zero
    because the VERDICT is FAIL (exit 1) / WARNING (exit 4) is a COMPLETED
    analysis, NOT a job failure. The job must be `done` and /result must serve
    the report so the UI renders the folds — never a bare `error` + 404.
    (A real abort exits 5 BEFORE writing output -> stays `error`, covered by
    test_job_error_status_on_nonzero_exit which writes no output.)"""
    fake_report = {
        "schema_version": "familia_b_wfo/4",
        "verdict": "FAIL",
        "oos_profitable_count": 0,
        "median_decay_pct": 0.0,
        "folds": [],
    }

    class _FakeFailVerdictProc:
        def __init__(self, output_path: str):
            self.pid = 44445
            self._output_path = output_path
            self._waited = False

        def wait(self):
            if not self._waited:
                self._waited = True
                with open(self._output_path, "w", encoding="utf-8") as fh:
                    json.dump(fake_report, fh)
            return 1  # FAIL verdict exit code (NOT an abort=5)

    def fake_popen(cmd, **kwargs):
        output_idx = cmd.index("--output")
        return _FakeFailVerdictProc(cmd[output_idx + 1])

    with patch("subprocess.Popen", side_effect=fake_popen):
        run_resp = client.post(f"{_BASE}/run", json=_valid_body())
        assert run_resp.status_code == 200, run_resp.text
        job_id = run_resp.json()["job_id"]

    deadline = time.time() + 10
    status = "running"
    while time.time() < deadline:
        status_resp = client.get(f"{_BASE}/status/{job_id}")
        status = status_resp.json()["status"]
        if status != "running":
            break
        time.sleep(0.05)

    assert status == "done", f"FAIL-verdict job should be done, got {status}"
    assert status_resp.json().get("returncode") == 1

    result_resp = client.get(f"{_BASE}/result/{job_id}")
    assert result_resp.status_code == 200, result_resp.text
    assert result_resp.json()["verdict"] == "FAIL"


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


# ── ENTREGA 2: config fields (slippage_pct / fees_pct / fitness_metric /
# min_trades) reach the argv with defaults and explicit values ───────────────


def _capture_cmd(client, body):
    captured: dict = {}

    def fake_popen(cmd, **kwargs):
        captured["cmd"] = cmd
        proc = MagicMock()
        proc.pid = 88001
        return proc

    with patch("subprocess.Popen", side_effect=fake_popen):
        resp = client.post(f"{_BASE}/run", json=body)
    assert resp.status_code == 200, resp.text
    return captured["cmd"]


def _arg_after(cmd, flag):
    return cmd[cmd.index(flag) + 1]


def test_slippage_and_fees_defaults_reach_argv(client):
    """slippage_pct/fees_pct apply ALWAYS (not only under --optimize) with
    their defaults when omitted."""
    cmd = _capture_cmd(client, _valid_body())
    assert _arg_after(cmd, "--slippage-pct") == "0.01"
    assert _arg_after(cmd, "--fees-pct") == "0.055"


def test_slippage_and_fees_explicit_reach_argv(client):
    cmd = _capture_cmd(client, _valid_body(slippage_pct=0.02, fees_pct=0.07))
    assert _arg_after(cmd, "--slippage-pct") == "0.02"
    assert _arg_after(cmd, "--fees-pct") == "0.07"


def test_fitness_metric_and_min_trades_reach_argv_when_optimizing(client):
    cmd = _capture_cmd(
        client, _valid_body(optimize=True, fitness_metric="calmar_ratio", min_trades=8)
    )
    assert _arg_after(cmd, "--fitness-metric") == "calmar_ratio"
    assert _arg_after(cmd, "--min-trades") == "8"


def test_fitness_metric_and_min_trades_omitted_when_not_optimizing(client):
    """These two only make sense for the optimizer — omitted from the argv on
    a fixed-param run (matches the CLI's --optimize-gated wiring)."""
    cmd = _capture_cmd(client, _valid_body())
    assert "--fitness-metric" not in cmd
    assert "--min-trades" not in cmd


def test_fitness_metric_default_reaches_argv_when_optimizing(client):
    cmd = _capture_cmd(client, _valid_body(optimize=True))
    assert _arg_after(cmd, "--fitness-metric") == "sharpe_ratio"
    assert _arg_after(cmd, "--min-trades") == "5"


def test_invalid_fitness_metric_returns_422(client):
    """fitness_metric is a Literal — an unknown value is rejected (422) at the
    boundary instead of reaching the subprocess and failing argparse."""
    resp = client.post(f"{_BASE}/run", json=_valid_body(fitness_metric="bogus_metric"))
    assert resp.status_code == 422


def test_min_trades_below_1_returns_422(client):
    resp = client.post(f"{_BASE}/run", json=_valid_body(min_trades=0))
    assert resp.status_code == 422


# ── ENTREGA 3: cancel + list jobs ────────────────────────────────────────────


def test_cancel_running_job_marks_cancelled(client):
    release = threading.Event()
    mock_proc = MagicMock()
    mock_proc.pid = 88101
    mock_proc.wait = MagicMock(side_effect=lambda: (release.wait(timeout=10), 0)[1])
    try:
        with patch("subprocess.Popen", return_value=mock_proc):
            run_resp = client.post(f"{_BASE}/run", json=_valid_body())
            job_id = run_resp.json()["job_id"]

        cancel_resp = client.post(f"{_BASE}/cancel/{job_id}")
        assert cancel_resp.status_code == 200, cancel_resp.text
        assert cancel_resp.json()["status"] == "cancelled"
        assert mock_proc.terminate.called

        status_resp = client.get(f"{_BASE}/status/{job_id}")
        assert status_resp.json()["status"] == "cancelled"
    finally:
        release.set()


def test_cancel_idempotent_and_frees_single_flight(client):
    """Cancelling a running job is terminal, so a NEW run afterwards must not
    be blocked by the single-flight 409 guard."""
    release = threading.Event()
    mock_proc = MagicMock()
    mock_proc.pid = 88102
    mock_proc.wait = MagicMock(side_effect=lambda: (release.wait(timeout=10), 0)[1])
    try:
        with patch("subprocess.Popen", return_value=mock_proc):
            job_id = client.post(f"{_BASE}/run", json=_valid_body()).json()["job_id"]
            client.post(f"{_BASE}/cancel/{job_id}")
            # Idempotent second cancel.
            again = client.post(f"{_BASE}/cancel/{job_id}")
            assert again.status_code == 200
            assert again.json()["status"] == "cancelled"
            # Single-flight freed: a new run is accepted, not 409.
            new_resp = client.post(f"{_BASE}/run", json=_valid_body())
            assert new_resp.status_code == 200
    finally:
        release.set()


def test_cancel_missing_job_returns_404(client):
    resp = client.post(f"{_BASE}/cancel/nonexistent_job_xyz")
    assert resp.status_code == 404


def test_list_jobs_reflects_metadata_and_cancel(client):
    release = threading.Event()
    mock_proc = MagicMock()
    mock_proc.pid = 88103
    mock_proc.wait = MagicMock(side_effect=lambda: (release.wait(timeout=10), 0)[1])
    try:
        with patch("subprocess.Popen", return_value=mock_proc):
            job_id = client.post(f"{_BASE}/run", json=_valid_body()).json()["job_id"]

        jobs = client.get(f"{_BASE}/jobs").json()
        assert len(jobs) == 1
        assert jobs[0]["job_id"] == job_id
        assert jobs[0]["status"] == "running"
        assert jobs[0]["strategy"] == "momentum_long"
        assert jobs[0]["from"] == "2026-02-13"
        assert "created_at" in jobs[0]

        client.post(f"{_BASE}/cancel/{job_id}")
        jobs_after = client.get(f"{_BASE}/jobs").json()
        assert jobs_after[0]["status"] == "cancelled"
        assert jobs_after[0]["ended_at"] is not None
    finally:
        release.set()
