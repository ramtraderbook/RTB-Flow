"""
Tests: AUTO-run subprocess control-plane (fix-auto-subprocess-control).

Covers the six control-plane fixes from
openspec/changes/fix-auto-subprocess-control/design.md:

  #1 GET /status reads the liveness triple (_current_run_id +
     _current_process.poll() + DB row) instead of the dead
     engine._current_run — fixes both AUTO and MANUAL.
  #2 AUTO progress surfaces via the same DB-backed /status mechanism
     (verification-only — covered by the #1 tests).
  #3 start_run publishes _current_process to module scope so /stop reaches
     the AUTO subprocess.
  #4 A raise inside _launch_nautilus_worker (AUTO) must not leave
     _current_run_id permanently set (phantom-run guard).
  #5 (worker guard order — see test_worker_guard_order.py)
  #6 AUTO pause/resume are honestly rejected with HTTP 501; MANUAL must NOT
     regress (MUST-CARRY: gen_manual_ prefix exclusion in _is_auto_run).
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


MINIMAL_YAML = "name: test_strategy\nversion: '2.0'\ndirection: LONG\n"


def _noop_create_task(coro, *args, **kwargs):
    """Stand-in for asyncio.create_task that never schedules the watcher.

    The real watcher (`_watch_auto_nautilus` / `_watch_nautilus_subprocess`)
    awaits `n_proc.wait()` and clears `_current_run_id`/`_current_process`
    once the (mocked, instantly-returning) subprocess exits. Letting it run
    races non-deterministically against test assertions that need the
    "still running" state — the watcher's post-exit cleanup itself is
    pre-existing, unchanged behavior, not what these tests target. Closing
    the coroutine avoids "coroutine was never awaited" warnings.
    """
    coro.close()
    return MagicMock()


def _make_client():
    import backend.api.generator_routes as R

    R._current_run_id = None
    R._current_task = None
    R._current_process = None

    mock_engine = MagicMock()
    mock_engine._progress_callbacks = []
    mock_engine._indicator_registry = MagicMock()
    mock_engine.register_progress_callback = MagicMock()
    mock_engine.data_dir = "data"
    mock_engine.combinator.generate_auto.return_value = [
        {"name": "auto_strat_0", "direction": "LONG", "version": "2.0"}
    ]
    mock_engine.combinator.generate_manual.return_value = [
        {"name": "test_strategy", "direction": "LONG", "version": "2.0"}
    ]
    mock_engine.request_pause = MagicMock()
    mock_engine.request_resume = MagicMock()
    R._engine = mock_engine

    mock_storage = MagicMock()
    mock_storage.get_recoverable_classic_runs = AsyncMock(return_value=[])
    mock_storage.get_running_batch_run = AsyncMock(return_value=None)
    mock_storage.save_manual_run_config = AsyncMock(return_value=None)
    mock_storage.record_batch_launch_lease = AsyncMock(return_value=None)
    mock_storage.record_batch_launch_identity = AsyncMock(return_value=None)
    mock_storage.save_llm_run = AsyncMock(return_value=None)
    mock_storage.merge_run_config_json = AsyncMock(return_value=None)
    mock_storage.mark_run_stopped = AsyncMock(return_value=None)
    mock_storage.mark_run_error = AsyncMock(return_value=None)
    mock_storage.get_run_detail = AsyncMock(return_value=None)
    mock_storage.request_stop = AsyncMock(return_value=None)
    R._storage = mock_storage
    R._ws_manager = None

    app = FastAPI()
    app.include_router(R.router)
    return TestClient(app, raise_server_exceptions=True), R, mock_storage


@pytest.fixture(autouse=True)
def _reset_routes(monkeypatch, tmp_path):
    monkeypatch.setenv("RTB_LLM_LOGS_ROOT", str(tmp_path))
    import backend.api.generator_routes as R
    yield
    R._current_run_id = None
    R._current_task = None
    R._current_process = None
    R._engine = None
    R._storage = None


def _start_auto_run(tmp_path):
    """Spawn an AUTO run with a mocked subprocess. Returns (client, R, storage, mock_proc, run_id)."""
    fake_python = str(tmp_path / "python.exe")
    (tmp_path / "python.exe").write_text("fake")

    client, R, mock_storage = _make_client()
    mock_proc = MagicMock()
    mock_proc.pid = 99001
    mock_proc.poll.return_value = None  # still alive
    mock_proc.wait.return_value = 0

    with patch("backend.api.generator_routes._get_nautilus_venv_python", return_value=fake_python), \
         patch("backend.api.generator_routes._ensure_nautilus_cache_coverage_or_400", return_value=None), \
         patch("backend.api.generator_routes._launch_nautilus_worker", return_value=(mock_proc, "/dev/null/log")), \
         patch("backend.api.generator_routes.asyncio.create_task", side_effect=_noop_create_task):
        resp = client.post("/api/generator/run", json={"mode": "auto", "use_nautilus": True})

    assert resp.status_code == 200, resp.text
    run_id = resp.json()["run_id"]
    return client, R, mock_storage, mock_proc, run_id


def _start_manual_run(tmp_path):
    """Spawn a MANUAL run with a mocked subprocess. Returns (client, R, storage, mock_proc, run_id)."""
    fake_python = str(tmp_path / "python.exe")
    (tmp_path / "python.exe").write_text("fake")

    client, R, mock_storage = _make_client()
    mock_proc = MagicMock()
    mock_proc.pid = 99002
    mock_proc.poll.return_value = None
    mock_proc.wait.return_value = 0

    with patch("backend.api.generator_routes._get_nautilus_venv_python", return_value=fake_python), \
         patch("backend.api.generator_routes._ensure_nautilus_cache_coverage_or_400", return_value=None), \
         patch("backend.api.generator_routes._validate_manual_yaml_or_raise", return_value=None), \
         patch("backend.api.generator_routes._launch_nautilus_worker", return_value=(mock_proc, "/dev/null/log")), \
         patch("backend.api.generator_routes.asyncio.create_task", side_effect=_noop_create_task):
        resp = client.post("/api/generator/run-manual", json={"yaml_content": MINIMAL_YAML})

    assert resp.status_code == 200, resp.text
    run_id = resp.json()["run_id"]
    return client, R, mock_storage, mock_proc, run_id


# ── FIX #1/#2: GET /status liveness triple ────────────────────────────────


def test_status_idle_when_no_run():
    client, R, _ = _make_client()
    resp = client.get("/api/generator/status")
    assert resp.status_code == 200
    assert resp.json() == {"status": "idle"}


def test_status_running_for_active_auto_run(tmp_path):
    client, R, mock_storage, mock_proc, run_id = _start_auto_run(tmp_path)

    mock_storage.get_run_detail = AsyncMock(return_value={
        "run_id": run_id,
        "status": "in_progress",
        "total_generated": 10,
        "total_tested": 3,
    })

    resp = client.get("/api/generator/status")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "running"
    assert body["progress"]["run_id"] == run_id
    assert body["progress"]["status"] == "in_progress"


def test_status_idle_when_process_dead_and_db_terminal(tmp_path):
    """Subprocess exited (poll() != None) AND DB already terminal -> idle,
    even if _current_run_id has not yet been cleared by the watcher task
    (race window between subprocess exit and watcher cleanup)."""
    client, R, mock_storage, mock_proc, run_id = _start_auto_run(tmp_path)

    mock_proc.poll.return_value = 0  # process exited
    mock_storage.get_run_detail = AsyncMock(return_value={
        "run_id": run_id,
        "status": "completed",
    })

    resp = client.get("/api/generator/status")
    assert resp.status_code == 200
    assert resp.json() == {"status": "idle"}


def test_status_progress_shape_matches_ws_payload(tmp_path):
    """JD Round 3 G3.3: `get_run_detail` returns raw DB columns
    (total_generated/total_tested/total_passed/total_failed), but
    ProgressPanel.jsx reads the WS-shape keys the watchers send
    (total_strategies/tested/passed/failed) — a reload during an active run
    used to silently show 0/0/0/1 counters until the next WS push. /status
    must return the same field names a live WS update would."""
    client, R, mock_storage, mock_proc, run_id = _start_auto_run(tmp_path)

    mock_storage.get_run_detail = AsyncMock(return_value={
        "run_id": run_id,
        "status": "in_progress",
        "total_generated": 10,
        "total_tested": 3,
        "total_passed": 1,
        "total_failed": 2,
        "elapsed_seconds": 42,
    })

    resp = client.get("/api/generator/status")
    assert resp.status_code == 200
    progress = resp.json()["progress"]
    assert progress["total_strategies"] == 10
    assert progress["tested"] == 3
    assert progress["passed"] == 1
    assert progress["failed"] == 2
    assert progress["elapsed_seconds"] == 42
    assert progress["run_type"] == "auto"
    # Raw DB field names must NOT leak through unmapped.
    assert "total_generated" not in progress


def test_status_running_survives_backend_restart_no_process_handle(tmp_path):
    """If the backend restarted, _current_process is None but the detached
    worker may still be running — DB non-terminal status must still report
    'running' (matches the docstring contract of stop_run)."""
    client, R, mock_storage = _make_client()
    run_id = "gen_1700000000"
    R._current_run_id = run_id
    R._current_process = None  # simulates backend restart

    mock_storage.get_run_detail = AsyncMock(return_value={
        "run_id": run_id,
        "status": "in_progress",
    })

    resp = client.get("/api/generator/status")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "running"


# ── FIX #3: stop reaches the AUTO subprocess ──────────────────────────────


def test_stop_terminates_auto_subprocess(tmp_path):
    client, R, mock_storage, mock_proc, run_id = _start_auto_run(tmp_path)

    mock_storage.get_run_detail = AsyncMock(return_value={
        "run_id": run_id,
        "status": "in_progress",
    })

    resp = client.post("/api/generator/stop", json={"run_id": run_id})
    assert resp.status_code == 200
    assert resp.json()["status"] == "stop_requested"
    mock_proc.terminate.assert_called_once()


# ── FIX #4: phantom-run cleanup on launch failure ─────────────────────────


def test_launch_failure_clears_run_state_no_permanent_409(tmp_path):
    fake_python = str(tmp_path / "python.exe")
    (tmp_path / "python.exe").write_text("fake")

    client, R, mock_storage = _make_client()

    with patch("backend.api.generator_routes._get_nautilus_venv_python", return_value=fake_python), \
         patch("backend.api.generator_routes._ensure_nautilus_cache_coverage_or_400", return_value=None), \
         patch("backend.api.generator_routes._launch_nautilus_worker", side_effect=RuntimeError("spawn failed")):
        resp = client.post("/api/generator/run", json={"mode": "auto", "use_nautilus": True})

    assert resp.status_code == 500
    assert R._current_run_id is None
    assert R._current_process is None

    # A subsequent request must NOT 409 — state was cleared, not left dangling.
    mock_proc2 = MagicMock()
    mock_proc2.pid = 12345
    mock_proc2.poll.return_value = None
    with patch("backend.api.generator_routes._get_nautilus_venv_python", return_value=fake_python), \
         patch("backend.api.generator_routes._ensure_nautilus_cache_coverage_or_400", return_value=None), \
         patch("backend.api.generator_routes._launch_nautilus_worker", return_value=(mock_proc2, "/dev/null/log")):
        resp2 = client.post("/api/generator/run", json={"mode": "auto", "use_nautilus": True})

    assert resp2.status_code == 200, resp2.text


def test_launch_failure_auto_marks_db_row_error(tmp_path):
    """JD Round 3 G1.1: `save_manual_run_config` inserts the row as
    'pending' BEFORE `_launch_nautilus_worker`. If the launch raises, the
    old code only cleared the in-memory globals, leaving that DB row
    'pending' forever (invisible to TERMINAL_RUN_STATUSES — a phantom run
    in GET /runs). `test_launch_failure_clears_run_state_no_permanent_409`
    mocks `save_manual_run_config` so it cannot see the row directly; this
    test instead asserts the conn-based `storage.mark_run_error` cleanup
    call actually happened with the run's id, which is the observable proxy
    for "the row now ends 'error'" (see storage.mark_run_error docstring —
    it issues `UPDATE ... SET status = 'error' ... WHERE run_id = ?`)."""
    fake_python = str(tmp_path / "python.exe")
    (tmp_path / "python.exe").write_text("fake")

    client, R, mock_storage = _make_client()

    with patch("backend.api.generator_routes._get_nautilus_venv_python", return_value=fake_python), \
         patch("backend.api.generator_routes._ensure_nautilus_cache_coverage_or_400", return_value=None), \
         patch("backend.api.generator_routes._launch_nautilus_worker", side_effect=RuntimeError("spawn failed")):
        resp = client.post("/api/generator/run", json={"mode": "auto", "use_nautilus": True})

    assert resp.status_code == 500
    mock_storage.mark_run_error.assert_awaited_once()
    call_args = mock_storage.mark_run_error.await_args
    run_id_arg = call_args.args[0] if call_args.args else call_args.kwargs.get("run_id")
    assert run_id_arg is not None and run_id_arg.startswith("gen_")


def test_launch_failure_manual_marks_db_row_error(tmp_path):
    """JD Round 3 G1.1: MANUAL has the SAME phantom-row gap — `run_manual`
    persists the row (status='pending') before `_launch_nautilus_worker`,
    and (unlike AUTO) previously had NO try/except around that call at all.
    A launch failure must still close the row as 'error'."""
    fake_python = str(tmp_path / "python.exe")
    (tmp_path / "python.exe").write_text("fake")

    client, R, mock_storage = _make_client()

    with patch("backend.api.generator_routes._get_nautilus_venv_python", return_value=fake_python), \
         patch("backend.api.generator_routes._ensure_nautilus_cache_coverage_or_400", return_value=None), \
         patch("backend.api.generator_routes._validate_manual_yaml_or_raise", return_value=None), \
         patch("backend.api.generator_routes._launch_nautilus_worker", side_effect=RuntimeError("spawn failed")):
        resp = client.post("/api/generator/run-manual", json={"yaml_content": MINIMAL_YAML})

    assert resp.status_code == 500
    assert R._current_run_id is None, "MANUAL must not leave a dangling _current_run_id on launch failure"
    mock_storage.mark_run_error.assert_awaited_once()
    call_args = mock_storage.mark_run_error.await_args
    run_id_arg = call_args.args[0] if call_args.args else call_args.kwargs.get("run_id")
    assert run_id_arg is not None and run_id_arg.startswith("gen_manual_")


# ── FIX #6: AUTO pause/resume -> 501; MANUAL must NOT regress ────────────


def test_pause_auto_returns_501(tmp_path):
    client, R, mock_storage, mock_proc, run_id = _start_auto_run(tmp_path)
    resp = client.post("/api/generator/pause", json={"run_id": run_id})
    assert resp.status_code == 501
    R._engine.request_pause.assert_not_called()


def test_resume_auto_returns_501(tmp_path):
    client, R, mock_storage, mock_proc, run_id = _start_auto_run(tmp_path)
    resp = client.post("/api/generator/resume", json={"run_id": run_id})
    assert resp.status_code == 501
    R._engine.request_resume.assert_not_called()


def test_pause_manual_returns_501(tmp_path):
    """JD Round 3 G2: MANUAL also runs as a Nautilus subprocess
    (`_launch_nautilus_worker`), so `engine.request_pause()` is a no-op lie
    for it too — extend the AUTO honest-501-reject to MANUAL. Supersedes the
    old `test_pause_manual_still_calls_engine` (which asserted the
    now-fixed no-op lie)."""
    client, R, mock_storage, mock_proc, run_id = _start_manual_run(tmp_path)
    assert run_id.startswith("gen_manual_")

    resp = client.post("/api/generator/pause", json={"run_id": run_id})
    assert resp.status_code == 501
    R._engine.request_pause.assert_not_called()


def test_resume_manual_returns_501(tmp_path):
    """JD Round 3 G2: see test_pause_manual_returns_501 — same honest reject
    for resume. Supersedes the old test_resume_manual_still_calls_engine."""
    client, R, mock_storage, mock_proc, run_id = _start_manual_run(tmp_path)
    assert run_id.startswith("gen_manual_")

    resp = client.post("/api/generator/resume", json={"run_id": run_id})
    assert resp.status_code == 501
    R._engine.request_resume.assert_not_called()


def test_is_auto_run_discriminator():
    from backend.api.generator_routes import _is_auto_run

    assert _is_auto_run("gen_1700000000") is True
    assert _is_auto_run("gen_manual_1700000000") is False
    assert _is_auto_run("llm_abc123") is False


def test_llm_pause_route_unaffected_by_subprocess_guard(tmp_path):
    """JD Round 3 G2: the dedicated LLM pause route (/llm/runs/{id}/pause)
    is a separate code path (DB pause_requested flag, no
    _is_auto_run/_is_subprocess_run gate) and must NOT start returning 501
    after extending the generic /pause guard to MANUAL."""
    client, R, mock_storage = _make_client()
    run_id = "llm_1700000000"
    R._current_run_id = run_id
    mock_storage.request_llm_pause = AsyncMock(return_value=None)

    resp = client.post(f"/api/generator/llm/runs/{run_id}/pause")
    assert resp.status_code == 200
    assert resp.json()["status"] == "pause_requested"


def test_is_subprocess_run_discriminator():
    """JD Round 3 G2: the new predicate used by pause/resume — covers AUTO
    AND MANUAL (both `gen_` prefixed), unlike `_is_auto_run` which
    deliberately excludes MANUAL for other callers. LLM (`llm_`) stays
    excluded — it has its own dedicated pause/resume route."""
    from backend.api.generator_routes import _is_subprocess_run

    assert _is_subprocess_run("gen_1700000000") is True
    assert _is_subprocess_run("gen_manual_1700000000") is True
    assert _is_subprocess_run("llm_abc123") is False
