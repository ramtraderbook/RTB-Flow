"""Tests: Nautilus dispatch flag in generator routes (SDD WU 3.6 Phase 3).

Covers:
  3.3 — use_nautilus=False → rejected with HTTP 400 (legacy engine retired;
         Nautilus is the only dispatch target, no legacy worker spawned)
  3.4 — use_nautilus=True + valid venv → Popen called with .venv-nautilus python
         + backend_nautilus.generator.nautilus_batch_worker
  3.5 — use_nautilus=True + missing/unconfigured venv → HTTP 400, Popen NOT called

Run with default venv:
    python -m pytest tests/test_nautilus_dispatch.py -v

Cache-coverage isolation: tests exercising the Nautilus dispatch path (not the
Cribado cache-coverage preflight itself) patch
``_ensure_nautilus_cache_coverage_or_400`` to a no-op, matching the isolation
pattern already used in backend/tests/generator/test_legacy_engine_retired.py.
Without this, these dispatch-logic tests would fail whenever the on-disk
Nautilus cache is stale/incomplete, even though that is a separate concern
covered by its own cache-coverage tests.
"""
from __future__ import annotations

import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


# ── Helpers ───────────────────────────────────────────────────────────────────

MINIMAL_YAML = "name: test_strategy\nversion: '2.0'\ndirection: LONG\n"


def _make_client():
    """Return (TestClient, routes_module) with mocked singletons."""
    import backend.api.generator_routes as R

    # Reset run state so no 409 from leftover state
    R._current_run_id = None
    R._current_task = None
    R._current_process = None

    # Mock engine
    mock_engine = MagicMock()
    mock_engine._progress_callbacks = []
    mock_engine.register_progress_callback = MagicMock()
    mock_engine.data_dir = "data"
    mock_engine.combinator.generate_auto.return_value = [
        {"name": "auto_strat_0", "direction": "LONG", "version": "2.0"}
    ]
    mock_engine.combinator.generate_manual.return_value = [
        {"name": "test_strategy", "direction": "LONG", "version": "2.0"}
    ]
    R._engine = mock_engine

    # Mock storage (async methods via AsyncMock)
    mock_storage = MagicMock()
    mock_storage.get_recoverable_classic_runs = AsyncMock(return_value=[])
    mock_storage.get_running_batch_run = AsyncMock(return_value=None)
    mock_storage.save_manual_run_config = AsyncMock(return_value=None)
    mock_storage.record_batch_launch_lease = AsyncMock(return_value=None)
    mock_storage.record_batch_launch_identity = AsyncMock(return_value=None)
    mock_storage.mark_run_stopped = AsyncMock(return_value=None)
    mock_storage.get_run_detail = AsyncMock(return_value=None)
    R._storage = mock_storage
    R._ws_manager = None

    app = FastAPI()
    app.include_router(R.router)
    return TestClient(app, raise_server_exceptions=True), R


@pytest.fixture(autouse=True)
def _reset_routes(monkeypatch, tmp_path):
    """Isolate worker logs and reset generator_routes singletons."""
    monkeypatch.setenv("RTB_LLM_LOGS_ROOT", str(tmp_path))
    import backend.api.generator_routes as R
    yield
    R._current_run_id = None
    R._current_task = None
    R._current_process = None
    R._engine = None
    R._storage = None


def _make_mock_proc(returncode: int = 0) -> MagicMock:
    """Return a Popen mock that terminates cleanly."""
    proc = MagicMock()
    proc.pid = 99000
    proc.poll.return_value = returncode
    proc.wait.return_value = returncode
    return proc


# ── Phase 3.3: legacy path byte-for-byte unchanged ───────────────────────────


def test_dispatch_legacy_unchanged():
    """use_nautilus=False → HTTP 400, retired; Popen NOT called; worker_manual never spawned."""
    client, R = _make_client()
    mock_proc = _make_mock_proc()

    with patch("backend.api.generator_routes.subprocess.Popen", return_value=mock_proc) as mock_popen, \
         patch("backend.api.generator_routes._validate_manual_yaml_or_raise", return_value=None):

        resp = client.post("/api/generator/run-manual", json={
            "yaml_content": MINIMAL_YAML,
            "use_nautilus": False,
        })

    assert resp.status_code == 400, f"Expected 400 (legacy retired), got {resp.status_code}: {resp.text}"
    assert "retired" in resp.text.lower(), f"Expected retirement message, got: {resp.text}"

    # Popen must NOT be called — the guard fires before any subprocess is spawned
    assert not mock_popen.called, "Popen must NOT be called when the legacy engine is requested"

    # worker_manual must never appear in any spawned cmd (there is none)
    for call in mock_popen.call_args_list:
        cmd_str = " ".join(str(c) for c in call.args[0]) if call.args else ""
        assert "worker_manual" not in cmd_str

    # backend_nautilus must not be imported by the route
    assert "backend_nautilus.generator.nautilus_batch_worker" not in sys.modules, (
        "backend_nautilus must not be imported into the main process (venv isolation)"
    )


# ── Phase 3.4: Nautilus dispatch with valid venv ──────────────────────────────


def test_dispatch_nautilus_valid_venv(tmp_path):
    """use_nautilus=True + valid venv → Popen called with .venv-nautilus + nautilus_batch_worker."""
    # Create a real file so os.path.isfile passes
    fake_python = str(tmp_path / "python.exe")
    (tmp_path / "python.exe").write_text("fake")

    client, R = _make_client()
    mock_proc = _make_mock_proc()

    with patch("backend.api.generator_routes.subprocess.Popen", return_value=mock_proc) as mock_popen, \
         patch("backend.api.generator_routes._validate_manual_yaml_or_raise", return_value=None), \
         patch("backend.api.generator_routes._ensure_nautilus_cache_coverage_or_400", return_value=None), \
         patch("backend.api.generator_routes._get_nautilus_venv_python", return_value=fake_python):

        resp = client.post("/api/generator/run-manual", json={
            "yaml_content": MINIMAL_YAML,
            "use_nautilus": True,
        })

    assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text}"
    assert mock_popen.called, "Popen must be called for Nautilus path"

    cmd = mock_popen.call_args[0][0]
    cmd_str = " ".join(str(c) for c in cmd)

    assert fake_python in cmd_str, (
        f"Nautilus Popen must use .venv-nautilus python, got: {cmd_str}"
    )
    assert "nautilus_batch_worker" in cmd_str, (
        f"Nautilus Popen must target nautilus_batch_worker, got: {cmd_str}"
    )
    # Must NOT use sys.executable (default venv python)
    import sys as _sys
    assert _sys.executable not in cmd_str or fake_python != _sys.executable, (
        "Nautilus Popen must NOT use the default venv python (sys.executable)"
    )


# ── S2: Manual dispatch stages fees_pct as PERCENT (taker_fee * 100) ──────────


def test_dispatch_manual_stages_fees_pct_as_percent(tmp_path):
    """S2: Manual nautilus dispatch stages fees_pct = taker_fee * 100.

    The worker reads `fees_pct` as a PERCENT value; staging the raw `taker_fee`
    fraction (or omitting fees_pct) would silently fall back to the worker
    default and ignore the user's fee, corrupting screening PnL.
    """
    import json as _json

    fake_python = str(tmp_path / "python.exe")
    (tmp_path / "python.exe").write_text("fake")

    client, R = _make_client()
    mock_proc = _make_mock_proc()

    with patch("backend.api.generator_routes.subprocess.Popen", return_value=mock_proc), \
         patch("backend.api.generator_routes._validate_manual_yaml_or_raise", return_value=None), \
         patch("backend.api.generator_routes._ensure_nautilus_cache_coverage_or_400", return_value=None) as mock_coverage, \
         patch("backend.api.generator_routes._get_nautilus_venv_python", return_value=fake_python):

        resp = client.post("/api/generator/run-manual", json={
            "yaml_content": MINIMAL_YAML,
            "use_nautilus": True,
            "taker_fee": 0.0004,
            "imbalance_warmup_days": 2,
        })

    assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text}"

    call = R._storage.save_manual_run_config.call_args
    config_json = call.kwargs.get("config_json")
    cfg = _json.loads(config_json)
    assert cfg.get("fees_pct") == pytest.approx(0.0004 * 100), (
        f"fees_pct must be taker_fee*100 (PERCENT), got: {cfg.get('fees_pct')}"
    )
    assert cfg.get("imbalance_warmup_days") == 2
    assert mock_coverage.call_args.kwargs["imbalance_warmup_days"] == 2


# ── Phase 3.5: Nautilus dispatch with missing/unconfigured venv ───────────────


def test_dispatch_nautilus_missing_venv():
    """use_nautilus=True + NAUTILUS_VENV_PATH empty → HTTP 400, Popen NOT called."""
    client, R = _make_client()

    with patch("backend.api.generator_routes.subprocess.Popen") as mock_popen, \
         patch("backend.api.generator_routes._validate_manual_yaml_or_raise", return_value=None), \
         patch("backend.api.generator_routes._get_nautilus_venv_python",
               side_effect=__import__("fastapi").HTTPException(
                   status_code=400,
                   detail="Nautilus engine unavailable: NAUTILUS_VENV_PATH is not configured.",
               )):

        resp = client.post("/api/generator/run-manual", json={
            "yaml_content": MINIMAL_YAML,
            "use_nautilus": True,
        })

    assert resp.status_code == 400, (
        f"Missing venv must return HTTP 400, got {resp.status_code}: {resp.text}"
    )
    detail = resp.json().get("detail", "")
    assert "Nautilus" in detail or "venv" in detail.lower() or "NAUTILUS" in detail, (
        f"400 detail must mention Nautilus/venv, got: {detail}"
    )
    mock_popen.assert_not_called()


# ── W1: Auto mode with use_nautilus=True → Nautilus worker spawned ────────────


def test_dispatch_auto_nautilus_spawns_worker(tmp_path):
    """use_nautilus=True on /run (auto) → Popen with .venv-nautilus + nautilus_batch_worker.

    Replaces the old 501-deferral contract.  Auto mode now dispatches to the
    Nautilus subprocess worker exactly like Manual mode does. The in-process
    legacy `_run_in_background` coroutine was physically removed (D2 cleanup
    of `retire-legacy-use-nautilus-flag`) since routing to it was already
    dead — there is no legacy in-process path left to assert against.
    """
    fake_python = str(tmp_path / "python.exe")
    (tmp_path / "python.exe").write_text("fake")

    client, R = _make_client()
    mock_proc = _make_mock_proc()

    with patch("backend.api.generator_routes.subprocess.Popen", return_value=mock_proc) as mock_popen, \
         patch("backend.api.generator_routes._ensure_nautilus_cache_coverage_or_400", return_value=None) as mock_coverage, \
         patch("backend.api.generator_routes._get_nautilus_venv_python", return_value=fake_python):

        resp = client.post("/api/generator/run", json={
            "mode": "auto",
            "use_nautilus": True,
            "imbalance_warmup_days": 3,
        })

    assert resp.status_code == 200, (
        f"auto+use_nautilus must return HTTP 200, got {resp.status_code}: {resp.text}"
    )
    data = resp.json()
    assert data.get("mode") == "nautilus_auto", (
        f"mode must be 'nautilus_auto', got: {data.get('mode')}"
    )
    assert "run_id" in data, "Response must include run_id"

    # Popen must be called with the .venv-nautilus interpreter and nautilus_batch_worker
    assert mock_popen.called, "Popen must be called for Nautilus auto path"
    cmd = mock_popen.call_args[0][0]
    cmd_str = " ".join(str(c) for c in cmd)
    assert fake_python in cmd_str, (
        f"Nautilus Popen must use .venv-nautilus python, got: {cmd_str}"
    )
    assert "nautilus_batch_worker" in cmd_str, (
        f"Nautilus Popen must target nautilus_batch_worker, got: {cmd_str}"
    )

    # backend_nautilus must not be imported by the route (venv isolation)
    assert "backend_nautilus.generator.nautilus_batch_worker" not in sys.modules, (
        "backend_nautilus must not be imported into the main process (venv isolation)"
    )

    import json as _json
    config_json = R._storage.save_manual_run_config.call_args.kwargs.get("config_json")
    cfg = _json.loads(config_json)
    assert cfg.get("imbalance_warmup_days") == 3
    assert mock_coverage.call_args.kwargs["imbalance_warmup_days"] == 3


# ── W2: Auto mode Nautilus with missing venv → HTTP 400, no fallback ──────────


def test_dispatch_auto_nautilus_missing_venv():
    """use_nautilus=True + missing venv on /run (auto) → HTTP 400, Popen NOT called."""
    client, R = _make_client()

    with patch("backend.api.generator_routes.subprocess.Popen") as mock_popen, \
         patch("backend.api.generator_routes._get_nautilus_venv_python",
               side_effect=__import__("fastapi").HTTPException(
                   status_code=400,
                   detail="Nautilus engine unavailable: NAUTILUS_VENV_PATH is not configured.",
               )):

        resp = client.post("/api/generator/run", json={
            "mode": "auto",
            "use_nautilus": True,
        })

    assert resp.status_code == 400, (
        f"Missing venv on auto must return HTTP 400, got {resp.status_code}: {resp.text}"
    )
    detail = resp.json().get("detail", "")
    assert "Nautilus" in detail or "venv" in detail.lower() or "NAUTILUS" in detail, (
        f"400 detail must mention Nautilus/venv, got: {detail}"
    )
    mock_popen.assert_not_called()
