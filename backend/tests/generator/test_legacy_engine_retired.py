"""
Tests: legacy engine retirement (retire-legacy-use-nautilus-flag, PR1 backend).

Covers the three "legacy engine requested -> fail loud" scenarios from the
spec (openspec/changes/retire-legacy-use-nautilus-flag/specs/generator-screening/spec.md):

  (a) body-false -> HTTP 400 on /run, /run-manual, /llm/runs. No subprocess is
      spawned and no DB write happens (the guard fires BEFORE any mutation).
  (b) saved-config-false (D5) -> a `generator_runs` row persisted before this
      change with use_nautilus=false in config_json is rejected at run time by
      backend/generator/worker.py: the run ends status='error' with the
      retirement message and engine.run_llm is never called.
  (c) true / omitted -> Nautilus dispatch is unaffected (parity with the
      existing test_dispatch_nautilus_valid_venv).
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.generator.engine_policy import LEGACY_ENGINE_RETIRED_MSG


MINIMAL_YAML = "name: test_strategy\nversion: '2.0'\ndirection: LONG\n"


# ── (a) HTTP request-time guard — body-false -> 400, nothing mutated ─────────


def _make_client():
    """Return (TestClient, routes_module) with mocked singletons, matching the
    pattern used across the other generator route test files."""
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
    mock_storage.get_run_detail = AsyncMock(return_value=None)
    R._storage = mock_storage
    R._ws_manager = None

    app = FastAPI()
    app.include_router(R.router)
    return TestClient(app, raise_server_exceptions=True), R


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


def test_auto_run_rejects_use_nautilus_false():
    client, R = _make_client()
    with patch("backend.api.generator_routes.subprocess.Popen") as mock_popen:
        resp = client.post("/api/generator/run", json={
            "mode": "auto",
            "use_nautilus": False,
        })

    assert resp.status_code == 400
    assert LEGACY_ENGINE_RETIRED_MSG in resp.text
    assert not mock_popen.called
    assert not R._storage.save_manual_run_config.called


def test_run_manual_rejects_use_nautilus_false():
    client, R = _make_client()
    with patch("backend.api.generator_routes.subprocess.Popen") as mock_popen, \
         patch("backend.api.generator_routes._validate_manual_yaml_or_raise", return_value=None):
        resp = client.post("/api/generator/run-manual", json={
            "yaml_content": MINIMAL_YAML,
            "use_nautilus": False,
        })

    assert resp.status_code == 400
    assert LEGACY_ENGINE_RETIRED_MSG in resp.text
    assert not mock_popen.called
    assert not R._storage.save_manual_run_config.called


def test_llm_runs_rejects_use_nautilus_false():
    client, R = _make_client()
    with patch("backend.api.generator_routes.subprocess.Popen") as mock_popen:
        resp = client.post("/api/generator/llm/runs", json={
            "strategy_brief": "Test rejection of the retired legacy engine.",
            "use_nautilus": False,
        })

    assert resp.status_code == 400
    assert LEGACY_ENGINE_RETIRED_MSG in resp.text
    assert not mock_popen.called
    assert not R._storage.save_llm_run.called


# ── (c) true / omitted -> Nautilus dispatch unaffected (parity check) ────────


def test_auto_run_true_still_spawns_nautilus_worker(tmp_path):
    fake_python = str(tmp_path / "python.exe")
    (tmp_path / "python.exe").write_text("fake")

    client, R = _make_client()
    mock_proc = MagicMock()
    mock_proc.pid = 99001
    mock_proc.poll.return_value = None
    mock_proc.wait.return_value = 0

    with patch("backend.api.generator_routes._get_nautilus_venv_python", return_value=fake_python), \
         patch("backend.api.generator_routes._ensure_nautilus_cache_coverage_or_400", return_value=None), \
         patch("backend.api.generator_routes._launch_nautilus_worker", return_value=(mock_proc, "/dev/null/log")) as mock_launch:
        resp = client.post("/api/generator/run", json={
            "mode": "auto",
            "use_nautilus": True,
        })

    assert resp.status_code == 200, resp.text
    assert resp.json()["mode"] == "nautilus_auto"
    assert mock_launch.called


def test_run_manual_omitted_flag_still_spawns_nautilus_worker(tmp_path):
    """use_nautilus omitted from the body -> Pydantic default True -> Nautilus dispatch."""
    fake_python = str(tmp_path / "python.exe")
    (tmp_path / "python.exe").write_text("fake")

    client, R = _make_client()
    mock_proc = MagicMock()
    mock_proc.pid = 99002
    mock_proc.poll.return_value = None
    mock_proc.wait.return_value = 0

    with patch("backend.api.generator_routes._get_nautilus_venv_python", return_value=fake_python), \
         patch("backend.api.generator_routes._ensure_nautilus_cache_coverage_or_400", return_value=None), \
         patch("backend.api.generator_routes._validate_manual_yaml_or_raise", return_value=None), \
         patch("backend.api.generator_routes._launch_nautilus_worker", return_value=(mock_proc, "/dev/null/log")) as mock_launch:
        resp = client.post("/api/generator/run-manual", json={
            "yaml_content": MINIMAL_YAML,
        })

    assert resp.status_code == 200, resp.text
    assert resp.json()["mode"] == "nautilus_manual"
    assert mock_launch.called


# ── (b) D5 run-time guard — saved config with use_nautilus=false ─────────────


@pytest.mark.asyncio
async def test_worker_marks_run_failed_when_saved_config_has_use_nautilus_false():
    """A `generator_runs` row saved BEFORE this change with use_nautilus=false in
    config_json must be rejected at run time: status='error' with the retirement
    message, and engine.run_llm must never be called.

    Uses the conn-based `_mark_run_failed` helper (writes status='error'), NOT
    `storage.mark_run_failed` (writes status='failed' — invisible to
    stop_run's terminal-status check and to the frontend's error rendering;
    see fix-auto-subprocess-control FIX #5). `storage.mark_run_failed` must
    stay untouched by this guard — it is reserved for the LLM completion
    path.
    """
    import backend.generator.worker as worker_mod

    fake_conn = MagicMock()
    fake_conn.execute = AsyncMock()
    fake_conn.commit = AsyncMock()

    fake_row = {
        "run_id": "llm_legacy_saved",
        "run_type": "llm",
        "backtest_mode": "fast",
        "config_json": '{"use_nautilus": false}',
    }

    mock_storage = MagicMock()
    mock_storage.mark_run_failed = AsyncMock(return_value=None)

    engine_run_llm = AsyncMock()

    with patch.object(worker_mod, "_open_db", AsyncMock(return_value=fake_conn)), \
         patch.object(worker_mod, "_fetch_run_row", AsyncMock(return_value=fake_row)), \
         patch("backend.generator.storage.GeneratorStorage", return_value=mock_storage), \
         patch("backend.storage.database.Database"), \
         patch("backend.generator.engine.GeneratorEngine") as mock_engine_cls:
        mock_engine_cls.return_value.run_llm = engine_run_llm

        await worker_mod._run("llm_legacy_saved", "fake.db", "data")

    # The D5 guard must NOT go through storage.mark_run_failed (writes 'failed').
    mock_storage.mark_run_failed.assert_not_called()

    # It must go through conn.execute with status='error' + the retirement message.
    fake_conn.execute.assert_awaited()
    guard_call = next(
        call for call in fake_conn.execute.await_args_list
        if "status = 'error'" in call.args[0]
    )
    sql, params = guard_call.args[0], guard_call.args[1]
    assert "status = 'error'" in sql
    assert LEGACY_ENGINE_RETIRED_MSG in params[0]
    assert params[-1] == "llm_legacy_saved"
    fake_conn.commit.assert_awaited()

    engine_run_llm.assert_not_called()
    mock_engine_cls.assert_not_called()
