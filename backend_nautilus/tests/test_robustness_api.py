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


# ── GROUP E2 (judgment-day round 3) — n_resamples/n_permutations >= 1 ────────


def test_run_n_resamples_zero_returns_422(client):
    """n_resamples=0 used to reach `np.percentile` on an empty distribution
    downstream (IndexError), instead of being rejected at the API boundary."""
    body = {"source_dir": FIXTURE_DIR, "n_trials": 10, "n_resamples": 0}
    resp = client.post(f"{_BASE}/run", json=body)
    assert resp.status_code == 422


def test_run_n_permutations_zero_returns_422(client):
    body = {"source_dir": FIXTURE_DIR, "n_trials": 10, "n_permutations": 0}
    resp = client.post(f"{_BASE}/run", json=body)
    assert resp.status_code == 422


def test_run_n_resamples_negative_returns_422(client):
    body = {"source_dir": FIXTURE_DIR, "n_trials": 10, "n_resamples": -5}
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
        patch.object(routes_mod, "_RESULTS_ROOT", os.path.dirname(FIXTURE_DIR)),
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
        patch.object(routes_mod, "_RESULTS_ROOT", os.path.dirname(FIXTURE_DIR)),
        patch("subprocess.Popen", return_value=mock_proc) as mock_popen,
    ):
        body = {"source_dir": FIXTURE_DIR, "n_trials": 10}
        resp = client.post(f"{_BASE}/run", json=body)
        assert resp.status_code == 200, resp.text

    assert mock_popen.called
    _, kwargs = mock_popen.call_args
    expected_flags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
    assert kwargs.get("creationflags") == expected_flags


# ── D1 (judgment-day round 2): source_dir scoped to a results root ──────────

def test_run_source_dir_outside_results_root_returns_400(client, tmp_path):
    """A source_dir that resolves outside the configured results root must be
    rejected (400) — otherwise the endpoint is an arbitrary-directory read
    (any isdir-passing path on the host would be accepted)."""
    import backend_nautilus.api.robustness_routes as routes_mod

    results_root = tmp_path / "results"
    results_root.mkdir()
    outside_dir = tmp_path / "outside" / "not_a_result"
    outside_dir.mkdir(parents=True)

    with patch.object(routes_mod, "_RESULTS_ROOT", str(results_root)):
        body = {"source_dir": str(outside_dir), "n_trials": 10}
        resp = client.post(f"{_BASE}/run", json=body)
        assert resp.status_code == 400
        assert "results" in resp.json()["detail"].lower()


def test_run_source_dir_inside_results_root_is_allowed(client, tmp_path):
    """A source_dir genuinely under the configured results root must still
    launch normally (no false-positive rejection)."""
    import backend_nautilus.api.robustness_routes as routes_mod

    results_root = tmp_path / "results"
    inside_dir = results_root / "nautilus_run_1"
    inside_dir.mkdir(parents=True)

    mock_proc = MagicMock()
    mock_proc.pid = 54399

    with (
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch.object(routes_mod, "_RESULTS_ROOT", str(results_root)),
        patch("subprocess.Popen", return_value=mock_proc),
    ):
        body = {"source_dir": str(inside_dir), "n_trials": 10}
        resp = client.post(f"{_BASE}/run", json=body)
        assert resp.status_code == 200, resp.text


# ── D1 (judgment-day round 2): per-job output filenames, no cross-job mixup ─

def test_two_concurrent_same_source_dir_jobs_get_distinct_output_files(client, tmp_path):
    """Two runs launched against the SAME source_dir must never write/read
    the same robustness.json — otherwise one job's poll can return the
    other job's result. Per-job output filenames remove the collision
    entirely (no locking/409 needed)."""
    import backend_nautilus.api.robustness_routes as routes_mod

    results_root = tmp_path / "results"
    source_dir = results_root / "nautilus_run_shared"
    source_dir.mkdir(parents=True)

    mock_proc = MagicMock()
    mock_proc.pid = 54400

    with (
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch.object(routes_mod, "_RESULTS_ROOT", str(results_root)),
        patch("subprocess.Popen", return_value=mock_proc),
    ):
        body = {"source_dir": str(source_dir), "n_trials": 10}
        resp_a = client.post(f"{_BASE}/run", json=body)
        resp_b = client.post(f"{_BASE}/run", json=body)

    assert resp_a.status_code == 200 and resp_b.status_code == 200
    job_a = routes_mod._JOBS[resp_a.json()["job_id"]]
    job_b = routes_mod._JOBS[resp_b.json()["job_id"]]
    assert job_a.output_path != job_b.output_path
    assert str(job_a.job_id) in str(job_a.output_path)
    assert str(job_b.job_id) in str(job_b.output_path)


# ── D2 (judgment-day round 2): log fh closed when Popen fails ───────────────

def test_log_file_handle_closed_when_popen_raises(client, tmp_path):
    """If `subprocess.Popen` raises, the log file handle opened just before
    it must still be closed on the error path — previously only `_watch`'s
    `finally` closed it, but `_watch` is never scheduled when Popen itself
    fails, leaking the handle."""
    import backend_nautilus.api.robustness_routes as routes_mod

    with (
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch.object(routes_mod, "_RESULTS_ROOT", os.path.dirname(FIXTURE_DIR)),
        patch("subprocess.Popen", side_effect=OSError("boom: no such executable")),
    ):
        body = {"source_dir": FIXTURE_DIR, "n_trials": 10}
        resp = client.post(f"{_BASE}/run", json=body)
        assert resp.status_code == 500

    log_files = list(tmp_path.glob("robustness_*.log"))
    assert len(log_files) == 1
    # On Windows, an unclosed file handle would keep the file locked against
    # deletion/rename — round-tripping through a rename is a reliable cross
    # platform way to assert the handle was actually released.
    renamed = log_files[0].with_suffix(".closed")
    log_files[0].rename(renamed)
    assert renamed.exists()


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
        patch.object(routes_mod, "_RESULTS_ROOT", os.path.dirname(FIXTURE_DIR)),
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
    writes robustness.json into a dedicated jobs scratch dir under the
    results root — FIX 5, judgment-day round 2 re-judge — never into the
    tracked fixture itself, and never accumulating inside source_dir):
    launch, poll status until done, retrieve result, spot-check
    montecarlo/overfit_stats/whatif keys are present (spec scenario 'Launch,
    poll, and retrieve a run')."""
    import shutil

    import backend_nautilus.api.robustness_routes as routes_mod

    source_dir = tmp_path / "source"
    shutil.copytree(FIXTURE_DIR, source_dir)

    with (
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch.object(routes_mod, "_RESULTS_ROOT", str(tmp_path)),
    ):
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


# ── FIX 3 (judgment-day round 2 re-judge): use the resolved path, not the
# raw request string, downstream of the scope check (TOCTOU hardening) ───────

def test_run_uses_resolved_path_for_output_and_subprocess_input(client, tmp_path):
    """Both `job.output_path` and the subprocess `--input` argv must be
    derived from the REALPATH validated by the scope check, never the raw
    `source_dir` string re-used after the check — otherwise a symlink/
    junction swap between check and use could escape the results root."""
    import backend_nautilus.api.robustness_routes as routes_mod

    results_root = tmp_path / "results"
    source_dir = results_root / "nautilus_run_a"
    source_dir.mkdir(parents=True)

    captured_cmd = {}

    def fake_popen(cmd, **kwargs):
        captured_cmd["cmd"] = cmd
        proc = MagicMock()
        proc.pid = 12345
        return proc

    with (
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch.object(routes_mod, "_RESULTS_ROOT", str(results_root)),
        patch("subprocess.Popen", side_effect=fake_popen),
    ):
        body = {"source_dir": str(source_dir), "n_trials": 10}
        resp = client.post(f"{_BASE}/run", json=body)
        assert resp.status_code == 200, resp.text
        job_id = resp.json()["job_id"]

    job = routes_mod._JOBS[job_id]
    resolved_source = os.path.realpath(str(source_dir))
    input_idx = captured_cmd["cmd"].index("--input")
    assert captured_cmd["cmd"][input_idx + 1] == resolved_source
    assert job.source_dir == resolved_source


# ── FIX 5 (judgment-day round 2 re-judge): per-job JSONs go to a dedicated
# scratch dir, never accumulate inside the audited source results dir ───────

def test_robustness_job_outputs_write_to_scratch_dir_not_source_dir(client, tmp_path):
    """Two jobs against the same source_dir must write distinct files under
    a `_robustness_jobs` scratch dir (under the results root), and the
    audited `source_dir` itself must remain free of per-job JSON files."""
    import backend_nautilus.api.robustness_routes as routes_mod

    results_root = tmp_path / "results"
    source_dir = results_root / "nautilus_run_shared"
    source_dir.mkdir(parents=True)

    mock_proc = MagicMock()
    mock_proc.pid = 54401

    with (
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch.object(routes_mod, "_RESULTS_ROOT", str(results_root)),
        patch("subprocess.Popen", return_value=mock_proc),
    ):
        body = {"source_dir": str(source_dir), "n_trials": 10}
        resp_a = client.post(f"{_BASE}/run", json=body)
        resp_b = client.post(f"{_BASE}/run", json=body)

    assert resp_a.status_code == 200 and resp_b.status_code == 200
    job_a = routes_mod._JOBS[resp_a.json()["job_id"]]
    job_b = routes_mod._JOBS[resp_b.json()["job_id"]]

    scratch_dir = results_root / "_robustness_jobs"
    assert job_a.output_path.parent == scratch_dir
    assert job_b.output_path.parent == scratch_dir
    assert job_a.output_path != job_b.output_path

    # The audited source_dir itself must not have received any per-job file.
    assert list(source_dir.iterdir()) == []


# ── GROUP H1 (judgment-day round 3): _prune_jobs must delete orphaned files ──


def test_prune_jobs_deletes_orphaned_output_and_log_files(tmp_path):
    """`_prune_jobs` used to only pop the evicted job from the `_JOBS` dict —
    the `robustness_<job_id>.json` and `.log` files on disk were left behind
    as orphans forever. Evicting a job must also delete its files."""
    import backend_nautilus.api.robustness_routes as routes_mod

    routes_mod._JOBS.clear()
    scratch_dir = tmp_path / "_robustness_jobs"
    scratch_dir.mkdir(parents=True)
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()

    jobs = []
    for i in range(routes_mod._JOBS_MAX_KEEP + 5):
        job = routes_mod._RobustnessJob(
            job_id=f"rob_test_{i}",
            source_dir=str(tmp_path),
            n_trials=10,
            seed=42,
            n_resamples=100,
            n_permutations=100,
            capital=None,
        )
        job.status = "done"
        job.started_at = float(i)
        job.output_path = scratch_dir / f"robustness_{job.job_id}.json"
        job.log_path = logs_dir / f"robustness_{job.job_id}.log"
        job.output_path.write_text("{}", encoding="utf-8")
        job.log_path.write_text("log", encoding="utf-8")
        routes_mod._JOBS[job.job_id] = job
        jobs.append(job)

    try:
        routes_mod._prune_jobs()

        remaining_ids = set(routes_mod._JOBS.keys())
        assert len(remaining_ids) == routes_mod._JOBS_MAX_KEEP

        evicted = [j for j in jobs if j.job_id not in remaining_ids]
        assert len(evicted) == 5
        for job in evicted:
            assert not job.output_path.exists()
            assert not job.log_path.exists()

        kept = [j for j in jobs if j.job_id in remaining_ids]
        for job in kept:
            assert job.output_path.exists()
            assert job.log_path.exists()
    finally:
        routes_mod._JOBS.clear()


def test_prune_jobs_evicts_cancelled_jobs_too(tmp_path):
    """`cancelled` is a terminal status (via POST /cancel) but used to be
    excluded from `_prune_jobs`'s eviction-candidate filter (only "done"/
    "error" were considered) — cancelled jobs accumulated without bound,
    defeating the `_JOBS_MAX_KEEP` cap. Must be evicted like any other
    terminal job once the cap is exceeded."""
    import backend_nautilus.api.robustness_routes as routes_mod

    routes_mod._JOBS.clear()
    scratch_dir = tmp_path / "_robustness_jobs"
    scratch_dir.mkdir(parents=True)
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()

    jobs = []
    for i in range(routes_mod._JOBS_MAX_KEEP + 5):
        job = routes_mod._RobustnessJob(
            job_id=f"rob_cancelled_{i}",
            source_dir=str(tmp_path),
            n_trials=10,
            seed=42,
            n_resamples=100,
            n_permutations=100,
            capital=None,
        )
        job.status = "cancelled"
        job.started_at = float(i)
        job.output_path = scratch_dir / f"robustness_{job.job_id}.json"
        job.log_path = logs_dir / f"robustness_{job.job_id}.log"
        job.output_path.write_text("{}", encoding="utf-8")
        job.log_path.write_text("log", encoding="utf-8")
        routes_mod._JOBS[job.job_id] = job
        jobs.append(job)

    try:
        routes_mod._prune_jobs()

        remaining_ids = set(routes_mod._JOBS.keys())
        assert len(remaining_ids) == routes_mod._JOBS_MAX_KEEP

        evicted = [j for j in jobs if j.job_id not in remaining_ids]
        assert len(evicted) == 5
        for job in evicted:
            assert not job.output_path.exists()
            assert not job.log_path.exists()
    finally:
        routes_mod._JOBS.clear()


# ── ENTREGA 1: granular analysis selection (--analyses) ─────────────────────


def _capture_popen():
    """Returns (fake_popen, captured) where captured['cmd'] holds the argv."""
    captured: dict = {}

    def fake_popen(cmd, **kwargs):
        captured["cmd"] = cmd
        proc = MagicMock()
        proc.pid = 90001
        return proc

    return fake_popen, captured


def test_run_unknown_analysis_name_returns_422(client):
    """An unknown analysis name is rejected at the API boundary (422), never
    left to explode the subprocess."""
    body = {"source_dir": FIXTURE_DIR, "n_trials": 10, "analyses": ["bootstrap", "bogus"]}
    resp = client.post(f"{_BASE}/run", json=body)
    assert resp.status_code == 422
    assert "bogus" in resp.text


def test_run_empty_analyses_list_returns_422(client):
    """An explicit empty analyses list is rejected (422) — distinct from
    omitting the field (which means all five)."""
    body = {"source_dir": FIXTURE_DIR, "n_trials": 10, "analyses": []}
    resp = client.post(f"{_BASE}/run", json=body)
    assert resp.status_code == 422


def test_run_valid_analyses_subset_reaches_argv(client, tmp_path):
    """A valid subset is forwarded as `--analyses bootstrap,montecarlo`."""
    import backend_nautilus.api.robustness_routes as routes_mod

    fake_popen, captured = _capture_popen()
    with (
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch.object(routes_mod, "_RESULTS_ROOT", os.path.dirname(FIXTURE_DIR)),
        patch("subprocess.Popen", side_effect=fake_popen),
    ):
        body = {"source_dir": FIXTURE_DIR, "analyses": ["bootstrap", "montecarlo"]}
        resp = client.post(f"{_BASE}/run", json=body)
        assert resp.status_code == 200, resp.text

    cmd = captured["cmd"]
    idx = cmd.index("--analyses")
    assert cmd[idx + 1] == "bootstrap,montecarlo"


def test_run_n_trials_omitted_when_dsr_deselected_returns_200_and_no_flag(client, tmp_path):
    """DSR NOT in the selection -> n_trials may be omitted (200), and the
    subprocess argv must NOT carry a `--n-trials` flag."""
    import backend_nautilus.api.robustness_routes as routes_mod

    fake_popen, captured = _capture_popen()
    with (
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch.object(routes_mod, "_RESULTS_ROOT", os.path.dirname(FIXTURE_DIR)),
        patch("subprocess.Popen", side_effect=fake_popen),
    ):
        body = {"source_dir": FIXTURE_DIR, "analyses": ["bootstrap", "montecarlo", "pbo", "whatif"]}
        resp = client.post(f"{_BASE}/run", json=body)
        assert resp.status_code == 200, resp.text

    assert "--n-trials" not in captured["cmd"]
    assert "--analyses" in captured["cmd"]


def test_run_n_trials_required_when_dsr_explicitly_selected_returns_422(client):
    """DSR explicitly in the selection without n_trials -> 422, and the error
    must name DSR (honesty guard, stats/dsr.py REGLA DE ORO)."""
    body = {"source_dir": FIXTURE_DIR, "analyses": ["dsr", "bootstrap"]}
    resp = client.post(f"{_BASE}/run", json=body)
    assert resp.status_code == 422
    assert "dsr" in resp.text.lower()


def test_run_n_trials_below_2_with_dsr_deselected_still_422(client):
    """n_trials<2 is ALWAYS an error even when DSR is not selected (a present
    value must be valid)."""
    body = {"source_dir": FIXTURE_DIR, "n_trials": 1, "analyses": ["bootstrap"]}
    resp = client.post(f"{_BASE}/run", json=body)
    assert resp.status_code == 422


def test_default_selection_argv_has_no_cache_flag(client, tmp_path):
    """FIDELITY: the robustness feed must NEVER carry a Cribado cache flag
    (post-processing has no replay, but assert it for parity with WFO/Scen)."""
    import backend_nautilus.api.robustness_routes as routes_mod

    fake_popen, captured = _capture_popen()
    with (
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch.object(routes_mod, "_RESULTS_ROOT", os.path.dirname(FIXTURE_DIR)),
        patch("subprocess.Popen", side_effect=fake_popen),
    ):
        body = {"source_dir": FIXTURE_DIR, "n_trials": 10}
        resp = client.post(f"{_BASE}/run", json=body)
        assert resp.status_code == 200, resp.text

    assert "--use-nautilus-cache" not in captured["cmd"]
    assert not any("cache" in str(tok).lower() for tok in captured["cmd"])


# ── ENTREGA 3: cancel + list jobs ────────────────────────────────────────────


def _launch_blocking_job(client, tmp_path, release):
    """Launch a robustness job whose subprocess.wait() blocks on `release`."""
    import backend_nautilus.api.robustness_routes as routes_mod

    mock_proc = MagicMock()
    mock_proc.pid = 91001
    mock_proc.wait = MagicMock(side_effect=lambda: (release.wait(timeout=10), 0)[1])

    with (
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch.object(routes_mod, "_RESULTS_ROOT", os.path.dirname(FIXTURE_DIR)),
        patch("subprocess.Popen", return_value=mock_proc),
    ):
        body = {"source_dir": FIXTURE_DIR, "n_trials": 10}
        resp = client.post(f"{_BASE}/run", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()["job_id"], mock_proc


def test_cancel_running_job_marks_cancelled(client, tmp_path):
    import backend_nautilus.api.robustness_routes as routes_mod

    routes_mod._JOBS.clear()
    release = threading.Event()
    try:
        job_id, mock_proc = _launch_blocking_job(client, tmp_path, release)

        cancel_resp = client.post(f"{_BASE}/cancel/{job_id}")
        assert cancel_resp.status_code == 200, cancel_resp.text
        assert cancel_resp.json()["status"] == "cancelled"
        # The subprocess was actually terminated.
        assert mock_proc.terminate.called

        status_resp = client.get(f"{_BASE}/status/{job_id}")
        assert status_resp.json()["status"] == "cancelled"
    finally:
        release.set()
        routes_mod._JOBS.clear()


def test_cancel_is_idempotent_on_terminal_job(client, tmp_path):
    import backend_nautilus.api.robustness_routes as routes_mod

    routes_mod._JOBS.clear()
    release = threading.Event()
    try:
        job_id, _ = _launch_blocking_job(client, tmp_path, release)
        first = client.post(f"{_BASE}/cancel/{job_id}")
        assert first.status_code == 200
        # Second cancel on the now-terminal (cancelled) job -> still 200, same state.
        second = client.post(f"{_BASE}/cancel/{job_id}")
        assert second.status_code == 200
        assert second.json()["status"] == "cancelled"
    finally:
        release.set()
        routes_mod._JOBS.clear()


def test_cancel_missing_job_returns_404(client):
    resp = client.post(f"{_BASE}/cancel/nonexistent_job_xyz")
    assert resp.status_code == 404


def test_list_jobs_ordered_and_reflects_cancel(client, tmp_path):
    import backend_nautilus.api.robustness_routes as routes_mod

    routes_mod._JOBS.clear()
    release = threading.Event()
    try:
        job_id, _ = _launch_blocking_job(client, tmp_path, release)

        jobs_resp = client.get(f"{_BASE}/jobs")
        assert jobs_resp.status_code == 200
        jobs = jobs_resp.json()
        assert len(jobs) == 1
        assert jobs[0]["job_id"] == job_id
        assert jobs[0]["status"] == "running"
        assert "created_at" in jobs[0]
        assert jobs[0]["source_dir"] == os.path.realpath(FIXTURE_DIR)

        client.post(f"{_BASE}/cancel/{job_id}")
        jobs_after = client.get(f"{_BASE}/jobs").json()
        assert jobs_after[0]["status"] == "cancelled"
        assert jobs_after[0]["ended_at"] is not None
    finally:
        release.set()
        routes_mod._JOBS.clear()


def test_list_jobs_newest_first(client, tmp_path):
    """GET /jobs is ordered most-recent-first by created_at."""
    import backend_nautilus.api.robustness_routes as routes_mod

    routes_mod._JOBS.clear()
    try:
        # Two completed jobs (mock proc returns 0 immediately).
        mock_proc = MagicMock()
        mock_proc.pid = 92001
        mock_proc.wait = MagicMock(return_value=0)
        with (
            patch.object(routes_mod, "_LOGS_DIR", tmp_path),
            patch.object(routes_mod, "_RESULTS_ROOT", os.path.dirname(FIXTURE_DIR)),
            patch("subprocess.Popen", return_value=mock_proc),
        ):
            body = {"source_dir": FIXTURE_DIR, "n_trials": 10}
            first = client.post(f"{_BASE}/run", json=body).json()["job_id"]
            time.sleep(0.01)
            second = client.post(f"{_BASE}/run", json=body).json()["job_id"]

        jobs = client.get(f"{_BASE}/jobs").json()
        ids = [j["job_id"] for j in jobs]
        assert ids.index(second) < ids.index(first)
    finally:
        routes_mod._JOBS.clear()
