"""Tests for backend_nautilus/api/scenarios_routes.py (Paso 6C).

Smoke tests using FastAPI TestClient (httpx under the hood). Mirrors
`backend_nautilus/tests/test_robustness_api.py` / `test_wfo_routes.py`'s
structure and mocking conventions -- the subprocess is always stubbed, no
real Nautilus replay is launched.

Run:
    pytest backend_nautilus/tests/test_scenarios_routes.py -v
"""
from __future__ import annotations

import json
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

pytest.importorskip("fastapi")

_BASE = "/api/robustness/scenarios"


def _make_test_app():
    from fastapi import FastAPI
    from backend_nautilus.api.scenarios_routes import router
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
    job dict -- the module-level `_manager` singleton is shared across
    tests otherwise."""
    import backend_nautilus.api.scenarios_routes as scen_mod

    results_root = tmp_path / "results"
    results_root.mkdir()
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()

    with (
        patch.object(scen_mod._manager, "results_root", results_root),
        patch.object(scen_mod._manager, "logs_dir", logs_dir),
    ):
        scen_mod._manager.jobs.clear()
        yield
        scen_mod._manager.jobs.clear()


def _valid_body(**overrides) -> dict:
    body = {"strategy": "momentum_long", "from": "2026-03-01", "to": "2026-03-15"}
    body.update(overrides)
    return body


# ── Honesty guard: strategy/from/to REQUIRED at the API boundary ───────────

def test_run_without_strategy_returns_422(client):
    resp = client.post(f"{_BASE}/run", json={"from": "2026-03-01", "to": "2026-03-15"})
    assert resp.status_code == 422


def test_run_without_from_returns_422(client):
    resp = client.post(f"{_BASE}/run", json={"strategy": "momentum_long", "to": "2026-03-15"})
    assert resp.status_code == 422


def test_run_without_to_returns_422(client):
    resp = client.post(f"{_BASE}/run", json={"strategy": "momentum_long", "from": "2026-03-01"})
    assert resp.status_code == 422


def test_run_invalid_fee_multiplier_returns_422(client):
    resp = client.post(f"{_BASE}/run", json=_valid_body(fee_multiplier=0))
    assert resp.status_code == 422


def test_run_invalid_slippage_multiplier_returns_422(client):
    resp = client.post(f"{_BASE}/run", json=_valid_body(slippage_multiplier=-1))
    assert resp.status_code == 422


# ── Security: `strategy` path-traversal + numeric field guards ─────────────
# `strategy` is forwarded verbatim into a `--strategy <value>` CLI arg that
# `scripts/run_scenarios_nautilus.py` joins into a filesystem path with no
# traversal check -- the API boundary MUST reject unsafe values (422)
# before they ever reach the subprocess (judgment-day security finding).

def test_run_strategy_path_traversal_returns_422(client):
    resp = client.post(
        f"{_BASE}/run",
        json=_valid_body(strategy="../../../../etc/passwd"),
    )
    assert resp.status_code == 422


def test_run_strategy_with_slash_returns_422(client):
    resp = client.post(f"{_BASE}/run", json=_valid_body(strategy="sub/dir"))
    assert resp.status_code == 422


def test_run_non_positive_capital_returns_422(client):
    resp = client.post(f"{_BASE}/run", json=_valid_body(capital=0))
    assert resp.status_code == 422


def test_run_non_positive_leverage_returns_422(client):
    resp = client.post(f"{_BASE}/run", json=_valid_body(leverage=0))
    assert resp.status_code == 422


def test_run_negative_fees_pct_returns_422(client):
    resp = client.post(f"{_BASE}/run", json=_valid_body(fees_pct=-0.1))
    assert resp.status_code == 422


# ── L-inf-api: +inf/NaN must be rejected at the API boundary (422) ─────────
# Standard JSON has no Infinity/NaN token, but pydantic coerces a numeric
# field from a STRING like "Infinity"/"NaN" -- this is exactly the shape a
# malformed body can smuggle a non-finite value through the strict-JSON
# wire format. `Field(ge=0)`/`Field(gt=0)` alone let both through (+inf/NaN
# satisfy IEEE-754 comparisons); the added `_validate_finite` closes it.
# `run_scenarios_nautilus.py` has no isfinite guard of its own, so this is
# the ONLY finite-value guard in this path.

def test_run_infinite_slippage_pct_returns_422(client):
    resp = client.post(f"{_BASE}/run", json=_valid_body(slippage_pct="Infinity"))
    assert resp.status_code == 422


def test_run_nan_fees_pct_returns_422(client):
    resp = client.post(f"{_BASE}/run", json=_valid_body(fees_pct="NaN"))
    assert resp.status_code == 422


def test_run_infinite_fee_multiplier_returns_422(client):
    resp = client.post(f"{_BASE}/run", json=_valid_body(fee_multiplier="Infinity"))
    assert resp.status_code == 422


# ── Launch with mocked subprocess ────────────────────────────────────────────

def test_run_launches_subprocess_and_returns_job_id(client):
    mock_proc = MagicMock()
    mock_proc.pid = 11112
    with patch("subprocess.Popen", return_value=mock_proc):
        resp = client.post(f"{_BASE}/run", json=_valid_body())
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert "job_id" in data
    assert data["job_id"].startswith("scen_")
    assert data["status"] == "running"


# ── FIDELITY GUARD (inviolable): no cache flag in the built cmd ────────────

def test_built_cmd_never_carries_cache_flag(client):
    """CLAUDE.md: 'Cribado NUNCA para PnL/WR'. Scenarios validate strategy
    PnL under stress -- must run as fresh Replay Nautilus. Assert the
    assembled subprocess cmd contains no `--use-nautilus-cache` (nor any
    other cache token)."""
    captured_cmd = {}

    def fake_popen(cmd, **kwargs):
        captured_cmd["cmd"] = cmd
        proc = MagicMock()
        proc.pid = 22224
        return proc

    with patch("subprocess.Popen", side_effect=fake_popen):
        resp = client.post(f"{_BASE}/run", json=_valid_body())
    assert resp.status_code == 200, resp.text

    cmd = captured_cmd["cmd"]
    assert "--use-nautilus-cache" not in cmd
    assert not any("cache" in str(tok).lower() for tok in cmd)
    assert "--output" in cmd
    assert "--yes" in cmd


def test_spawn_raises_runtime_error_on_injected_cache_flag(client):
    """FIDELITY GUARD (fix 2): must be an explicit runtime `raise`, not
    `assert` -- `assert` is stripped under `python -O`, which would
    silently defeat the guard. Exercise `JobManager.spawn` directly with an
    injected cache-flag arg (bypassing the router, which never emits one
    itself) to prove the guard actually fires."""
    import asyncio

    import backend_nautilus.api.scenarios_routes as scen_mod

    async def _run():
        await scen_mod._manager.spawn(
            cli_script=scen_mod._CLI_SCRIPT,
            cmd_args=["--use-nautilus-cache"],
            output_filename_prefix="scenarios",
            log_label="scenarios",
        )

    with pytest.raises(RuntimeError, match="Cribado cache flag"):
        asyncio.run(_run())


# ── Status / result lifecycle ────────────────────────────────────────────────

def test_status_missing_job_returns_404(client):
    resp = client.get(f"{_BASE}/status/nonexistent_job_xyz")
    assert resp.status_code == 404


def test_result_missing_job_returns_404(client):
    resp = client.get(f"{_BASE}/result/nonexistent_job_xyz")
    assert resp.status_code == 404


def test_result_pending_job_returns_404(client):
    release = threading.Event()
    mock_proc = MagicMock()
    mock_proc.pid = 33334
    mock_proc.wait = MagicMock(side_effect=lambda: (release.wait(timeout=10), 0)[1])

    with patch("subprocess.Popen", return_value=mock_proc):
        run_resp = client.post(f"{_BASE}/run", json=_valid_body())
        job_id = run_resp.json()["job_id"]

    result_resp = client.get(f"{_BASE}/result/{job_id}")
    assert result_resp.status_code == 404

    release.set()


# ── promotion_gate passthrough (design.md decision D: advisory, unread) ────

def test_result_promotion_gate_passes_through_untouched(client):
    """The endpoint must serve `promotion_gate` (and the rest of the
    ScenarioReport) exactly as emitted by the CLI -- it must not
    interpret, recompute, or strip it."""
    fake_report = {
        "schema_version": "scenarios/2",
        "promotion_gate": "REJECT",
        "passed_count": 1,
        "failed_count": 3,
        "inconclusive": False,
        "scenarios": [
            {"name": "fee_shock", "passed": False, "sign_flipped": True},
        ],
    }

    class _FakeProc:
        def __init__(self, output_path: str):
            self.pid = 44445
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
        return _FakeProc(cmd[output_idx + 1])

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
    assert status == "done"

    result_resp = client.get(f"{_BASE}/result/{job_id}")
    assert result_resp.status_code == 200, result_resp.text
    data = result_resp.json()
    assert data["promotion_gate"] == "REJECT"
    assert data["passed_count"] == 1
    assert data["failed_count"] == 3
    assert data["scenarios"][0]["sign_flipped"] is True


# ── Single-flight guard (fix 4): one running job per feed at a time ────────

def test_second_concurrent_run_returns_409(client):
    """While a Scenario job is still `running`, a second POST /run on the
    same feed must be rejected with 409 (DoS hardening -- unbounded
    concurrent heavyweight replay subprocesses)."""
    release = threading.Event()
    mock_proc = MagicMock()
    mock_proc.pid = 66667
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
        "schema_version": "scenarios/2",
        "promotion_gate": "PASS",
        "passed_count": 4,
        "failed_count": 0,
        "inconclusive": False,
        "scenarios": [],
    }

    class _FakeProc:
        def __init__(self, output_path: str):
            self.pid = 77778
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
        return _FakeProc(cmd[output_idx + 1])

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
    class _FakeFailProc:
        pid = 55556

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


# ── ENTREGA 2: fee_multiplier / slippage_multiplier reach the argv ──────────


def _capture_cmd(client, body):
    captured: dict = {}

    def fake_popen(cmd, **kwargs):
        captured["cmd"] = cmd
        proc = MagicMock()
        proc.pid = 88201
        return proc

    with patch("subprocess.Popen", side_effect=fake_popen):
        resp = client.post(f"{_BASE}/run", json=body)
    assert resp.status_code == 200, resp.text
    return captured["cmd"]


def _arg_after(cmd, flag):
    return cmd[cmd.index(flag) + 1]


def test_multiplier_defaults_reach_argv(client):
    cmd = _capture_cmd(client, _valid_body())
    assert _arg_after(cmd, "--fee-multiplier") == "2.0"
    assert _arg_after(cmd, "--slippage-multiplier") == "5.0"


def test_multiplier_explicit_reach_argv(client):
    cmd = _capture_cmd(client, _valid_body(fee_multiplier=3.5, slippage_multiplier=8.0))
    assert _arg_after(cmd, "--fee-multiplier") == "3.5"
    assert _arg_after(cmd, "--slippage-multiplier") == "8.0"


# ── ENTREGA 3: cancel + list jobs ────────────────────────────────────────────


def test_cancel_running_job_marks_cancelled(client):
    release = threading.Event()
    mock_proc = MagicMock()
    mock_proc.pid = 88301
    mock_proc.wait = MagicMock(side_effect=lambda: (release.wait(timeout=10), 0)[1])
    try:
        with patch("subprocess.Popen", return_value=mock_proc):
            job_id = client.post(f"{_BASE}/run", json=_valid_body()).json()["job_id"]

        cancel_resp = client.post(f"{_BASE}/cancel/{job_id}")
        assert cancel_resp.status_code == 200, cancel_resp.text
        assert cancel_resp.json()["status"] == "cancelled"
        assert mock_proc.terminate.called

        status_resp = client.get(f"{_BASE}/status/{job_id}")
        assert status_resp.json()["status"] == "cancelled"
    finally:
        release.set()


def test_cancel_idempotent_and_frees_single_flight(client):
    release = threading.Event()
    mock_proc = MagicMock()
    mock_proc.pid = 88302
    mock_proc.wait = MagicMock(side_effect=lambda: (release.wait(timeout=10), 0)[1])
    try:
        with patch("subprocess.Popen", return_value=mock_proc):
            job_id = client.post(f"{_BASE}/run", json=_valid_body()).json()["job_id"]
            client.post(f"{_BASE}/cancel/{job_id}")
            again = client.post(f"{_BASE}/cancel/{job_id}")
            assert again.status_code == 200
            assert again.json()["status"] == "cancelled"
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
    mock_proc.pid = 88303
    mock_proc.wait = MagicMock(side_effect=lambda: (release.wait(timeout=10), 0)[1])
    try:
        with patch("subprocess.Popen", return_value=mock_proc):
            job_id = client.post(f"{_BASE}/run", json=_valid_body()).json()["job_id"]

        jobs = client.get(f"{_BASE}/jobs").json()
        assert len(jobs) == 1
        assert jobs[0]["job_id"] == job_id
        assert jobs[0]["status"] == "running"
        assert jobs[0]["strategy"] == "momentum_long"
        assert "created_at" in jobs[0]

        client.post(f"{_BASE}/cancel/{job_id}")
        jobs_after = client.get(f"{_BASE}/jobs").json()
        assert jobs_after[0]["status"] == "cancelled"
        assert jobs_after[0]["ended_at"] is not None
    finally:
        release.set()
