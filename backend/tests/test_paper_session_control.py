"""Tests for paper session control endpoints — PR1, Phases 1-4.

Scenario → task mapping:
  test_strategies_sorted_by_mtime_desc  → 4.1  (Spec: Strategies present)
  test_strategies_empty_dir             → 4.2  (Spec: No strategies found)
  test_start_spawns_correct_cmd         → 4.3  (Spec: Successful start)
  test_start_no_testnet_args            → 4.3  (Spec: Testnet exclusion — hard boundary)
  test_start_409_when_already_live      → 4.4  (Spec: Duplicate start)
  test_start_400_when_venv_missing      → 4.5  (Spec: Venv not configured)
  test_stop_writes_stop_file            → 4.6  (Spec: Stop requested while running)
  test_start_removes_stale_stop_file    → 4.7  (Spec: Stale stop-file cleaned on start)
  test_start_422_rejects_bad_strategy   → S-001 (hardening: reject path/odd strategy names)
  test_stop_when_not_running            → S-002 (Spec: Stop while not running — idempotent)

PR1 Round 2 — SIGINT graceful stop:
  test_signal_handler_schedules_stop_once  → 2.2 (Spec: Ctrl+C schedules node.stop())
  test_signal_handler_double_guard_noop    → 2.2 (Spec: Double SIGINT guard prevents double-stop)
  test_signal_handler_stopfile_no_interfere → 2.2 (Spec: Stop-file + SIGINT coexist)

All tests mock subprocess.Popen so no .venv-nautilus is required.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import backend_nautilus.api.live_routes as live_routes_mod
from backend_nautilus.api.live_routes import router

# Import the signal handler factory from the runner script for PR1 round 2 tests.
# scripts/run_live_nautilus.py has no __init__.py, so we inject the scripts dir.
_PROJ_ROOT = Path(__file__).parent.parent.parent
if str(_PROJ_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(_PROJ_ROOT / "scripts"))
import run_live_nautilus  # noqa: E402


# ── App fixture ───────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def app():
    """Minimal FastAPI app with the live_routes router for testing."""
    _app = FastAPI()
    _app.include_router(router)
    return _app


@pytest.fixture(scope="module")
def client(app):
    """Synchronous TestClient wrapping the minimal app."""
    return TestClient(app, raise_server_exceptions=True)


# ── State reset ───────────────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def reset_module_state(tmp_path, monkeypatch):
    """Reset module-level session state and stop-file before/after each test."""
    monkeypatch.setattr(live_routes_mod, "_SESSION_LOG", tmp_path / "paper.log")
    monkeypatch.setattr(live_routes_mod, "_STOP_FILE", tmp_path / live_routes_mod._STOP_FILE.name)
    # Before
    live_routes_mod._paper_process = None
    live_routes_mod._paper_pid = None
    live_routes_mod._paper_strategy = None
    live_routes_mod._paper_started_ts = None
    _remove_stop_file()
    yield
    # After
    live_routes_mod._paper_process = None
    live_routes_mod._paper_pid = None
    live_routes_mod._paper_strategy = None
    live_routes_mod._paper_started_ts = None
    _remove_stop_file()


def _remove_stop_file() -> None:
    """Remove the stop-file if it exists (test isolation helper)."""
    try:
        if live_routes_mod._STOP_FILE.exists():
            live_routes_mod._STOP_FILE.unlink()
    except Exception:
        pass


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_mock_proc(pid: int = 12345) -> MagicMock:
    """Return a mock Popen that appears alive (poll returns None)."""
    proc = MagicMock(spec=subprocess.Popen)
    proc.pid = pid
    proc.poll.return_value = None  # still running
    proc.wait.return_value = 0
    return proc


def _closed_task(coro):
    """Close the watcher coroutine (avoids 'never awaited' warning) + return a stub task."""
    coro.close()
    return MagicMock()


@pytest.fixture
def fake_venv(tmp_path):
    """Create a fake venv python file and patch _get_paper_venv_python to return its path."""
    fake_python = tmp_path / "python.exe"
    fake_python.write_text("fake")
    with patch.object(live_routes_mod, "_get_paper_venv_python", return_value=str(fake_python)):
        yield str(fake_python)


@pytest.fixture
def strategies_dir(tmp_path):
    """Redirect _STRATEGIES_DIR to a temp dir for the duration of the test."""
    strats = tmp_path / "strategies"
    strats.mkdir()
    original = live_routes_mod._STRATEGIES_DIR
    live_routes_mod._STRATEGIES_DIR = strats
    yield strats
    live_routes_mod._STRATEGIES_DIR = original


# ── 4.1: GET /strategies returns sorted base-names ───────────────────────────

def test_strategies_sorted_by_mtime_desc(client, strategies_dir):
    """Scenario: Strategies present — newest-first sort by mtime."""
    f1 = strategies_dir / "alpha_strategy.yaml"
    f1.write_text("name: alpha")
    time.sleep(0.05)  # ensure different mtime on Windows (1ms resolution)
    f2 = strategies_dir / "beta_strategy.yaml"
    f2.write_text("name: beta")

    resp = client.get("/api/nautilus/live/strategies")

    assert resp.status_code == 200
    data = resp.json()
    assert "strategies" in data
    assert len(data["strategies"]) == 2
    # beta created last → mtime newer → should be first
    # live_routes.py L417 uses p.stem (base name without .yaml suffix)
    assert data["strategies"][0] == "beta_strategy"
    assert data["strategies"][1] == "alpha_strategy"


# ── 4.2: GET /strategies returns [] when directory empty ─────────────────────

def test_strategies_empty_dir(client, strategies_dir):
    """Scenario: No strategies found — empty list returned with HTTP 200."""
    resp = client.get("/api/nautilus/live/strategies")

    assert resp.status_code == 200
    assert resp.json() == {"strategies": []}


# ── 4.3 (part A): POST /start spawns with correct venv python and strategy ───

def test_start_spawns_correct_cmd(client, fake_venv):
    """Scenario: Successful start — subprocess spawned with .venv-nautilus python + --strategy."""
    mock_proc = _make_mock_proc(pid=99001)

    with patch("subprocess.Popen", return_value=mock_proc) as mock_popen, \
         patch("asyncio.create_task", side_effect=_closed_task):
        resp = client.post(
            "/api/nautilus/live/start",
            json={"strategy": "momentum_long", "capital": 500.0, "leverage": 5},
        )

    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "started"
    assert data["pid"] == 99001
    assert data["strategy"] == "momentum_long"

    assert mock_popen.called
    cmd = mock_popen.call_args[0][0]
    assert cmd[0] == fake_venv, "Must use the configured .venv-nautilus python"
    assert "--strategy" in cmd
    assert "momentum_long" in cmd
    assert "--capital" in cmd
    assert "500.0" in cmd
    assert "--leverage" in cmd
    assert "5" in cmd


# ── 4.3 (part B): testnet exclusion — hard safety boundary ───────────────────

def test_start_no_testnet_args(client, fake_venv):
    """Scenario: Testnet exclusion (hard boundary) — --testnet-exec and --testnet absent."""
    mock_proc = _make_mock_proc(pid=99002)

    with patch("subprocess.Popen", return_value=mock_proc) as mock_popen, \
         patch("asyncio.create_task", side_effect=_closed_task):
        resp = client.post(
            "/api/nautilus/live/start",
            json={"strategy": "any_strategy"},
        )

    assert resp.status_code == 200
    assert mock_popen.called

    cmd = mock_popen.call_args[0][0]
    assert "--testnet-exec" not in cmd, (
        "SAFETY VIOLATION: --testnet-exec found in paper session args"
    )
    assert "--testnet" not in cmd, (
        "SAFETY VIOLATION: --testnet found in paper session args"
    )


# ── 4.4: POST /start returns 409 on second start ─────────────────────────────

def test_start_409_when_already_live(client, fake_venv):
    """Scenario: Duplicate start — 409 when a paper session is already running."""
    # Simulate a running session via module state
    live_routes_mod._paper_process = _make_mock_proc(pid=99003)
    live_routes_mod._paper_strategy = "some_strategy"
    live_routes_mod._paper_started_ts = time.time()

    with patch("subprocess.Popen") as mock_popen:
        resp = client.post(
            "/api/nautilus/live/start",
            json={"strategy": "momentum_long"},
        )

    assert resp.status_code == 409
    assert not mock_popen.called, "Popen must NOT be called when 409 guard fires"


# ── 4.5: POST /start returns 400 when NAUTILUS_VENV_PATH unset ───────────────

def test_start_400_when_venv_missing(client):
    """Scenario: Venv not configured — HTTP 400 raised before any subprocess is spawned."""
    # Patch _get_paper_venv_python to raise 400 (simulates missing/invalid NAUTILUS_VENV_PATH)
    with patch.object(
        live_routes_mod,
        "_get_paper_venv_python",
        side_effect=HTTPException(status_code=400, detail="NAUTILUS_VENV_PATH not configured"),
    ), patch("subprocess.Popen") as mock_popen:
        resp = client.post(
            "/api/nautilus/live/start",
            json={"strategy": "momentum_long"},
        )

    assert resp.status_code == 400
    assert not mock_popen.called, "Popen must NOT be called when venv is missing"


# ── 4.6: POST /stop writes stop-file ─────────────────────────────────────────

def test_stop_writes_stop_file(client):
    """Scenario: Stop requested while running — stop-file is written, response ok."""
    live_routes_mod._paper_process = _make_mock_proc(pid=99004)
    live_routes_mod._paper_strategy = "some_strategy"
    live_routes_mod._paper_started_ts = time.time()

    resp = client.post("/api/nautilus/live/stop")

    assert resp.status_code == 200
    assert resp.json()["status"] == "stop_requested"
    assert live_routes_mod._STOP_FILE.exists(), "Stop-file must have been written"


# ── 4.7: POST /start removes stale stop-file BEFORE Popen ────────────────────

def test_start_removes_stale_stop_file_before_popen(client, fake_venv):
    """Scenario: Stale stop-file cleaned on start — deleted BEFORE subprocess.Popen call."""
    # Create a stale stop-file from a previous (crashed) session
    live_routes_mod._STOP_FILE.parent.mkdir(parents=True, exist_ok=True)
    live_routes_mod._STOP_FILE.write_text("stale")
    assert live_routes_mod._STOP_FILE.exists(), "Precondition: stale stop-file must exist"

    stop_file_existed_at_popen: list[bool] = []
    # Pre-create the mock proc OUTSIDE the patch context so that MagicMock(spec=subprocess.Popen)
    # does not try to spec against the already-patched (Mock) object.
    prebuilt_proc = _make_mock_proc(pid=99005)

    def capturing_popen(cmd, **kwargs):
        # Record whether the stop-file existed at the moment Popen is called
        stop_file_existed_at_popen.append(live_routes_mod._STOP_FILE.exists())
        return prebuilt_proc

    with patch("subprocess.Popen", side_effect=capturing_popen), \
         patch("asyncio.create_task", side_effect=_closed_task):
        resp = client.post(
            "/api/nautilus/live/start",
            json={"strategy": "momentum_long"},
        )

    assert resp.status_code == 200
    assert len(stop_file_existed_at_popen) == 1, "Popen must have been called exactly once"
    assert stop_file_existed_at_popen[0] is False, (
        "Stop-file must be DELETED before Popen is called (stale-file safety)"
    )


# ── S-001: POST /start rejects path-traversal / malformed strategy names ─────

@pytest.mark.parametrize(
    "bad",
    ["../../etc/passwd", "foo/bar", "has space", "", "a\\b", "--testnet", "--testnet-exec", "-x", ".hidden"],
)
def test_start_422_rejects_bad_strategy(client, fake_venv, bad):
    """Hardening: path separators/spaces/empty AND dash/dot-prefixed names are rejected (422), no spawn.

    The dash-prefixed cases (--testnet, -x) matter: without the leading-alphanumeric
    rule they'd pass to the runner's argparse as flags and spawn a dead process that
    still reported HTTP 200 'started'.
    """
    with patch("subprocess.Popen") as mock_popen:
        resp = client.post("/api/nautilus/live/start", json={"strategy": bad})

    assert resp.status_code == 422, f"Expected 422 for strategy={bad!r}, got {resp.status_code}"
    assert not mock_popen.called, "Popen must NOT be called for a rejected strategy name"


# ── S-002: POST /stop is idempotent when no session is running ───────────────

def test_stop_when_not_running(client):
    """Scenario: Stop while not running — idempotent, no stop-file written, no error."""
    # No session in module state (reset by fixture).
    resp = client.post("/api/nautilus/live/stop")

    assert resp.status_code == 200
    assert resp.json()["status"] == "not_running"
    assert not live_routes_mod._STOP_FILE.exists(), (
        "No stop-file should be written when there is no running session"
    )


# ═══════════════════════════════════════════════════════════════════════════════
# PR1 Round 2 — SIGINT graceful stop: double-stop guard unit tests
# ═══════════════════════════════════════════════════════════════════════════════

def test_signal_handler_schedules_stop_once():
    """Scenario: Ctrl+C during running session — schedules node.stop() exactly once.

    Spec: When SIGINT is received, _shutdown_requested is set True and
    node.stop() is scheduled via call_soon_threadsafe on the kernel loop.
    """
    shutdown = threading.Event()
    mock_node = MagicMock()
    mock_log = MagicMock()

    handler = run_live_nautilus._build_signal_handler(
        mock_node, shutdown, mock_log
    )

    # First signal: should schedule stop
    handler(signal.SIGINT, None)

    assert shutdown.is_set(), "shutdown_requested must be set after first signal"
    mock_node.kernel.loop.call_soon_threadsafe.assert_called_once_with(mock_node.stop)
    mock_log.info.assert_called_with(
        "Shutdown signal received (%s) — stopping TradingNode...", signal.SIGINT
    )


def test_signal_handler_double_guard_noop():
    """Scenario: Double SIGINT guard — second signal is a no-op.

    Spec: When _shutdown_requested is already True, a second SIGINT does NOT
    schedule another node.stop() call. Shutdown proceeds exactly once.
    """
    shutdown = threading.Event()
    shutdown.set()  # simulate already-shutting-down state
    mock_node = MagicMock()
    mock_log = MagicMock()

    handler = run_live_nautilus._build_signal_handler(
        mock_node, shutdown, mock_log
    )

    # Second signal: should be a complete no-op
    handler(signal.SIGINT, None)

    mock_node.kernel.loop.call_soon_threadsafe.assert_not_called()
    mock_log.info.assert_not_called()


def test_signal_handler_stopfile_no_interfere():
    """Scenario: Stop-file watcher and SIGINT coexist without double-stop.

    Spec: When stop-file triggers shutdown via watcher thread AND SIGINT arrives
    concurrently, the _shutdown_requested guard prevents a duplicate node.stop().
    The handler must schedule stop on first call and ignore subsequent ones.
    """
    shutdown = threading.Event()
    mock_node = MagicMock()
    mock_log = MagicMock()

    handler = run_live_nautilus._build_signal_handler(
        mock_node, shutdown, mock_log
    )

    # First trigger (could be stop-file watcher or SIGINT — same handler logic)
    handler(signal.SIGTERM, None)

    assert shutdown.is_set()
    first_call_count = mock_node.kernel.loop.call_soon_threadsafe.call_count

    # Concurrent SIGINT arrives — must be no-op
    handler(signal.SIGINT, None)

    # No additional schedule
    assert mock_node.kernel.loop.call_soon_threadsafe.call_count == first_call_count
    # shutdown stays set
    assert shutdown.is_set()
