"""Smoke tests for backend_nautilus/api/live_routes.py.

Tests run without the Nautilus venv — validates routing, file-absent behavior,
and snapshot serving. WebSocket endpoint is tested with a mock mtime.

Run:
    pytest backend_nautilus/tests/test_api_live.py -v
"""
from __future__ import annotations

import json
import math
import os
import tempfile
import time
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
    """Returns snapshot JSON when file exists, is valid, and the heartbeat is fresh."""
    snapshot = {
        "status": "running",
        "strategy": "test_strategy",
        "capital": 510.0,
        "heartbeat_ts": int(time.time() * 1000),  # fresh: now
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


# ── Freshness guard — stale/orphan snapshot served as offline ─────────────────

def test_get_state_offline_when_stale_heartbeat(client, tmp_path):
    """REGRESSION: a 'running' snapshot with an old heartbeat (orphan file from a
    dead session) must be reported as offline, not served as live frozen data."""
    snapshot = {
        "status": "running",
        "strategy": "old_session",
        "capital": 500.0,
        # Heartbeat far in the past — the exact shape of the observed bug
        # (May-26 orphan file shown behind a green LIVE badge).
        "heartbeat_ts": 1748000000000,
    }
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text(json.dumps(snapshot), encoding="utf-8")

    import backend_nautilus.api.live_routes as mod
    with patch.object(mod, "_SNAPSHOT_FILE", snap_file):
        resp = client.get("/api/nautilus/live/state")

    assert resp.status_code == 200
    assert resp.json()["status"] == "offline"


def test_snapshot_is_fresh_truth_table(tmp_path):
    """_snapshot_is_fresh: running+recent → True; offline/stale/no-hb-old-file → False."""
    import backend_nautilus.api.live_routes as mod

    now_ms = int(time.time() * 1000)
    # running + recent heartbeat → fresh
    assert mod._snapshot_is_fresh({"status": "running", "heartbeat_ts": now_ms}) is True
    # running + old heartbeat → stale
    assert mod._snapshot_is_fresh({"status": "running", "heartbeat_ts": 1748000000000}) is False
    # not running → never fresh
    assert mod._snapshot_is_fresh({"status": "offline"}) is False
    assert mod._snapshot_is_fresh({}) is False

    # No heartbeat field → fall back to file mtime. Fresh file → True.
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text(json.dumps({"status": "running"}), encoding="utf-8")
    with patch.object(mod, "_SNAPSHOT_FILE", snap_file):
        assert mod._snapshot_is_fresh({"status": "running"}) is True
        # Old file mtime → stale
        old = time.time() - (mod._HEARTBEAT_STALE_S + 5)
        os.utime(snap_file, (old, old))
        assert mod._snapshot_is_fresh({"status": "running"}) is False


def test_session_is_live_false_on_stale_orphan(tmp_path):
    """_session_is_live must not treat a stale orphan snapshot as a live session."""
    import backend_nautilus.api.live_routes as mod
    snapshot = {"status": "running", "heartbeat_ts": 1748000000000}
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text(json.dumps(snapshot), encoding="utf-8")
    with patch.object(mod, "_paper_process", None), \
         patch.object(mod, "_SNAPSHOT_FILE", snap_file):
        assert mod._session_is_live() is False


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


# ── FIX #5: list_strategies returns bare stem names (no .yaml suffix) ─────────

def test_list_strategies_returns_bare_names(client, tmp_path):
    """list_strategies must return stems without .yaml so /start does not
    receive 'foo.yaml' and the runner never constructs 'foo.yaml.yaml'."""
    (tmp_path / "momentum_long.yaml").write_text("name: momentum_long", encoding="utf-8")
    (tmp_path / "absorption_fade.yaml").write_text("name: absorption_fade", encoding="utf-8")

    import backend_nautilus.api.live_routes as mod
    with patch.object(mod, "_STRATEGIES_DIR", tmp_path):
        resp = client.get("/api/nautilus/live/strategies")

    assert resp.status_code == 200
    names = resp.json()["strategies"]
    # Must be bare stems, not 'momentum_long.yaml'
    for name in names:
        assert not name.endswith(".yaml"), (
            f"list_strategies returned '{name}' with .yaml suffix — "
            "runner would construct '{name}.yaml' which does not exist"
        )
    assert set(names) == {"momentum_long", "absorption_fade"}


# ── Capital validation — non-finite, zero, negative ─────────────────────────

class TestCapitalValidation:
    """Pydantic model-level tests for StartPaperBody.capital validation."""

    @staticmethod
    def _make_body(capital=None, strategy="test_strat"):
        from backend_nautilus.api.live_routes import StartPaperBody
        return StartPaperBody(strategy=strategy, capital=capital)

    def test_capital_nan_rejected(self):
        """NaN capital must be rejected with a validation error."""
        from pydantic import ValidationError
        with pytest.raises(ValidationError):
            self._make_body(capital=float("nan"))

    def test_capital_pos_inf_rejected(self):
        """+inf capital must be rejected with a validation error."""
        from pydantic import ValidationError
        with pytest.raises(ValidationError):
            self._make_body(capital=float("inf"))

    def test_capital_neg_inf_rejected(self):
        """-inf capital must be rejected with a validation error."""
        from pydantic import ValidationError
        with pytest.raises(ValidationError):
            self._make_body(capital=float("-inf"))

    def test_capital_zero_rejected(self):
        """Zero capital must be rejected."""
        from pydantic import ValidationError
        with pytest.raises(ValidationError):
            self._make_body(capital=0.0)

    def test_capital_negative_rejected(self):
        """Negative capital must be rejected."""
        from pydantic import ValidationError
        with pytest.raises(ValidationError):
            self._make_body(capital=-1.0)

    def test_capital_none_accepted(self):
        """None capital is accepted (optional field)."""
        body = self._make_body(capital=None)
        assert body.capital is None

    def test_capital_positive_accepted(self):
        """Positive capital is accepted."""
        body = self._make_body(capital=500.0)
        assert body.capital == 500.0


# ── Leverage validation ────────────────────────────────────────────────────

def test_leverage_out_of_range_rejected():
    """Leverage outside 1-125 must be rejected."""
    from pydantic import ValidationError
    from backend_nautilus.api.live_routes import StartPaperBody
    for bad in (0, -1, 126, 200):
        with pytest.raises(ValidationError):
            StartPaperBody(strategy="test", leverage=bad)


def test_leverage_in_range_accepted():
    """Leverage 1-125 is accepted."""
    from backend_nautilus.api.live_routes import StartPaperBody
    for good in (1, 10, 125):
        body = StartPaperBody(strategy="test", leverage=good)
        assert body.leverage == good


# ── _discover_sessions: legacy exit_wedged status preserved ────────────────

def test_discover_sessions_legacy_exit_wedged_preserved(tmp_path):
    """REGRESSION: _discover_sessions must surface exit_wedged for legacy singleton,
    not mask it as 'running'."""
    import backend_nautilus.api.live_routes as mod

    now_ms = int(time.time() * 1000)
    snapshot = {
        "status": "exit_wedged",
        "strategy": "momentum_long",
        "heartbeat_ts": now_ms,
        "capital": 1000.0,
    }
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text(json.dumps(snapshot), encoding="utf-8")

    sessions_dir = tmp_path / "sessions"
    sessions_dir.mkdir(exist_ok=True)

    with patch.object(mod, "_SNAPSHOT_FILE", snap_file), \
         patch.object(mod, "_SESSIONS_DIR", sessions_dir):
        sessions = mod._discover_sessions()

    legacy = [s for s in sessions if s["session_id"] == "_legacy"]
    assert len(legacy) == 1, "Legacy singleton must be present"
    assert legacy[0]["status"] == "exit_wedged", (
        f"Expected 'exit_wedged', got '{legacy[0]['status']}' — "
        "legacy branch must preserve snapshot status"
    )
    assert legacy[0]["fresh"] is True, (
        "exit_wedged with fresh heartbeat must report fresh=true"
    )


def test_discover_sessions_legacy_offline_when_no_file(tmp_path):
    """When the legacy snapshot file does not exist, _discover_sessions
    must not include the _legacy entry (no phantom sessions)."""
    import backend_nautilus.api.live_routes as mod

    sessions_dir = tmp_path / "sessions"
    sessions_dir.mkdir(exist_ok=True)

    with patch.object(mod, "_SNAPSHOT_FILE", tmp_path / "nonexistent.json"), \
         patch.object(mod, "_SESSIONS_DIR", sessions_dir):
        sessions = mod._discover_sessions()

    legacy = [s for s in sessions if s["session_id"] == "_legacy"]
    assert len(legacy) == 0, (
        "Legacy entry must not appear when snapshot file is absent"
    )


# ── P0-2: watcher race — old watcher does not clear newer process globals ─────

def test_watcher_does_not_clear_newer_process_globals():
    """P0-2: old watcher must not clear globals of a new process.

    When a new /start is issued while an old watcher is still awaiting the
    previous process, the old watcher's finally block must detect that
    ``_paper_process`` no longer points to the watched process and skip
    clearing the globals — otherwise it would wipe the new session's state.
    """
    import asyncio
    import subprocess
    from unittest.mock import patch

    import backend_nautilus.api.live_routes as mod

    # Simulate: new process started, globals point to new proc
    fake_new = subprocess.Popen(["python", "-c", "import time; time.sleep(0.1)"])
    fake_new_pid = fake_new.pid
    fake_old = subprocess.Popen(["python", "-c", "import time; time.sleep(0.1)"])
    fake_old.wait()  # old process already exited

    try:
        # Set module globals to new process BEFORE calling watcher
        with patch.object(mod, "_paper_process", fake_new), \
             patch.object(mod, "_paper_pid", fake_new_pid), \
             patch.object(mod, "_paper_strategy", "new_strat"), \
             patch.object(mod, "_paper_started_ts", 1000.0):
            # Run watcher for the OLD process — it must NOT clear the globals
            # because _paper_process is now the new process, not the old one.
            loop = asyncio.new_event_loop()
            try:
                loop.run_until_complete(mod._watch_paper_process(fake_old))
            finally:
                loop.close()

            # Assert INSIDE the patch — globals must still point to new process
            assert mod._paper_process is fake_new, (
                "Old watcher cleared _paper_process even though a newer process was active"
            )
            assert mod._paper_strategy == "new_strat", (
                "Old watcher cleared _paper_strategy of a newer process"
            )
            assert mod._paper_pid == fake_new_pid, (
                "Old watcher cleared _paper_pid of a newer process"
            )
    finally:
        fake_new.terminate()
        fake_new.wait()


# ── P0-1: per-session /stop during startup ─────────────────────────────────────

def test_per_session_stop_during_startup_creates_dir(client, tmp_path):
    """P1-1: per-session stop works for a just-started session before publisher
    creates the session directory."""
    import backend_nautilus.api.live_routes as mod

    sessions_dir = tmp_path / "sessions"
    # No session directory exists yet (simulates startup before first snapshot)
    session_id = "test_strat_20260626_120000"

    with patch.object(mod, "_SESSIONS_DIR", sessions_dir), \
         patch.object(mod, "_paper_strategy", "test_strat"), \
         patch.object(mod, "_paper_session_id", session_id), \
         patch.object(mod, "_paper_pid", 12345):
        resp = client.post(
            "/api/nautilus/live/stop",
            params={"session_id": session_id},
        )

    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "stop_requested", (
        f"Expected stop_requested, got {data}"
    )
    stop_path = sessions_dir / session_id / "stop.request"
    assert stop_path.exists(), (
        "stop.request must be created when session_id matches current strategy "
        "even though the session directory did not exist before"
    )


def test_per_session_stop_bogus_id_no_current_session(client, tmp_path):
    """P1-1: per-session stop for a bogus session_id with no matching current
    session must return not_running without creating directories."""
    import backend_nautilus.api.live_routes as mod

    sessions_dir = tmp_path / "sessions"
    session_id = "nonexistent_bogus_999"

    with patch.object(mod, "_SESSIONS_DIR", sessions_dir), \
         patch.object(mod, "_paper_strategy", None), \
         patch.object(mod, "_paper_pid", None):
        resp = client.post(
            "/api/nautilus/live/stop",
            params={"session_id": session_id},
        )

    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "not_running", (
        f"Expected not_running for bogus id, got {data}"
    )
    # Must not create arbitrary dirs for bogus IDs
    assert not (sessions_dir / session_id).exists(), (
        "Must NOT create directory for bogus session ID"
    )


# ── P1-2: hardcoded paths no longer contain local user path ───────────────────

def test_live_config_data_dir_is_relative():
    """P1-2: LiveConfig default data_dir must be a relative path (not hardcoded
    absolute user path)."""
    from backend_nautilus.live.config import LiveConfig
    cfg = LiveConfig()
    assert "C:/Users/" not in str(cfg.data_dir), (
        f"data_dir must not contain hardcoded user path: {cfg.data_dir!r}"
    )
    # Must be a simple relative path, not an absolute one
    import os
    assert not os.path.isabs(str(cfg.data_dir)), (
        f"data_dir must be relative, got absolute: {cfg.data_dir!r}"
    )


# ── Rapid Start→Stop cutoff: RTB_STOP_CLEANUP_CUTOFF_TS passed to child ────────

def test_start_passes_stop_cleanup_cutoff_to_child(tmp_path):
    """/start must pass RTB_STOP_CLEANUP_CUTOFF_TS via env so the child
    can distinguish a legitimate stop request (created after /start returns)
    from a stale orphan from a prior crashed process.

    The cutoff is captured AFTER stale-stop cleanup and BEFORE Popen,
    guaranteeing that any stop-file created by a /stop call issued after
    /start returns has mtime >= cutoff and survives child boot cleanup.
    """
    import os
    import subprocess
    import time
    from unittest.mock import patch, MagicMock

    import backend_nautilus.api.live_routes as mod
    from backend_nautilus.api.live_routes import StartPaperBody

    # Capture the env dict passed to Popen
    _captured_env: dict = {}
    _orig_popen = subprocess.Popen

    def _fake_popen(cmd, **kwargs):
        nonlocal _captured_env
        _captured_env = dict(kwargs.get("env", {}))
        # Return a mock process that looks alive
        proc = MagicMock()
        proc.pid = 99999
        proc.poll.return_value = None
        return proc

    body = StartPaperBody(strategy="momentum_long")
    _session_log = tmp_path / "live_paper_session.log"

    with patch.object(mod, "_session_is_live", return_value=False), \
         patch.object(mod, "_get_paper_venv_python", return_value="python"), \
         patch.object(mod, "_SESSION_LOG", _session_log), \
         patch.object(mod, "_STOP_FILE", MagicMock()), \
         patch("subprocess.Popen", _fake_popen), \
         patch.object(mod, "asyncio") as mock_asyncio:
        # Call the locked start logic synchronously
        import asyncio
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(mod._start_paper_session_locked(body))
        finally:
            loop.close()

    assert "RTB_STOP_CLEANUP_CUTOFF_TS" in _captured_env, (
        "RTB_STOP_CLEANUP_CUTOFF_TS must be passed to child subprocess"
    )
    cutoff_val = _captured_env["RTB_STOP_CLEANUP_CUTOFF_TS"]
    # Must be a valid float timestamp string
    cutoff_float = float(cutoff_val)
    now = time.time()
    # Cutoff must be within the last few seconds (captured right before Popen)
    assert 0 < cutoff_float <= now, (
        f"cutoff_ts={cutoff_val!r} must be a positive timestamp <= now ({now})"
    )
    # It must be recent — no more than 5s old (test runs fast)
    assert now - cutoff_float < 5.0, (
        f"cutoff_ts={cutoff_val!r} is too old (>{5}s ago); "
        "it must be captured immediately before Popen"
    )


# ── JD round-2 NEW-1: WS must not mask reconciliation_refused as offline ───────

def test_ws_live_sends_reconciliation_refused_as_snapshot_not_offline(client, tmp_path):
    """REGRESSION (JD round-2 NEW-1): a mainnet arm-refusal diagnostic snapshot
    (status='reconciliation_refused') must reach the client as
    {"type": "snapshot", "data": {...}} — NOT {"type": "offline"}.

    Before the fix, `_snapshot_is_fresh()` returned False for
    'reconciliation_refused' (correctly — it is not in _ALIVE_STATUSES, and
    broadening _ALIVE_STATUSES would wrongly mark it "alive" in every other
    consumer). But the WS handler used that same freshness check to decide
    "offline", collapsing the refusal diagnostic into a generic
    "ENGINE OFFLINE" frame and erasing the refusal reason for the WS-connected
    cockpit (the default view, sessionId=null). The REST /state endpoints
    already passed the snapshot through untouched — this test locks in that
    the WS path now does too, via an explicit pass-through BEFORE the
    freshness->offline conversion (not by broadening _ALIVE_STATUSES).
    """
    import backend_nautilus.api.live_routes as mod

    snapshot = {
        "status": "reconciliation_refused",
        "strategy": "momentum_long",
        "mode": "mainnet",
        "reason": "position mismatch",
        "persisted_position": {"side": "long"},
        "portfolio": "OPEN",
        # No heartbeat_ts on purpose — this snapshot is written once at
        # refusal time (node never calls node.run()), so the mtime fallback
        # in _snapshot_is_fresh applies and would normally read as stale too.
    }
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text(json.dumps(snapshot), encoding="utf-8")

    with patch.object(mod, "_SNAPSHOT_FILE", snap_file):
        with client.websocket_connect("/ws/nautilus/live") as ws:
            msg = ws.receive_json()

    assert msg["type"] == "snapshot", (
        f"Expected a pass-through snapshot frame for reconciliation_refused, "
        f"got {msg!r} — the refusal reason must not be masked as offline"
    )
    assert msg["data"]["status"] == "reconciliation_refused"
    assert msg["data"]["reason"] == "position mismatch"


def test_ws_live_still_sends_offline_for_absent_file(client, tmp_path):
    """Sanity check: the reconciliation_refused pass-through must not swallow
    the ordinary offline case (no snapshot file at all)."""
    import backend_nautilus.api.live_routes as mod

    with patch.object(mod, "_SNAPSHOT_FILE", tmp_path / "nonexistent.json"):
        with client.websocket_connect("/ws/nautilus/live") as ws:
            msg = ws.receive_json()

    assert msg == {"type": "offline"}


# ── NEW-4: _discover_sessions surfaces "refused" ──────────────────────────────

def test_discover_sessions_legacy_reports_refused(tmp_path):
    """NEW-4: a legacy singleton snapshot with status=reconciliation_refused
    must report status='refused' in /sessions, not fall through to 'offline'."""
    import backend_nautilus.api.live_routes as mod

    snapshot = {
        "status": "reconciliation_refused",
        "strategy": "momentum_long",
        "mode": "mainnet",
        "reason": "position mismatch",
    }
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text(json.dumps(snapshot), encoding="utf-8")

    sessions_dir = tmp_path / "sessions"
    sessions_dir.mkdir(exist_ok=True)

    with patch.object(mod, "_SNAPSHOT_FILE", snap_file), \
         patch.object(mod, "_SESSIONS_DIR", sessions_dir):
        sessions = mod._discover_sessions()

    legacy = [s for s in sessions if s["session_id"] == "_legacy"]
    assert len(legacy) == 1
    assert legacy[0]["status"] == "refused"


def test_discover_sessions_per_session_reports_refused(tmp_path):
    """NEW-4: a per-session snapshot with status=reconciliation_refused must
    report status='refused' in /sessions."""
    import backend_nautilus.api.live_routes as mod

    sessions_dir = tmp_path / "sessions"
    session_dir = sessions_dir / "momentum_long_20260707_120000"
    session_dir.mkdir(parents=True)
    snapshot = {
        "status": "reconciliation_refused",
        "strategy": "momentum_long",
        "mode": "mainnet",
        "reason": "position mismatch",
    }
    (session_dir / "snapshot.json").write_text(json.dumps(snapshot), encoding="utf-8")

    with patch.object(mod, "_SNAPSHOT_FILE", tmp_path / "nonexistent.json"), \
         patch.object(mod, "_SESSIONS_DIR", sessions_dir):
        sessions = mod._discover_sessions()

    assert len(sessions) == 1
    assert sessions[0]["status"] == "refused"


# ── NEW-7/NEW-8: /start 409 guard + POST /clear-diagnostic ───────────────────

def test_start_refuses_409_when_reconciliation_refused_present(client, tmp_path):
    """NEW-7: /start must refuse with 409 (before any spawn) when the target
    singleton snapshot carries a reconciliation_refused diagnostic."""
    import backend_nautilus.api.live_routes as mod

    snapshot = {"status": "reconciliation_refused", "reason": "position mismatch"}
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text(json.dumps(snapshot), encoding="utf-8")

    with patch.object(mod, "_SNAPSHOT_FILE", snap_file), \
         patch.object(mod, "_get_paper_venv_python", return_value="python"), \
         patch("subprocess.Popen") as popen:
        resp = client.post("/api/nautilus/live/start", json={"strategy": "momentum_long"})

    assert resp.status_code == 409
    popen.assert_not_called()


def test_start_allowed_when_no_diagnostic_present(client, tmp_path):
    """Sanity check: the 409 guard must not fire for an ordinary offline/absent
    snapshot — /start must still succeed."""
    import backend_nautilus.api.live_routes as mod
    mock_proc = MagicMock()
    mock_proc.pid = 6001

    with patch.object(mod, "_SNAPSHOT_FILE", tmp_path / "nonexistent.json"), \
         patch.object(mod, "_get_paper_venv_python", return_value="python"), \
         patch.object(mod, "_session_is_live", return_value=False), \
         patch.object(mod, "_SESSION_LOG", tmp_path / "session.log"), \
         patch.object(mod, "_STOP_FILE", tmp_path / "stop.request"), \
         patch("subprocess.Popen", return_value=mock_proc):
        resp = client.post("/api/nautilus/live/start", json={"strategy": "momentum_long"})

    assert resp.status_code == 200
    assert resp.json()["status"] == "started"


def test_clear_diagnostic_deletes_refused_snapshot(client, tmp_path):
    """NEW-8: clear-diagnostic deletes a reconciliation_refused snapshot and
    returns {"status": "cleared"}."""
    import backend_nautilus.api.live_routes as mod

    snapshot = {"status": "reconciliation_refused", "reason": "position mismatch"}
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text(json.dumps(snapshot), encoding="utf-8")

    with patch.object(mod, "_SNAPSHOT_FILE", snap_file):
        resp = client.post("/api/nautilus/live/clear-diagnostic")

    assert resp.status_code == 200
    assert resp.json() == {"status": "cleared"}
    assert not snap_file.exists()


def test_clear_diagnostic_noop_when_absent(client, tmp_path):
    """NEW-8: clear-diagnostic is a no-op (200, {"status": "noop"}) when no
    snapshot file exists at the target path."""
    import backend_nautilus.api.live_routes as mod

    with patch.object(mod, "_SNAPSHOT_FILE", tmp_path / "nonexistent.json"):
        resp = client.post("/api/nautilus/live/clear-diagnostic")

    assert resp.status_code == 200
    assert resp.json() == {"status": "noop"}


def test_clear_diagnostic_409_on_normal_running_snapshot(client, tmp_path):
    """NEW-8: clear-diagnostic must NEVER delete a live/normal snapshot —
    refuses with 409 when status != reconciliation_refused."""
    import backend_nautilus.api.live_routes as mod

    snapshot = {"status": "running", "strategy": "momentum_long", "capital": 500.0}
    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text(json.dumps(snapshot), encoding="utf-8")

    with patch.object(mod, "_SNAPSHOT_FILE", snap_file):
        resp = client.post("/api/nautilus/live/clear-diagnostic")

    assert resp.status_code == 409
    assert snap_file.exists(), "a non-diagnostic snapshot must never be deleted"


def test_clear_diagnostic_409_on_corrupted_snapshot(client, tmp_path):
    """NEW-8: an existing-but-unparseable file must never be blindly deleted
    (fail-closed) — refuses with 409 rather than treating it as absent."""
    import backend_nautilus.api.live_routes as mod

    snap_file = tmp_path / "live_state_snapshot.json"
    snap_file.write_text("{broken json{{", encoding="utf-8")

    with patch.object(mod, "_SNAPSHOT_FILE", snap_file):
        resp = client.post("/api/nautilus/live/clear-diagnostic")

    assert resp.status_code == 409
    assert snap_file.exists()


def test_clear_diagnostic_per_session_deletes_refused(client, tmp_path):
    """NEW-8: clear-diagnostic also works for a per-session snapshot path."""
    import backend_nautilus.api.live_routes as mod

    sessions_dir = tmp_path / "sessions"
    session_dir = sessions_dir / "momentum_long_20260707_120000"
    session_dir.mkdir(parents=True)
    snap_path = session_dir / "snapshot.json"
    snap_path.write_text(
        json.dumps({"status": "reconciliation_refused", "reason": "position mismatch"}),
        encoding="utf-8",
    )

    with patch.object(mod, "_SESSIONS_DIR", sessions_dir):
        resp = client.post(
            "/api/nautilus/live/clear-diagnostic",
            params={"session_id": "momentum_long_20260707_120000"},
        )

    assert resp.status_code == 200
    assert resp.json() == {"status": "cleared"}
    assert not snap_path.exists()


def test_clear_diagnostic_invalid_session_id_400(client):
    """NEW-8: an invalid session_id (path traversal / bad chars) is rejected
    with 400, mirroring /stop and /flatten's validation."""
    resp = client.post(
        "/api/nautilus/live/clear-diagnostic",
        params={"session_id": "../../etc/passwd"},
    )
    assert resp.status_code == 400
