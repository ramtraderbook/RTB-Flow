"""Scenario-level contract tests for supervisor data safety invariants.

Tests cover: BackendTrust dataclass, healthy:true gate, trust escalation,
heartbeat consistency, and UTC day boundaries.

Run with:
    python -m pytest backend/tests/test_supervisor_reliability.py -v
"""
from __future__ import annotations

import os

import pytest

from scripts.supervisor import PortProbe


def _probe_port_from_pid_fn(pid_fn):
    """Adapt a legacy ``pid_fn(port) -> int | None`` test fake into an
    equivalent ``_probe_port(port) -> PortProbe`` fake.

    ``_get_backend_trust``/``_is_port_8000_trusted``/the main loop's startup
    orphan sweep now consult ``_probe_port`` directly (tri-state probe)
    instead of the legacy ``_get_pid_from_port`` wrapper — this adapter lets
    existing end-to-end ``_run_supervisor_loop`` tests keep expressing their
    scenarios as a simple pid-per-call function while exercising the real
    tri-state call path.
    """
    def _probe(port):
        pid = pid_fn(port)
        if pid is None:
            return PortProbe(state="free", pid=None, reason="TCP connect refused (test fake)")
        return PortProbe(state="occupied", pid=pid, reason="TCP connected + netstat LISTENING (test fake)")
    return _probe


# ═══════════════════════════════════════════════════════════════════════════════
# Phase 1 Tests — Foundation
# ═══════════════════════════════════════════════════════════════════════════════


class TestBackendTrustDataclass:
    """BackendTrust frozen dataclass with status, pid, reason fields."""

    def test_backend_trust_free(self):
        """Free port → status='free', pid=None, reason describes free state."""
        from scripts.supervisor import BackendTrust

        bt = BackendTrust(status="free", pid=None, reason="port 8000 is free")
        assert bt.status == "free"
        assert bt.pid is None
        assert "free" in bt.reason.lower()

    def test_backend_trust_trusted(self):
        """Trusted occupant → status='trusted', pid=the occupant."""
        from scripts.supervisor import BackendTrust

        bt = BackendTrust(status="trusted", pid=4242, reason="project-owned uvicorn")
        assert bt.status == "trusted"
        assert bt.pid == 4242
        assert "project" in bt.reason.lower()

    def test_backend_trust_untrusted(self):
        """Untrusted occupant → status='untrusted', pid=the occupant."""
        from scripts.supervisor import BackendTrust

        bt = BackendTrust(status="untrusted", pid=9999, reason="non-project process")
        assert bt.status == "untrusted"
        assert bt.pid == 9999
        assert "non-project" in bt.reason.lower()

    def test_backend_trust_is_frozen(self):
        """BackendTrust is frozen — cannot modify fields after construction."""
        from scripts.supervisor import BackendTrust

        bt = BackendTrust(status="free", pid=None, reason="free")
        with __import__("pytest").raises(__import__("dataclasses").FrozenInstanceError):
            bt.status = "trusted"  # type: ignore[misc]

    def test_backend_trust_repr(self):
        """repr() includes all fields for debugging."""
        from scripts.supervisor import BackendTrust

        bt = BackendTrust(status="trusted", pid=123, reason="project backend")
        r = repr(bt)
        assert "trusted" in r
        assert "123" in r
        assert "project backend" in r


class TestGetBackendTrustHelper:
    """_get_backend_trust() returns BackendTrust for port 8000."""

    def test_port_free_returns_free(self, monkeypatch):
        """When port 8000 is free, returns BackendTrust(status='free').

        Retargeted to mock ``_probe_port`` (tri-state port probe) — the
        legacy ``_get_pid_from_port`` collapse of "free"/"indeterminate"
        into a single None is exactly the bug fixed by the tri-state probe,
        so ``_get_backend_trust`` now consults ``_probe_port`` directly.
        """
        from scripts.supervisor import PortProbe, _get_backend_trust

        monkeypatch.setattr(
            "scripts.supervisor._probe_port",
            lambda port: PortProbe(state="free", pid=None, reason="TCP connect refused on port 8000"),
        )
        result = _get_backend_trust()
        assert result.status == "free"
        assert result.pid is None
        assert "free" in result.reason.lower()

    def test_port_trusted_returns_trusted(self, monkeypatch):
        """When port 8000 is project-owned, returns BackendTrust(status='trusted')."""
        from scripts.supervisor import PortProbe, _get_backend_trust

        trusted_pid = 12345
        monkeypatch.setattr(
            "scripts.supervisor._probe_port",
            lambda port: PortProbe(state="occupied", pid=trusted_pid, reason="occupied"),
        )
        monkeypatch.setattr(
            "scripts.supervisor._is_pid_trusted_backend",
            lambda pid: pid == trusted_pid,
        )
        result = _get_backend_trust()
        assert result.status == "trusted"
        assert result.pid == trusted_pid

    def test_port_untrusted_returns_untrusted(self, monkeypatch):
        """When port 8000 is NOT project-owned, returns BackendTrust(status='untrusted')."""
        from scripts.supervisor import PortProbe, _get_backend_trust

        untrusted_pid = 99999
        monkeypatch.setattr(
            "scripts.supervisor._probe_port",
            lambda port: PortProbe(state="occupied", pid=untrusted_pid, reason="occupied"),
        )
        monkeypatch.setattr(
            "scripts.supervisor._is_pid_trusted_backend",
            lambda pid: False,
        )
        result = _get_backend_trust()
        assert result.status == "untrusted"
        assert result.pid == untrusted_pid
        assert "not project" in result.reason.lower()


class TestHealthyTrueGate:
    """_wait_for_backend MUST require healthy:true, not just HTTP 200."""

    def test_rejects_http_200_without_healthy(self, monkeypatch):
        """HTTP 200 without healthy:true → _wait_for_backend returns False."""
        from scripts.supervisor import BackendTrust, _wait_for_backend

        get_calls: list = []

        def fake_get(path, timeout=5):
            get_calls.append(path)
            return {"status": "ok"}  # missing healthy key

        monkeypatch.setattr("scripts.supervisor._get", fake_get)
        monkeypatch.setattr(
            "scripts.supervisor._get_backend_trust",
            lambda: BackendTrust("trusted", 12345, "project-owned uvicorn backend"),
        )
        # F3: _wait_for_backend now probes _pid_liveness directly (tri-state),
        # not _pid_alive.
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: True)

        # Simulate a 2-second wait with advancing clock
        # _wait_for_backend now beats each poll (C5); no-op it so the poll-gate
        # assertions here don't hit the real state file.
        monkeypatch.setattr("scripts.supervisor._beat", lambda state=None: None)
        _now = [1000.0]
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: _now.__setitem__(0, _now[0] + s))
        monkeypatch.setattr("scripts.supervisor.time.time", lambda: _now[0])

        result = _wait_for_backend(max_wait_s=2.0, backend_pid=12345)
        assert result is False, (
            "_wait_for_backend must reject HTTP 200 without healthy:true"
        )
        assert len(get_calls) >= 1

    def test_rejects_http_200_with_healthy_false(self, monkeypatch):
        """HTTP 200 with healthy:false → _wait_for_backend returns False."""
        from scripts.supervisor import BackendTrust, _wait_for_backend

        def fake_get(path, timeout=5):
            return {"healthy": False, "issues": ["ws disconnected"]}

        monkeypatch.setattr("scripts.supervisor._get", fake_get)
        monkeypatch.setattr(
            "scripts.supervisor._get_backend_trust",
            lambda: BackendTrust("trusted", 12345, "project-owned uvicorn backend"),
        )
        # F3: _wait_for_backend now probes _pid_liveness directly (tri-state),
        # not _pid_alive.
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: True)
        # _wait_for_backend now beats each poll (C5); no-op it so the poll-gate
        # assertions here don't hit the real state file.
        monkeypatch.setattr("scripts.supervisor._beat", lambda state=None: None)
        _now = [1000.0]
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: _now.__setitem__(0, _now[0] + s))
        monkeypatch.setattr("scripts.supervisor.time.time", lambda: _now[0])

        result = _wait_for_backend(max_wait_s=2.0, backend_pid=12345)
        assert result is False, (
            "_wait_for_backend must reject HTTP 200 with healthy:false"
        )

    def test_accepts_healthy_true(self, monkeypatch):
        """HTTP 200 with healthy:true → _wait_for_backend returns True immediately."""
        from scripts.supervisor import BackendTrust, _wait_for_backend

        def fake_get(path, timeout=5):
            return {"healthy": True}

        monkeypatch.setattr("scripts.supervisor._get", fake_get)
        monkeypatch.setattr(
            "scripts.supervisor._get_backend_trust",
            lambda: BackendTrust("trusted", 12345, "project-owned uvicorn backend"),
        )
        # F3: _wait_for_backend now probes _pid_liveness directly (tri-state),
        # not _pid_alive.
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: True)
        # _wait_for_backend now beats each poll (C5); no-op it so the poll-gate
        # assertions here don't hit the real state file.
        monkeypatch.setattr("scripts.supervisor._beat", lambda state=None: None)
        _now = [1000.0]
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: _now.__setitem__(0, _now[0] + s))
        monkeypatch.setattr("scripts.supervisor.time.time", lambda: _now[0])

        result = _wait_for_backend(max_wait_s=30.0, backend_pid=12345)
        assert result is True, (
            "_wait_for_backend must accept healthy:true response"
        )

    def test_first_healthy_false_then_healthy_true(self, monkeypatch):
        """graceful startup: first response degraded, then healthy → True."""
        from scripts.supervisor import BackendTrust, _wait_for_backend

        calls = [0]

        def fake_get(path, timeout=5):
            calls[0] += 1
            if calls[0] == 1:
                return {"healthy": False, "issues": ["starting up"]}
            return {"healthy": True}

        monkeypatch.setattr("scripts.supervisor._get", fake_get)
        monkeypatch.setattr(
            "scripts.supervisor._get_backend_trust",
            lambda: BackendTrust("trusted", 12345, "project-owned uvicorn backend"),
        )
        # F3: _wait_for_backend now probes _pid_liveness directly (tri-state),
        # not _pid_alive.
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: True)
        # _wait_for_backend now beats each poll (C5); no-op it so the poll-gate
        # assertions here don't hit the real state file.
        monkeypatch.setattr("scripts.supervisor._beat", lambda state=None: None)
        _now = [1000.0]
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: _now.__setitem__(0, _now[0] + s))
        monkeypatch.setattr("scripts.supervisor.time.time", lambda: _now[0])

        result = _wait_for_backend(max_wait_s=30.0, backend_pid=12345)
        assert result is True
        assert calls[0] >= 2, "Should poll until healthy:true"

    def test_skips_hot_path_until_listener_matches_spawned_pid(self, monkeypatch):
        """Startup wait must not query HTTP while port 8000 belongs elsewhere."""
        from scripts.supervisor import BackendTrust, _wait_for_backend

        get_calls: list[str] = []
        trust_calls = {"count": 0}

        def fake_trust():
            trust_calls["count"] += 1
            if trust_calls["count"] == 1:
                return BackendTrust("free", None, "port 8000 is free")
            return BackendTrust("trusted", 12345, "project-owned uvicorn backend")

        monkeypatch.setattr("scripts.supervisor._get_backend_trust", fake_trust)
        monkeypatch.setattr(
            "scripts.supervisor._get",
            lambda path, timeout=5: get_calls.append(path) or {"healthy": True},
        )
        # F3: _wait_for_backend now probes _pid_liveness directly (tri-state),
        # not _pid_alive.
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: True)

        # _wait_for_backend now beats each poll (C5); no-op it so the poll-gate
        # assertions here don't hit the real state file.
        monkeypatch.setattr("scripts.supervisor._beat", lambda state=None: None)
        _now = [1000.0]
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: _now.__setitem__(0, _now[0] + s))
        monkeypatch.setattr("scripts.supervisor.time.time", lambda: _now[0])

        result = _wait_for_backend(max_wait_s=4.0, backend_pid=12345)

        assert result is True
        assert get_calls == ["/health/hot-path"]

    def test_skips_hot_path_when_trusted_listener_is_different_pid(self, monkeypatch):
        """A different trusted PID must not receive startup health probes."""
        from scripts.supervisor import BackendTrust, _wait_for_backend

        get_calls: list[str] = []
        monkeypatch.setattr(
            "scripts.supervisor._get_backend_trust",
            lambda: BackendTrust("trusted", 54321, "project-owned uvicorn backend"),
        )
        monkeypatch.setattr(
            "scripts.supervisor._get",
            lambda path, timeout=5: get_calls.append(path) or {"healthy": True},
        )
        # F3: _wait_for_backend now probes _pid_liveness directly (tri-state),
        # not _pid_alive.
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: True)

        # _wait_for_backend now beats each poll (C5); no-op it so the poll-gate
        # assertions here don't hit the real state file.
        monkeypatch.setattr("scripts.supervisor._beat", lambda state=None: None)
        _now = [1000.0]
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: _now.__setitem__(0, _now[0] + s))
        monkeypatch.setattr("scripts.supervisor.time.time", lambda: _now[0])

        result = _wait_for_backend(max_wait_s=2.0, backend_pid=12345)

        assert result is False
        assert get_calls == []


class TestFrontendOwnershipSafety:
    """Frontend control must not adopt or kill unrelated 5173 listeners."""

    @pytest.fixture(autouse=True)
    def _no_live_backends(self, monkeypatch):
        """Isolate from real processes: a live backend of this checkout (production
        running under the supervisor) would otherwise abort the teardown under test."""
        monkeypatch.setattr("scripts.supervisor._find_rtb_backend_pids", lambda exclude_pid=None: [])

    def test_ensure_frontend_skips_untracked_existing_listener(self, monkeypatch):
        from scripts.supervisor import _ensure_frontend

        warnings_logged: list[str] = []
        start_calls: list[str] = []

        class FakeLogger:
            def warning(self, msg, *args):
                warnings_logged.append(msg % args if args else msg)
            def info(self, msg, *args):
                pass

        monkeypatch.setattr("scripts.supervisor.logger", FakeLogger())
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: 51731 if port == 5173 else None)
        monkeypatch.setattr(
            "scripts.supervisor._start_frontend",
            lambda: start_calls.append("start") or (_ for _ in ()).throw(AssertionError("must not start frontend")),
        )

        state = {"frontend_pid": None}
        _ensure_frontend(state)

        assert state["frontend_pid"] is None
        assert start_calls == []
        assert any("no se va a adoptar" in msg.lower() for msg in warnings_logged)

    def test_graceful_shutdown_does_not_kill_unrelated_frontend_listener(self, monkeypatch):
        from scripts.supervisor import PortProbe, _graceful_shutdown

        killed_pids: list[int] = []
        kill_port_calls: list[int] = []

        monkeypatch.setattr("scripts.supervisor.confirm_stop", lambda state, max_wait_s=30.0: True)
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: pid == 11111)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_frontend", lambda pid, supervisor_pid=None: pid == 11111)
        monkeypatch.setattr("scripts.supervisor._kill_pid", lambda pid, tree=False: killed_pids.append(pid))
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: 22222 if port == 5173 else None)
        # B1: el gate final del puerto 8000 lee _probe_port directamente.
        monkeypatch.setattr(
            "scripts.supervisor._probe_port",
            lambda port: PortProbe(state="free", pid=None, reason="test"),
        )
        monkeypatch.setattr("scripts.supervisor._kill_port", lambda port: kill_port_calls.append(port) or 22222)
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: False)

        state = {"backend_pid": None, "frontend_pid": 11111, "in_cooldown": False, "cooldown_until": None}
        _graceful_shutdown(state)

        assert killed_pids == [11111]
        assert kill_port_calls == []

    def test_graceful_shutdown_tree_kills_trusted_frontend_to_reap_vite_child(self, monkeypatch):
        """The automated watchdog teardown must also tree-kill the trusted
        frontend so the vite child on 5173 is reaped, not just the manual
        cmd_stop path."""
        from scripts.supervisor import _graceful_shutdown

        kill_calls: list[tuple[int, bool]] = []

        monkeypatch.setattr("scripts.supervisor.confirm_stop", lambda state, max_wait_s=30.0: True)
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: pid == 11111)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_frontend", lambda pid, supervisor_pid=None: pid == 11111)
        monkeypatch.setattr("scripts.supervisor._kill_pid", lambda pid, tree=False: kill_calls.append((pid, tree)))
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: None)
        # B1: el gate final del puerto 8000 lee _probe_port directamente.
        monkeypatch.setattr(
            "scripts.supervisor._probe_port",
            lambda port: PortProbe(state="free", pid=None, reason="test"),
        )
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: False)

        state = {"backend_pid": None, "frontend_pid": 11111, "in_cooldown": False, "cooldown_until": None}
        _graceful_shutdown(state)

        assert (11111, True) in kill_calls, "watchdog teardown must tree-kill the trusted frontend"

    def test_graceful_shutdown_skips_stale_frontend_pid(self, monkeypatch):
        from scripts.supervisor import _graceful_shutdown

        killed_pids: list[int] = []
        kill_port_calls: list[int] = []

        monkeypatch.setattr("scripts.supervisor.confirm_stop", lambda state, max_wait_s=30.0: True)
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: pid == 11111)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_frontend", lambda pid, supervisor_pid=None: False)
        monkeypatch.setattr("scripts.supervisor._kill_pid", lambda pid, tree=False: killed_pids.append(pid))
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: 22222 if port == 5173 else None)
        # B1: el gate final del puerto 8000 lee _probe_port directamente.
        monkeypatch.setattr(
            "scripts.supervisor._probe_port",
            lambda port: PortProbe(state="free", pid=None, reason="test"),
        )
        monkeypatch.setattr("scripts.supervisor._kill_port", lambda port: kill_port_calls.append(port) or 22222)
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: False)

        state = {
            "backend_pid": None,
            "frontend_pid": 11111,
            "supervisor_pid": 33333,
            "in_cooldown": False,
            "cooldown_until": None,
        }
        _graceful_shutdown(state)

        assert killed_pids == []
        assert kill_port_calls == []

    def test_graceful_shutdown_aborts_destructive_teardown_when_confirm_stop_is_unsafe(self, monkeypatch, caplog):
        import logging

        from scripts.supervisor import _graceful_shutdown

        killed_pids: list[int] = []
        kill_port_calls: list[int] = []
        save_calls: list[dict] = []

        monkeypatch.setattr("scripts.supervisor.confirm_stop", lambda state, max_wait_s=30.0: False)
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_frontend", lambda pid, supervisor_pid=None: True)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor._kill_pid", lambda pid, tree=False: killed_pids.append(pid))
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: 22222 if port == 5173 else 33333)
        monkeypatch.setattr("scripts.supervisor._kill_port", lambda port: kill_port_calls.append(port) or port)
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda state: kill_port_calls.append(8000) or 33333)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: save_calls.append(dict(state)))

        state = {
            "backend_pid": 33333,
            "frontend_pid": 11111,
            "supervisor_pid": 44444,
            "in_cooldown": True,
            "cooldown_until": "2026-06-28T12:00:00+00:00",
        }

        with caplog.at_level(logging.WARNING, logger="supervisor"):
            _graceful_shutdown(state)

        assert killed_pids == []
        assert kill_port_calls == []
        assert save_calls == []
        assert state["backend_pid"] == 33333
        assert state["frontend_pid"] == 11111
        assert any("abortando teardown destructivo" in record.getMessage().lower() for record in caplog.records)


class TestRestartBackendSafety:
    """Backend restart must abort if recorder stop confirmation is unsafe."""

    def test_restart_backend_skips_confirm_stop_when_port_is_free_and_no_backend_is_tracked(self, monkeypatch):
        from types import SimpleNamespace

        from scripts.supervisor import BackendTrust, _restart_backend

        start_calls: list[str] = []
        restart_attempts: list[str | None] = []

        monkeypatch.setattr(
            "scripts.supervisor._get_backend_trust",
            lambda: BackendTrust("free", None, "port 8000 is free"),
        )
        monkeypatch.setattr(
            "scripts.supervisor.confirm_stop",
            lambda state, max_wait_s=15.0: (_ for _ in ()).throw(AssertionError("confirm_stop must be skipped when port 8000 is free and no backend is tracked")),
        )
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._find_rtb_backend_pids", lambda exclude_pid=None: [])
        monkeypatch.setattr("scripts.supervisor._kill_all_rtb_backends", lambda exclude_pid=None: 0)
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda seconds: None)
        monkeypatch.setattr(
            "scripts.supervisor._start_uvicorn",
            lambda *a, **k: start_calls.append("start") or SimpleNamespace(pid=77777),
        )
        monkeypatch.setattr(
            "scripts.supervisor._wait_for_backend",
            lambda max_wait_s, backend_pid=None: backend_pid == 77777,
        )
        monkeypatch.setattr(
            "scripts.supervisor._record_restart_attempt",
            lambda state, reason=None: restart_attempts.append(reason),
        )

        state = {"backend_pid": None, "last_restart_reason": None}

        result = _restart_backend(state, reason="dead")

        assert result is True
        assert start_calls == ["start"]
        assert restart_attempts == ["dead"]
        assert state["backend_pid"] == 77777
        assert state["last_restart_reason"] == "dead"

    @staticmethod
    def _patch_lost_listener(monkeypatch, stop_result: bool):
        """Port 8000 free while the tracked backend PID is still alive (listener lost)."""
        from types import SimpleNamespace

        from scripts.supervisor import BackendTrust

        events: list[object] = []
        monkeypatch.setattr(
            "scripts.supervisor._get_backend_trust",
            lambda: BackendTrust("free", None, "port 8000 is free"),
        )
        monkeypatch.setattr("scripts.supervisor._backend_identity_probe", lambda pid: True)
        monkeypatch.setattr(
            "scripts.supervisor.confirm_stop",
            lambda state, max_wait_s=15.0: (_ for _ in ()).throw(
                AssertionError("confirm_stop needs HTTP on port 8000, which is free")
            ),
        )
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._find_rtb_backend_pids", lambda exclude_pid=None: [])
        monkeypatch.setattr(
            "scripts.supervisor._collect_backend_stop_candidates",
            lambda state, port_pid=None: [state["backend_pid"]],
        )
        monkeypatch.setattr(
            "scripts.supervisor._stop_backend_processes_fail_closed",
            lambda state, candidates, context, port_pid=None: events.append(("coop-stop", list(candidates), context)) or stop_result,
        )
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda seconds: None)
        monkeypatch.setattr(
            "scripts.supervisor._start_uvicorn",
            lambda *a, **k: events.append("start") or SimpleNamespace(pid=77777),
        )
        monkeypatch.setattr(
            "scripts.supervisor._wait_for_backend",
            lambda max_wait_s, backend_pid=None: backend_pid == 77777,
        )
        monkeypatch.setattr("scripts.supervisor._record_restart_attempt", lambda state, reason=None: None)
        return events

    def test_free_port_does_not_drop_known_orphan_on_failed_rescan(self, monkeypatch):
        from scripts import supervisor as sup
        scans = iter([([654321], True)])
        launches = []
        for name, value in {
            '_get_backend_trust': lambda: sup.BackendTrust('free', None, 'refused'),
            '_scan_rtb_backend_pids': lambda exclude_pid=None: next(scans, ([], False)),
            '_pid_liveness': lambda pid: True,
            '_request_cooperative_backend_stop': lambda *a, **kw: 'refused',
            '_beat': lambda state: None,
            '_save_state': lambda state: None,
            '_start_uvicorn': lambda **kw: launches.append(kw),
            'PORT_KILL_WAIT_S': 0,
        }.items():
            monkeypatch.setattr(sup, name, value)
        state = {'confirm_stop_abort_streak': 1}
        assert sup._restart_backend(state, reason='dead') is False
        assert launches == []
        assert state['confirm_stop_abort_streak'] >= 1

    def test_restart_backend_with_lost_listener_uses_cooperative_stop_and_relaunches(self, monkeypatch):
        """Incident 2026-11-29: WinError 64 closed the listener, the backend PID
        stayed alive and every restart aborted in confirm_stop (HTTP to a free
        port) forever. With the port free the HTTP flush is impossible; the
        receipt-backed cooperative stop (lifespan shutdown flushes recorders)
        is the only safe path and must be taken."""
        from scripts.supervisor import _restart_backend

        events = self._patch_lost_listener(monkeypatch, stop_result=True)
        state = {"backend_pid": 130404, "last_restart_reason": None, "confirm_stop_abort_streak": 8}

        assert _restart_backend(state, reason="dead") is True
        assert events == [("coop-stop", [130404], "restart"), "start"]
        assert state["backend_pid"] == 77777
        assert state["confirm_stop_abort_streak"] == 0

    def test_restart_backend_with_lost_listener_stays_fail_closed_without_clean_stop(self, monkeypatch):
        from scripts.supervisor import _restart_backend

        events = self._patch_lost_listener(monkeypatch, stop_result=False)
        state = {"backend_pid": 130404, "last_restart_reason": None, "confirm_stop_abort_streak": 2}

        assert _restart_backend(state, reason="dead") is False
        assert events == [("coop-stop", [130404], "restart")]  # never relaunches
        assert state["backend_pid"] == 130404
        assert state["confirm_stop_abort_streak"] == 2

    def test_restart_backend_aborts_before_kills_when_confirm_stop_is_unsafe(self, monkeypatch, caplog):
        import logging

        from scripts.supervisor import _restart_backend

        kill_calls: list[object] = []

        ensure_calls: list[str] = []

        from scripts.supervisor import BackendTrust

        monkeypatch.setattr("scripts.supervisor._get_backend_trust", lambda: BackendTrust("trusted", 12345, "ok"))
        monkeypatch.setattr("scripts.supervisor.confirm_stop", lambda state, max_wait_s=15.0: False)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda state: kill_calls.append("port-8000") or 12345)
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor._kill_pid", lambda pid, tree=False: kill_calls.append(pid))
        monkeypatch.setattr("scripts.supervisor._kill_all_rtb_backends", lambda exclude_pid=None: kill_calls.append(("orphans", exclude_pid)) or 1)
        monkeypatch.setattr("scripts.supervisor._start_uvicorn", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not start uvicorn")))
        # Fix C: an aborted restart re-ensures the recorders confirm_stop stopped.
        # W7: TODO abort settle-pollea antes del ensure — acá el stop ya asentó.
        monkeypatch.setattr("scripts.supervisor._wait_recorders_stop_settled", lambda max_wait_s=20.0: True)
        monkeypatch.setattr("scripts.supervisor._ensure_recorder", lambda state: ensure_calls.append("hf") or True)
        monkeypatch.setattr("scripts.supervisor._ensure_l2_raw_recorder", lambda state: ensure_calls.append("l2") or True)

        state = {"backend_pid": 12345, "last_restart_reason": None, "confirm_stop_abort_streak": 0}

        with caplog.at_level(logging.WARNING, logger="supervisor"):
            result = _restart_backend(state, reason="dead")

        assert result is False
        assert kill_calls == []                       # aborts BEFORE any kill
        assert ensure_calls == ["hf", "l2"]           # Fix C: recording gap closed now
        assert state["confirm_stop_abort_streak"] == 1
        assert state["last_restart_reason"] == "dead"
        assert any("abortando reinicio destructivo" in record.getMessage().lower() for record in caplog.records)

    def test_restart_backend_threshold_abort_is_fail_closed(self, monkeypatch, caplog):
        """CS-02b: after FORCED_RECYCLE_ABORT_THRESHOLD consecutive confirm_stop
        aborts there is NO forced recycle anymore — the destructive restart is
        abandoned fail-closed (no kill, no relaunch) and the operator must
        intervene. The forced-recycle kill path was removed by the cooperative
        shutdown protocol (a backend is never taskkilled)."""
        import logging
        from types import SimpleNamespace

        from scripts.supervisor import (
            BackendTrust,
            FORCED_RECYCLE_ABORT_THRESHOLD,
            _restart_backend,
        )

        events: list[object] = []
        recorded: list[str | None] = []

        monkeypatch.setattr("scripts.supervisor._get_backend_trust", lambda: BackendTrust("trusted", 12345, "ok"))
        monkeypatch.setattr("scripts.supervisor.confirm_stop", lambda state, max_wait_s=15.0: False)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._best_effort_flush_recorders", lambda state, max_wait_s=6.0: events.append("flush"))
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor._find_rtb_backend_pids", lambda exclude_pid=None: [])
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda state: events.append("kill") or 12345)
        monkeypatch.setattr("scripts.supervisor._kill_pid", lambda pid, tree=False: events.append(("kill-pid", pid)))
        monkeypatch.setattr("scripts.supervisor._kill_all_rtb_backends", lambda exclude_pid=None: 0)
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: None)
        monkeypatch.setattr("scripts.supervisor._start_uvicorn", lambda *a, **k: events.append("start") or SimpleNamespace(pid=99999))
        monkeypatch.setattr("scripts.supervisor._wait_for_backend", lambda max_wait_s, backend_pid=None: True)
        monkeypatch.setattr("scripts.supervisor._record_restart_attempt", lambda state, reason=None: recorded.append(reason))
        monkeypatch.setattr(
            "scripts.supervisor._ensure_recorder",
            lambda state: (_ for _ in ()).throw(AssertionError("threshold abort must not re-ensure or relaunch")),
        )

        state = {"backend_pid": 12345, "last_restart_reason": None,
                 "confirm_stop_abort_streak": FORCED_RECYCLE_ABORT_THRESHOLD - 1}

        with caplog.at_level(logging.WARNING, logger="supervisor"):
            result = _restart_backend(state, reason="degraded")

        assert result is False
        assert events == ["flush"]                        # best-effort flush ONLY — no kill, no relaunch
        assert recorded == []                             # no restart was recorded
        assert state["confirm_stop_abort_streak"] == FORCED_RECYCLE_ABORT_THRESHOLD  # preserved for the operator
        assert state.get("last_forced_recycle_at") is None  # no forced recycle happened
        assert any("cooperativ" in r.getMessage().lower() or "forzado" in r.getMessage().lower()
                   for r in caplog.records)

    def test_threshold_abort_preserves_streak_and_never_retries_destructively(self, monkeypatch):
        """CS-02b: repeated threshold aborts stay fail-closed — the streak keeps
        counting (operator signal), nothing is ever killed or relaunched."""
        from types import SimpleNamespace

        from scripts.supervisor import (
            BackendTrust,
            FORCED_RECYCLE_ABORT_THRESHOLD,
            _restart_backend,
        )

        events: list[object] = []

        monkeypatch.setattr("scripts.supervisor._get_backend_trust", lambda: BackendTrust("trusted", 12345, "ok"))
        monkeypatch.setattr("scripts.supervisor.confirm_stop", lambda state, max_wait_s=15.0: False)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._best_effort_flush_recorders", lambda state, max_wait_s=6.0: events.append("flush"))
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor._find_rtb_backend_pids", lambda exclude_pid=None: [])
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda state: events.append("kill") or 12345)
        monkeypatch.setattr("scripts.supervisor._kill_pid", lambda pid, tree=False: events.append(("kill-pid", pid)))
        monkeypatch.setattr("scripts.supervisor._kill_all_rtb_backends", lambda exclude_pid=None: 0)
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: None)
        monkeypatch.setattr("scripts.supervisor._start_uvicorn", lambda *a, **k: events.append("start") or SimpleNamespace(pid=99999))
        monkeypatch.setattr("scripts.supervisor._record_restart_attempt", lambda state, reason=None: None)

        state = {"backend_pid": 12345, "last_restart_reason": None,
                 "confirm_stop_abort_streak": FORCED_RECYCLE_ABORT_THRESHOLD - 1}

        assert _restart_backend(state, reason="degraded") is False
        assert _restart_backend(state, reason="degraded") is False
        assert events == ["flush", "flush"]               # only flush attempts, no kill/start
        assert state["confirm_stop_abort_streak"] == FORCED_RECYCLE_ABORT_THRESHOLD + 1

    def test_confirm_stop_success_reset_survives_state_reload(self, monkeypatch, tmp_path):
        """R3-001: the confirm_stop-success streak reset must be PERSISTED, not
        just in-memory — the main loop reloads state from disk each iteration, so
        a reset lost to a later relaunch failure would resurrect a stale streak."""
        from types import SimpleNamespace

        import scripts.supervisor as sup
        from scripts.supervisor import BackendTrust, _load_state, _restart_backend, _save_state

        monkeypatch.setattr(sup, "STATE_PATH", tmp_path / "state.json")
        # seed a persisted streak of 2, as a prior degraded spell would leave
        _save_state({"backend_pid": 12345, "confirm_stop_abort_streak": 2})

        monkeypatch.setattr("scripts.supervisor._get_backend_trust", lambda: BackendTrust("trusted", 12345, "ok"))
        monkeypatch.setattr("scripts.supervisor.confirm_stop", lambda state, max_wait_s=15.0: True)  # succeeds now
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor._find_rtb_backend_pids", lambda exclude_pid=None: [])
        # CS-02b: the tracked backend and the failed child stop cooperatively.
        monkeypatch.setattr(
            "scripts.supervisor._request_cooperative_backend_stop",
            lambda state, pid, **k: "clean",
        )
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda state: 12345)
        monkeypatch.setattr("scripts.supervisor._kill_pid", lambda pid, tree=False: None)
        monkeypatch.setattr("scripts.supervisor._kill_all_rtb_backends", lambda exclude_pid=None: 0)
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: None)
        monkeypatch.setattr("scripts.supervisor._start_uvicorn", lambda *a, **k: SimpleNamespace(pid=99999))
        monkeypatch.setattr("scripts.supervisor._wait_for_backend", lambda max_wait_s, backend_pid=None: False)  # later stage FAILS
        monkeypatch.setattr("scripts.supervisor._record_restart_attempt", lambda state, reason=None: None)

        state = _load_state()
        assert state["confirm_stop_abort_streak"] == 2  # precondition from disk
        _restart_backend(state, reason="degraded")  # confirm_stop ok → reset, then relaunch fails

        # a fresh reload (what the next loop iteration does) must see 0, not 2
        assert _load_state()["confirm_stop_abort_streak"] == 0

    def test_restart_backend_resets_abort_streak_on_confirm_stop_success(self, monkeypatch):
        """A successful confirm_stop clears the abort streak (deadlock broken)."""
        from types import SimpleNamespace

        from scripts.supervisor import BackendTrust, _restart_backend

        monkeypatch.setattr("scripts.supervisor._get_backend_trust", lambda: BackendTrust("trusted", 12345, "ok"))
        monkeypatch.setattr("scripts.supervisor.confirm_stop", lambda state, max_wait_s=15.0: True)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor._find_rtb_backend_pids", lambda exclude_pid=None: [])
        # CS-02b: the tracked backend stops cooperatively (no taskkill path).
        monkeypatch.setattr(
            "scripts.supervisor._request_cooperative_backend_stop",
            lambda state, pid, **k: "clean",
        )
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda state: 12345)
        monkeypatch.setattr("scripts.supervisor._kill_pid", lambda pid, tree=False: None)
        monkeypatch.setattr("scripts.supervisor._kill_all_rtb_backends", lambda exclude_pid=None: 0)
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: None)
        monkeypatch.setattr("scripts.supervisor._start_uvicorn", lambda *a, **k: SimpleNamespace(pid=88888))
        monkeypatch.setattr("scripts.supervisor._wait_for_backend", lambda max_wait_s, backend_pid=None: True)
        monkeypatch.setattr("scripts.supervisor._record_restart_attempt", lambda state, reason=None: None)

        state = {"backend_pid": 12345, "last_restart_reason": None, "confirm_stop_abort_streak": 2}
        assert _restart_backend(state, reason="degraded") is True
        assert state["confirm_stop_abort_streak"] == 0


class TestCmdStopOwnershipSafety:
    """cmd_stop must validate tracked frontend/supervisor ownership before kill."""

    @pytest.fixture(autouse=True)
    def _no_live_backends(self, monkeypatch):
        """Isolate from real processes: a live backend of this checkout (production
        running under the supervisor) would otherwise abort the teardown under test."""
        monkeypatch.setattr("scripts.supervisor._find_rtb_backend_pids", lambda exclude_pid=None: [])

    def test_cmd_stop_kills_only_trusted_frontend_without_raw_port_kill(self, monkeypatch, capsys):
        from scripts.supervisor import cmd_stop

        killed_pids: list[int] = []
        kill_port_calls: list[int] = []

        monkeypatch.setattr(
            "scripts.supervisor._load_state",
            lambda: {
                "backend_pid": None,
                "frontend_pid": 11111,
                "supervisor_pid": None,
                "in_cooldown": False,
                "cooldown_until": None,
            },
        )
        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, None))
        monkeypatch.setattr("scripts.supervisor._should_query_trusted_backend", lambda trusted, occupant: False)
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: pid == 11111)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_frontend", lambda pid, supervisor_pid=None: pid == 11111)
        monkeypatch.setattr("scripts.supervisor._kill_pid", lambda pid, tree=False: killed_pids.append(pid))
        monkeypatch.setattr("scripts.supervisor._kill_port", lambda port: kill_port_calls.append(port) or 22222)
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._kill_all_rtb_backends", lambda exclude_pid=None: 0)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: 11111 if port == 5173 else None)
        # B1: el gate final del puerto 8000 lee _probe_port directamente.
        monkeypatch.setattr(
            "scripts.supervisor._probe_port",
            lambda port: PortProbe(state="free", pid=None, reason="test"),
        )

        cmd_stop()
        out = capsys.readouterr().out

        assert killed_pids == [11111]
        assert kill_port_calls == []
        assert "Frontend (PID 11111) terminado." in out

    def test_cmd_stop_tree_kills_trusted_frontend_to_reap_vite_child(self, monkeypatch, capsys):
        """Killing the trusted frontend must use tree=True so the vite child
        listening on 5173 (spawned by `npm run dev`) is reaped, not orphaned."""
        from scripts.supervisor import cmd_stop

        kill_calls: list[tuple[int, bool]] = []

        monkeypatch.setattr(
            "scripts.supervisor._load_state",
            lambda: {
                "backend_pid": None,
                "frontend_pid": 11111,
                "supervisor_pid": None,
                "in_cooldown": False,
                "cooldown_until": None,
            },
        )
        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, None))
        monkeypatch.setattr("scripts.supervisor._should_query_trusted_backend", lambda trusted, occupant: False)
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: pid == 11111)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_frontend", lambda pid, supervisor_pid=None: pid == 11111)
        monkeypatch.setattr("scripts.supervisor._kill_pid", lambda pid, tree=False: kill_calls.append((pid, tree)))
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._kill_all_rtb_backends", lambda exclude_pid=None: 0)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: None)
        # After the tree kill the vite child is gone, so 5173 reports no listener.
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: None)
        # B1: el gate final del puerto 8000 lee _probe_port directamente.
        monkeypatch.setattr(
            "scripts.supervisor._probe_port",
            lambda port: PortProbe(state="free", pid=None, reason="test"),
        )

        cmd_stop()

        assert (11111, True) in kill_calls, "trusted frontend must be tree-killed"

    def test_cmd_stop_skips_untrusted_frontend_pid_and_listener(self, monkeypatch, capsys):
        from scripts.supervisor import cmd_stop

        killed_pids: list[int] = []
        kill_port_calls: list[int] = []

        monkeypatch.setattr(
            "scripts.supervisor._load_state",
            lambda: {
                "backend_pid": None,
                "frontend_pid": 11111,
                "supervisor_pid": None,
                "in_cooldown": False,
                "cooldown_until": None,
            },
        )
        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, None))
        monkeypatch.setattr("scripts.supervisor._should_query_trusted_backend", lambda trusted, occupant: False)
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: pid == 11111)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_frontend", lambda pid, supervisor_pid=None: False)
        monkeypatch.setattr("scripts.supervisor._kill_pid", lambda pid, tree=False: killed_pids.append(pid))
        monkeypatch.setattr("scripts.supervisor._kill_port", lambda port: kill_port_calls.append(port) or 22222)
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._kill_all_rtb_backends", lambda exclude_pid=None: 0)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: 22222 if port == 5173 else None)
        # B1: el gate final del puerto 8000 lee _probe_port directamente.
        monkeypatch.setattr(
            "scripts.supervisor._probe_port",
            lambda port: PortProbe(state="free", pid=None, reason="test"),
        )

        cmd_stop()
        out = capsys.readouterr().out

        assert killed_pids == []
        assert kill_port_calls == []
        assert "no rastreado por este supervisor" in out.lower()

    def test_cmd_stop_does_not_trust_frontend_via_stale_supervisor_pid(self, monkeypatch, capsys):
        from scripts.supervisor import cmd_stop

        killed_pids: list[int] = []

        def fake_process_info(pid: int):
            if pid == 11111:
                return {
                    "ProcessId": 11111,
                    "ParentProcessId": 33333,
                    "CommandLine": r"C:\Program Files\nodejs\npm.cmd run dev",
                    "ExecutablePath": r"C:\Program Files\nodejs\npm.cmd",
                }
            if pid == 33333:
                return {
                    "ProcessId": 33333,
                    "ParentProcessId": 1,
                    "CommandLine": r'C:\Python314\python.exe "C:\Users\ramir\Desktop\RTB-Flow-v1.0-clone\scripts\supervisor.py" start',
                    "ExecutablePath": r"C:\Python314\python.exe",
                }
            return None

        monkeypatch.setattr(
            "scripts.supervisor._load_state",
            lambda: {
                "backend_pid": None,
                "frontend_pid": 11111,
                "supervisor_pid": 33333,
                "in_cooldown": False,
                "cooldown_until": None,
            },
        )
        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, None))
        monkeypatch.setattr("scripts.supervisor._should_query_trusted_backend", lambda trusted, occupant: False)
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: pid == 11111)
        # Supervisor 33333 is a sibling-clone (dead here); the entry gate uses
        # _pid_liveness, so report it as not present to skip the ownership chain.
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: pid == 11111)
        monkeypatch.setattr("scripts.supervisor._get_process_info", fake_process_info)
        monkeypatch.setattr("scripts.supervisor._kill_pid", lambda pid, tree=False: killed_pids.append(pid))
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._kill_all_rtb_backends", lambda exclude_pid=None: 0)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: None)
        # B1: el gate final del puerto 8000 lee _probe_port directamente.
        monkeypatch.setattr(
            "scripts.supervisor._probe_port",
            lambda port: PortProbe(state="free", pid=None, reason="test"),
        )

        cmd_stop()
        out = capsys.readouterr().out

        assert killed_pids == []
        assert "no pertenece a este supervisor/proyecto" in out.lower()

    def test_cmd_stop_kills_only_trusted_supervisor_pid(self, monkeypatch, capsys):
        from scripts.supervisor import cmd_stop

        killed_pids: list[int] = []

        monkeypatch.setattr(
            "scripts.supervisor._load_state",
            lambda: {
                "backend_pid": None,
                "frontend_pid": None,
                "supervisor_pid": 33333,
                "in_cooldown": False,
                "cooldown_until": None,
            },
        )
        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, None))
        monkeypatch.setattr("scripts.supervisor._should_query_trusted_backend", lambda trusted, occupant: False)
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: pid == 33333)
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: pid == 33333)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_supervisor", lambda pid: pid == 33333)
        monkeypatch.setattr("scripts.supervisor._supervisor_pid_ownership", lambda pid: "ours" if pid == 33333 else "unknown")
        monkeypatch.setattr("scripts.supervisor._kill_pid", lambda pid, tree=False: killed_pids.append(pid))
        # A real kill removes the PID; the post-kill poll must see it dead.
        monkeypatch.setattr("scripts.supervisor._poll_pid_dead", lambda pid, max_wait_s=5.0, interval_s=0.25: True)
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._kill_all_rtb_backends", lambda exclude_pid=None: 0)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: None)
        # B1: el gate final del puerto 8000 lee _probe_port directamente.
        monkeypatch.setattr(
            "scripts.supervisor._probe_port",
            lambda port: PortProbe(state="free", pid=None, reason="test"),
        )

        cmd_stop()
        out = capsys.readouterr().out

        assert killed_pids == [33333]
        assert "Supervisor (PID 33333) terminado." in out

    def test_cmd_stop_skips_untrusted_supervisor_pid(self, monkeypatch, capsys):
        """Fix E: when ownership cannot be proven (cmdline untrusted, no fresh
        heartbeat) and --force is absent, the loop is NOT killed, its reference
        is PRESERVED, and cmd_stop exits non-zero so the "stop that did not
        stop" surfaces to the operator."""
        import pytest

        from scripts.supervisor import cmd_stop

        killed_pids: list[int] = []
        saved_states: list[dict] = []

        monkeypatch.setattr(
            "scripts.supervisor._load_state",
            lambda: {
                "backend_pid": None,
                "frontend_pid": None,
                "supervisor_pid": 33333,
                "in_cooldown": False,
                "cooldown_until": None,
                # No heartbeat → not a fresh, positive ownership proof either.
                "supervisor_heartbeat_pid": None,
                "supervisor_heartbeat_at": None,
            },
        )
        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, None))
        monkeypatch.setattr("scripts.supervisor._should_query_trusted_backend", lambda trusted, occupant: False)
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: pid == 33333)
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: pid == 33333)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_supervisor", lambda pid: False)
        # "unknown" ownership (WMI silent) + no heartbeat + no --force → refuse.
        monkeypatch.setattr("scripts.supervisor._supervisor_pid_ownership", lambda pid: "unknown")
        monkeypatch.setattr("scripts.supervisor._kill_pid", lambda pid, tree=False: killed_pids.append(pid))
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._kill_all_rtb_backends", lambda exclude_pid=None: 0)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: saved_states.append(dict(state)))
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: None)
        # B1: el gate final del puerto 8000 lee _probe_port directamente.
        monkeypatch.setattr(
            "scripts.supervisor._probe_port",
            lambda port: PortProbe(state="free", pid=None, reason="test"),
        )

        with pytest.raises(SystemExit) as exc:
            cmd_stop()
        out = capsys.readouterr().out

        assert exc.value.code == 1
        assert killed_pids == []
        assert "no se pudo probar la pertenencia" in out.lower()
        # CRITICAL: surviving loop stays visible to status/start.
        assert saved_states[-1]["supervisor_pid"] == 33333

    def test_cmd_stop_aborts_shutdown_when_recorder_stop_state_is_unsafe(self, monkeypatch, capsys):
        from scripts.supervisor import cmd_stop

        killed_pids: list[int] = []

        monkeypatch.setattr(
            "scripts.supervisor._load_state",
            lambda: {
                "backend_pid": 22222,
                "frontend_pid": 11111,
                "supervisor_pid": 33333,
                "in_cooldown": False,
                "cooldown_until": None,
            },
        )
        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, 22222))
        monkeypatch.setattr("scripts.supervisor._should_query_trusted_backend", lambda trusted, occupant: True)
        monkeypatch.setattr(
            "scripts.supervisor._trusted_post",
            lambda path, timeout=35: (500, {"status": "stop_failed", "reason": "final_flush_failed"}),
        )
        monkeypatch.setattr(
            "scripts.supervisor._trusted_get",
            lambda path, timeout=5: {
                "running": False,
                "status": "stop_failed",
                "stop_failed": True,
                "writer_lock": True,
                "dirty_buffer": True,
                "pending_buffer_count": 2,
            },
        )
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: pid in {11111, 22222, 33333})
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_frontend", lambda pid, supervisor_pid=None: True)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_supervisor", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor._kill_pid", lambda pid, tree=False: killed_pids.append(pid))
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._kill_all_rtb_backends", lambda exclude_pid=None: 0)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: None)

        cmd_stop()
        out = capsys.readouterr().out

        assert killed_pids == []
        assert "estado inseguro" in out.lower()

    def test_cmd_stop_aborts_shutdown_when_recorder_stop_timeout_is_unconfirmed(self, monkeypatch, capsys):
        from scripts.supervisor import cmd_stop

        killed_pids: list[int] = []
        wait_calls: list[tuple[dict, float]] = []

        monkeypatch.setattr(
            "scripts.supervisor._load_state",
            lambda: {
                "backend_pid": 22222,
                "frontend_pid": 11111,
                "supervisor_pid": 33333,
                "in_cooldown": False,
                "cooldown_until": None,
            },
        )
        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, 22222))
        monkeypatch.setattr("scripts.supervisor._should_query_trusted_backend", lambda trusted, occupant: True)
        monkeypatch.setattr(
            "scripts.supervisor._trusted_post",
            lambda path, timeout=35: (0, None),
        )
        monkeypatch.setattr(
            "scripts.supervisor._wait_for_recorder_stopped",
            lambda state, max_wait_s=30: wait_calls.append((state, max_wait_s)) or False,
        )
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: pid in {11111, 22222, 33333})
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_frontend", lambda pid, supervisor_pid=None: True)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_supervisor", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor._kill_pid", lambda pid, tree=False: killed_pids.append(pid))
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._kill_all_rtb_backends", lambda exclude_pid=None: 0)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: None)

        cmd_stop()
        out = capsys.readouterr().out

        assert wait_calls == [(
            {
                "backend_pid": 22222,
                "frontend_pid": 11111,
                "supervisor_pid": 33333,
                "in_cooldown": False,
                "cooldown_until": None,
            },
            30,
        )]
        assert killed_pids == []
        assert "no se pudo flushear el recorder" in out.lower()
        assert "abortando shutdown manual" in out.lower()


class TestWaitForRecorderStopped:
    """_wait_for_recorder_stopped must reject unsafe stopped states."""

    def test_wait_for_recorder_stopped_rejects_unsafe_stopped_status(self, monkeypatch):
        from scripts.supervisor import _wait_for_recorder_stopped

        now = [0.0]
        status_calls: list[str] = []

        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: True)
        monkeypatch.setattr(
            "scripts.supervisor._trusted_get",
            lambda path, timeout=5: status_calls.append(path) or {
                "running": False,
                "status": "stopped",
                "stop_failed": False,
                "writer_lock": True,
                "dirty_buffer": True,
                "pending_buffer_count": 1,
            },
        )
        monkeypatch.setattr("scripts.supervisor.time.time", lambda: now[0])
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: now.__setitem__(0, now[0] + s))

        assert _wait_for_recorder_stopped({"backend_pid": 12345}, max_wait_s=1.0) is False
        assert status_calls == ["/recorder/depth-hf/status"]


class TestTrackedPidTrustHelpers:
    """Tracked frontend/supervisor ownership validators reject sibling clones."""

    def test_supervisor_pid_trust_rejects_sibling_clone_path(self, monkeypatch):
        from scripts.supervisor import _is_pid_trusted_supervisor

        monkeypatch.setattr(
            "scripts.supervisor._get_process_info",
            lambda pid: {
                "ProcessId": pid,
                "ParentProcessId": 1,
                "CommandLine": r'C:\Python314\python.exe "C:\Users\ramir\Desktop\RTB-Flow-v1.0-clone\scripts\supervisor.py" start',
                "ExecutablePath": r"C:\Python314\python.exe",
            },
        )

        assert _is_pid_trusted_supervisor(33333) is False

    def test_supervisor_pid_trust_accepts_real_repo_script_path(self, monkeypatch):
        from scripts.supervisor import _is_pid_trusted_supervisor, ROOT_DIR

        monkeypatch.setattr(
            "scripts.supervisor._get_process_info",
            lambda pid: {
                "ProcessId": pid,
                "ParentProcessId": 1,
                "CommandLine": f'python "{ROOT_DIR / "scripts" / "supervisor.py"}" start',
                "ExecutablePath": r"C:\Python314\python.exe",
            },
        )

        assert _is_pid_trusted_supervisor(33333) is True

    @staticmethod
    def _relative_supervisor_info(pid: int, created: str) -> dict:
        return {
            "ProcessId": pid,
            "ParentProcessId": 1,
            "CommandLine": r'"C:\Python314\python.exe" scripts/supervisor.py start',
            "ExecutablePath": r"C:\Python314\python.exe",
            "CreationDate": created,
        }

    def test_session_boot_records_process_identity(self, monkeypatch):
        import scripts.supervisor as sup

        created = "2026-11-12T03:02:49.0000000Z"
        saved = []
        monkeypatch.setattr(sup, "_get_process_info", lambda pid: self._relative_supervisor_info(pid, created))
        monkeypatch.setattr(sup, "_save_state", lambda state: saved.append(state.copy()))
        state = {}
        sup._stamp_session_boot(state)
        assert saved[0]["supervisor_identity_pid"] == sup.os.getpid()
        assert saved[0]["supervisor_identity_created"] == created

    def test_relative_supervisor_launch_trusted_by_recorded_identity(self, monkeypatch):
        """`python scripts/supervisor.py start` (relative, e.g. from a terminal in the
        repo root) is ours when this clone's state recorded the same PID and
        process creation time."""
        from scripts.supervisor import _is_pid_trusted_supervisor, _supervisor_pid_ownership

        created = "2026-11-12T03:02:49.0000000Z"
        monkeypatch.setattr("scripts.supervisor._get_process_info", lambda pid: self._relative_supervisor_info(pid, created))
        monkeypatch.setattr(
            "scripts.supervisor._load_state",
            lambda: {"supervisor_identity_pid": 674464, "supervisor_identity_created": created},
        )

        assert _supervisor_pid_ownership(674464) == "ours"
        assert _is_pid_trusted_supervisor(674464) is True

    def test_relative_supervisor_launch_rejected_on_pid_reuse(self, monkeypatch):
        """Same PID but a different creation time (PID reuse) stays foreign."""
        from scripts.supervisor import _supervisor_pid_ownership

        monkeypatch.setattr(
            "scripts.supervisor._get_process_info",
            lambda pid: self._relative_supervisor_info(pid, "2026-11-13T00:00:00.0000000Z"),
        )
        monkeypatch.setattr(
            "scripts.supervisor._load_state",
            lambda: {"supervisor_identity_pid": 674464, "supervisor_identity_created": "2026-11-12T03:02:49.0000000Z"},
        )

        assert _supervisor_pid_ownership(674464) == "foreign"

    def test_relative_supervisor_launch_without_recorded_identity_is_foreign(self, monkeypatch):
        """A relative launch from a sibling clone (no identity in OUR state) stays foreign."""
        from scripts.supervisor import _supervisor_pid_ownership

        monkeypatch.setattr(
            "scripts.supervisor._get_process_info",
            lambda pid: self._relative_supervisor_info(pid, "2026-11-12T03:02:49.0000000Z"),
        )
        monkeypatch.setattr("scripts.supervisor._load_state", lambda: {"supervisor_pid": 674464})

        assert _supervisor_pid_ownership(674464) == "foreign"

    def test_frontend_child_of_relative_supervisor_is_trusted(self, monkeypatch):
        """The `cmd /c npm run dev` wrapper spawned by a relatively launched
        supervisor is killable on stop (it used to be orphaned)."""
        from scripts.supervisor import _is_pid_trusted_frontend

        created = "2026-11-12T03:02:49.0000000Z"

        def fake_process_info(pid: int):
            if pid == 675272:
                return {
                    "ProcessId": 675272,
                    "ParentProcessId": 674464,
                    "CommandLine": r'C:\Windows\system32\cmd.exe /c "npm run dev"',
                    "ExecutablePath": r"C:\Windows\system32\cmd.exe",
                }
            return self._relative_supervisor_info(pid, created)

        monkeypatch.setattr("scripts.supervisor._get_process_info", fake_process_info)
        monkeypatch.setattr(
            "scripts.supervisor._load_state",
            lambda: {"supervisor_identity_pid": 674464, "supervisor_identity_created": created},
        )

        assert _is_pid_trusted_frontend(675272, supervisor_pid=674464) is True

    def test_frontend_parent_fallback_requires_trusted_supervisor_pid(self, monkeypatch):
        from scripts.supervisor import _is_pid_trusted_frontend

        def fake_process_info(pid: int):
            if pid == 11111:
                return {
                    "ProcessId": 11111,
                    "ParentProcessId": 33333,
                    "CommandLine": r"C:\Program Files\nodejs\npm.cmd run dev",
                    "ExecutablePath": r"C:\Program Files\nodejs\npm.cmd",
                }
            if pid == 33333:
                return {
                    "ProcessId": 33333,
                    "ParentProcessId": 1,
                    "CommandLine": r'C:\Python314\python.exe "C:\Users\ramir\Desktop\RTB-Flow-v1.0-clone\scripts\supervisor.py" start',
                    "ExecutablePath": r"C:\Python314\python.exe",
                }
            return None

        monkeypatch.setattr("scripts.supervisor._get_process_info", fake_process_info)

        assert _is_pid_trusted_frontend(11111, supervisor_pid=33333) is False

    def test_frontend_parent_fallback_accepts_trusted_supervisor_pid(self, monkeypatch):
        from scripts.supervisor import _is_pid_trusted_frontend, ROOT_DIR

        def fake_process_info(pid: int):
            if pid == 11111:
                return {
                    "ProcessId": 11111,
                    "ParentProcessId": 33333,
                    "CommandLine": r"C:\Program Files\nodejs\npm.cmd run dev",
                    "ExecutablePath": r"C:\Program Files\nodejs\npm.cmd",
                }
            if pid == 33333:
                return {
                    "ProcessId": 33333,
                    "ParentProcessId": 1,
                    "CommandLine": f'python "{ROOT_DIR / "scripts" / "supervisor.py"}" start',
                    "ExecutablePath": r"C:\Python314\python.exe",
                }
            return None

        monkeypatch.setattr("scripts.supervisor._get_process_info", fake_process_info)

        assert _is_pid_trusted_frontend(11111, supervisor_pid=33333) is True


class TestHeartbeatConsistency:
    """Shared HEARTBEAT_STALE_S constant matches across both consumers."""

    def test_heartbeat_constant_shared_source(self):
        """Both live_routes and trading_supervisor import the same constant."""
        from backend_nautilus.heartbeat_contract import HEARTBEAT_STALE_S as contract_val

        # live_routes should import from the contract, not define its own
        from backend_nautilus.api.live_routes import _HEARTBEAT_STALE_S as api_val

        assert api_val == contract_val, (
            f"live_routes _HEARTBEAT_STALE_S ({api_val}) must match "
            f"heartbeat_contract ({contract_val})"
        )

    def test_trading_supervisor_uses_shared_constant(self):
        """trading_supervisor imports HEARTBEAT_STALE_S from the contract."""
        from backend_nautilus.heartbeat_contract import HEARTBEAT_STALE_S as contract_val
        from scripts.trading_supervisor import HEARTBEAT_STALE_S as sup_val

        assert sup_val == contract_val, (
            f"trading_supervisor HEARTBEAT_STALE_S ({sup_val}) must match "
            f"heartbeat_contract ({contract_val})"
        )

    def test_heartbeat_constant_is_positive(self):
        """HEARTBEAT_STALE_S is a positive float (semantic sanity check)."""
        from backend_nautilus.heartbeat_contract import HEARTBEAT_STALE_S

        assert isinstance(HEARTBEAT_STALE_S, float)
        assert HEARTBEAT_STALE_S > 0
        assert HEARTBEAT_STALE_S >= 6.0, "Must be >= 6s to cover all consumers"


# ═══════════════════════════════════════════════════════════════════════════════
# Phase 2 Tests — Escalation + Debounce + Orphan Sweep
# ═══════════════════════════════════════════════════════════════════════════════


class TestReasonSpecificCounters:
    """Reason-specific counters: backend_no_response, recorder_status_timeout, etc."""

    def test_all_counters_in_state_defaults(self, monkeypatch):
        """_load_state() includes all four reason-specific counters with defaults."""
        monkeypatch.setattr("scripts.supervisor.STATE_PATH", __import__("pathlib").Path("/nonexistent/state.json"))
        from scripts.supervisor import _load_state

        state = _load_state()
        assert state.get("backend_no_response_count") == 0
        assert state.get("hot_path_degraded_count") == 0
        assert state.get("recorder_status_timeout_count") == 0
        assert state.get("recorder_not_running_count") == 0

    def test_counters_persist_across_save_load(self, tmp_path, monkeypatch):
        """Counters survive save/load cycle — restart-safe state."""
        state_path = tmp_path / "supervisor_state.json"
        monkeypatch.setattr("scripts.supervisor.STATE_PATH", state_path)
        from scripts.supervisor import _load_state, _save_state

        state = _load_state()
        state["backend_no_response_count"] = 3
        state["recorder_status_timeout_count"] = 2
        state["hot_path_degraded_count"] = 1
        state["recorder_not_running_count"] = 4
        _save_state(state)

        loaded = _load_state()
        assert loaded["backend_no_response_count"] == 3
        assert loaded["recorder_status_timeout_count"] == 2
        assert loaded["hot_path_degraded_count"] == 1
        assert loaded["recorder_not_running_count"] == 4


class TestTrustEscalation:
    """Untrusted port-8000 occupant triggers ERROR log + wait (no silent no-op)."""

    def test_error_logged_for_untrusted_occupant(self, monkeypatch, caplog):
        """ERROR log emitted with occupant PID and reason when port is untrusted."""
        import logging
        from scripts.supervisor import _get_backend_trust

        monkeypatch.setattr(
            "scripts.supervisor._probe_port",
            lambda port: PortProbe(state="occupied", pid=65432, reason="occupied"),
        )
        monkeypatch.setattr(
            "scripts.supervisor._is_pid_trusted_backend",
            lambda pid: False,
        )

        with caplog.at_level(logging.ERROR, logger="supervisor"):
            result = _get_backend_trust()

        assert result.status == "untrusted"
        assert result.pid == 65432
        assert "not project" in result.reason.lower()
        errors = [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR]
        assert any("65432" in message for message in errors), errors
        assert any("untrusted_occupant" in message for message in errors), errors

    def test_get_backend_trust_untrusted_has_pid(self, monkeypatch):
        """_get_backend_trust exposes the untrusted PID so caller can log it."""
        from scripts.supervisor import _get_backend_trust

        monkeypatch.setattr(
            "scripts.supervisor._probe_port",
            lambda port: PortProbe(state="occupied", pid=11111, reason="occupied"),
        )
        monkeypatch.setattr(
            "scripts.supervisor._is_pid_trusted_backend", lambda pid: False,
        )
        result = _get_backend_trust()
        assert result.status == "untrusted"
        assert result.pid == 11111
        assert len(result.reason) > 0


class TestNoResponseBackoff:
    """Backend no-response uses bounded backoff up to 90s ceiling."""

    def test_no_response_backoff_constants_exist(self):
        """Backoff constants are defined and within spec bounds."""
        from scripts.supervisor import (
            NO_RESPONSE_BACKOFF_CEILING_S,
            NO_RESPONSE_BACKOFF_BASE_S,
        )
        assert NO_RESPONSE_BACKOFF_BASE_S > 0
        assert NO_RESPONSE_BACKOFF_CEILING_S >= 30
        assert NO_RESPONSE_BACKOFF_CEILING_S <= 120

    def test_compute_backoff_increases(self):
        """_compute_no_response_backoff() returns increasing values with counter."""
        from scripts.supervisor import _compute_no_response_backoff

        b1 = _compute_no_response_backoff(1)
        b2 = _compute_no_response_backoff(2)
        b3 = _compute_no_response_backoff(4)
        assert b1 < b2 < b3, f"Backoff must increase: {b1} < {b2} < {b3}"

    def test_compute_backoff_capped_at_ceiling(self):
        """_compute_no_response_backoff() never exceeds CEILING_S."""
        from scripts.supervisor import (
            _compute_no_response_backoff,
            NO_RESPONSE_BACKOFF_CEILING_S,
        )
        backoff = _compute_no_response_backoff(100)
        assert backoff <= NO_RESPONSE_BACKOFF_CEILING_S

    def test_startup_no_response_untrusted_skips_restart_and_logs_error(self, monkeypatch, caplog):
        """Startup no-response with untrusted port occupant waits instead of restarting."""
        import logging
        import scripts.supervisor as supervisor

        state = {
            "supervisor_pid": None,
            "started_at": None,
            "backend_pid": None,
            "frontend_pid": None,
            "restart_count": 0,
            "last_restart": None,
            "last_restart_reason": None,
            "restart_timestamps": [],
            "hot_path_degraded_count": 0,
            "backend_no_response_count": 0,
            "cooldown_count": 0,
            "in_cooldown": False,
            "cooldown_until": None,
            "recorder_status_timeout_count": 0,
            "recorder_not_running_count": 0,
        }
        saved_states: list[dict] = []
        restart_calls: list[tuple[dict, bool, str | None]] = []

        monkeypatch.setattr("scripts.supervisor.signal.signal", lambda *args, **kwargs: None)
        monkeypatch.setattr("scripts.supervisor._load_state", lambda: state)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda current: saved_states.append(dict(current)))
        monkeypatch.setattr("scripts.supervisor._sweep_stale_depthhf_marker", lambda current: 0)
        monkeypatch.setattr("scripts.supervisor._find_rtb_backend_pids", lambda exclude_pid=None: [])
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: 9999 if port == 8000 else None)
        monkeypatch.setattr("scripts.supervisor._probe_port", _probe_port_from_pid_fn(lambda port: 9999 if port == 8000 else None))
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: False)
        monkeypatch.setattr("scripts.supervisor._get", lambda path, timeout=5: None)
        monkeypatch.setattr(
            "scripts.supervisor._restart_backend",
            lambda current, initial_startup=False, reason=None: restart_calls.append((dict(current), initial_startup, reason)),
        )
        monkeypatch.setattr("scripts.supervisor._start_uvicorn", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not start uvicorn")))
        monkeypatch.setattr(
            "scripts.supervisor._ensure_frontend",
            lambda current: setattr(supervisor, "_stop_flag", True),
        )
        monkeypatch.setattr("scripts.supervisor._ensure_recorder", lambda current: True)
        monkeypatch.setattr("scripts.supervisor._graceful_shutdown", lambda current: True)
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda seconds: None)

        supervisor._stop_flag = False
        with caplog.at_level(logging.ERROR, logger="supervisor"):
            supervisor._run_supervisor_loop()

        assert restart_calls == []
        assert state["restart_count"] == 0
        assert state["backend_no_response_count"] == 0
        errors = [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR]
        assert any("9999" in message for message in errors), errors
        assert any("untrusted_occupant" in message for message in errors), errors
        assert all(snapshot.get("restart_count", 0) == 0 for snapshot in saved_states)

    def test_main_loop_no_response_untrusted_skips_restart_and_logs_error(self, monkeypatch, caplog):
        """Main-loop no-response with untrusted occupant skips restart and counters."""
        import logging
        import scripts.supervisor as supervisor

        state = {
            "supervisor_pid": None,
            "started_at": None,
            "backend_pid": None,
            "frontend_pid": None,
            "restart_count": 0,
            "last_restart": None,
            "last_restart_reason": None,
            "restart_timestamps": [],
            "hot_path_degraded_count": 0,
            "backend_no_response_count": 0,
            "cooldown_count": 0,
            "in_cooldown": False,
            "cooldown_until": None,
            "recorder_status_timeout_count": 0,
            "recorder_not_running_count": 0,
        }
        saved_states: list[dict] = []
        restart_calls: list[tuple[dict, bool, str | None]] = []
        health_calls = [0]
        port_calls = [0]

        def fake_get(path, timeout=5):
            if path == "/health/hot-path":
                health_calls[0] += 1
                return {"healthy": True}
            return {"running": False}

        def fake_port_pid(port):
            if port != 8000:
                return None
            port_calls[0] += 1
            return 1234 if port_calls[0] <= 2 else 9999

        monkeypatch.setattr("scripts.supervisor.signal.signal", lambda *args, **kwargs: None)
        monkeypatch.setattr("scripts.supervisor._load_state", lambda: state)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda current: saved_states.append(dict(current)))
        monkeypatch.setattr("scripts.supervisor._sweep_stale_depthhf_marker", lambda current: 0)
        monkeypatch.setattr("scripts.supervisor._find_rtb_backend_pids", lambda exclude_pid=None: [])
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", fake_port_pid)
        monkeypatch.setattr("scripts.supervisor._probe_port", _probe_port_from_pid_fn(fake_port_pid))
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: pid == 1234)
        monkeypatch.setattr("scripts.supervisor._get", fake_get)
        monkeypatch.setattr(
            "scripts.supervisor._restart_backend",
            lambda current, initial_startup=False, reason=None: restart_calls.append((dict(current), initial_startup, reason)),
        )
        monkeypatch.setattr("scripts.supervisor._start_uvicorn", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not start uvicorn")))
        monkeypatch.setattr("scripts.supervisor._ensure_frontend", lambda current: None)
        monkeypatch.setattr("scripts.supervisor._ensure_recorder", lambda current: True)
        monkeypatch.setattr("scripts.supervisor._graceful_shutdown", lambda current: True)
        monkeypatch.setattr("scripts.supervisor.HEALTH_INTERVAL_S", 1)
        monkeypatch.setattr("scripts.supervisor.STATUS_LOG_INTERVAL_S", 0)
        monkeypatch.setattr("scripts.supervisor._log_periodic_status", lambda current: setattr(supervisor, "_stop_flag", True))
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda seconds: None)

        supervisor._stop_flag = False
        with caplog.at_level(logging.ERROR, logger="supervisor"):
            supervisor._run_supervisor_loop()

        assert restart_calls == []
        assert state["backend_no_response_count"] == 0
        assert state["restart_count"] == 0
        errors = [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR]
        assert any("9999" in message for message in errors), errors
        assert any("untrusted_occupant" in message for message in errors), errors
        assert all(snapshot.get("backend_no_response_count", 0) == 0 for snapshot in saved_states)

    def test_main_loop_free_port_restarts_immediately_without_no_response_backoff(self, monkeypatch):
        """A free port 8000 means backend is down and should restart immediately."""
        import scripts.supervisor as supervisor

        state = {
            "supervisor_pid": None,
            "started_at": None,
            "backend_pid": None,
            "frontend_pid": None,
            "restart_count": 0,
            "last_restart": None,
            "last_restart_reason": None,
            "restart_timestamps": [],
            "hot_path_degraded_count": 0,
            "backend_no_response_count": 0,
            "cooldown_count": 0,
            "in_cooldown": False,
            "cooldown_until": None,
            "recorder_status_timeout_count": 0,
            "recorder_not_running_count": 0,
        }
        saved_states: list[dict] = []
        restart_calls: list[tuple[bool, str | None, dict]] = []
        health_calls = [0]

        def fake_get(path, timeout=5):
            if path == "/health/hot-path":
                health_calls[0] += 1
                return {"healthy": True} if health_calls[0] == 1 else None
            return {"running": False}

        def fake_restart(current, initial_startup=False, reason=None):
            restart_calls.append((initial_startup, reason, dict(current)))
            setattr(supervisor, "_stop_flag", True)
            return False

        def fake_save_state(current):
            snapshot = dict(current)
            saved_states.append(snapshot)
            if snapshot.get("backend_no_response_count", 0) > 0:
                setattr(supervisor, "_stop_flag", True)

        monkeypatch.setattr("scripts.supervisor.signal.signal", lambda *args, **kwargs: None)
        monkeypatch.setattr("scripts.supervisor._load_state", lambda: state)
        monkeypatch.setattr("scripts.supervisor._save_state", fake_save_state)
        monkeypatch.setattr("scripts.supervisor._sweep_stale_depthhf_marker", lambda current: 0)
        monkeypatch.setattr("scripts.supervisor._find_rtb_backend_pids", lambda exclude_pid=None: [])
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: 1234 if port == 8000 and health_calls[0] == 0 else None)
        monkeypatch.setattr(
            "scripts.supervisor._probe_port",
            _probe_port_from_pid_fn(lambda port: 1234 if port == 8000 and health_calls[0] == 0 else None),
        )
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: pid == 1234)
        monkeypatch.setattr("scripts.supervisor._get", fake_get)
        monkeypatch.setattr("scripts.supervisor._restart_backend", fake_restart)
        monkeypatch.setattr("scripts.supervisor._ensure_frontend", lambda current: None)
        monkeypatch.setattr("scripts.supervisor._ensure_recorder", lambda current: True)
        monkeypatch.setattr("scripts.supervisor._graceful_shutdown", lambda current: True)
        monkeypatch.setattr("scripts.supervisor.HEALTH_INTERVAL_S", 1)
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda seconds: None)

        supervisor._stop_flag = False
        supervisor._run_supervisor_loop()

        assert len(restart_calls) == 1, "free port should trigger restart on the first no-response cycle"
        assert restart_calls[0][0] is False
        assert restart_calls[0][1] == "dead"
        assert restart_calls[0][2]["backend_no_response_count"] == 0
        assert state["backend_no_response_count"] == 0
        assert all(snapshot.get("backend_no_response_count", 0) == 0 for snapshot in saved_states)

    def test_main_loop_free_port_resets_l2_recorder_counters_too(self, monkeypatch):
        """Fix A: the free-port/backend-declared-dead branch must reset the L2
        debounce counters alongside the HF ones — stale L2 counts would fire a
        spurious restart once the backend recovers (debounce symmetry)."""
        import scripts.supervisor as supervisor

        state = {
            "supervisor_pid": None,
            "started_at": None,
            "backend_pid": None,
            "frontend_pid": None,
            "restart_count": 0,
            "last_restart": None,
            "last_restart_reason": None,
            "restart_timestamps": [],
            "hot_path_degraded_count": 0,
            "backend_no_response_count": 0,
            "cooldown_count": 0,
            "in_cooldown": False,
            "cooldown_until": None,
            "recorder_status_timeout_count": 3,
            "recorder_not_running_count": 2,
            "l2_recorder_status_timeout_count": 5,
            "l2_recorder_not_running_count": 4,
        }
        saved_states: list[dict] = []
        health_calls = [0]

        def fake_get(path, timeout=5):
            if path == "/health/hot-path":
                health_calls[0] += 1
                return {"healthy": True} if health_calls[0] == 1 else None
            return {"running": False}

        def fake_restart(current, initial_startup=False, reason=None):
            setattr(supervisor, "_stop_flag", True)
            return False

        def fake_save_state(current):
            snapshot = dict(current)
            saved_states.append(snapshot)
            if snapshot.get("backend_no_response_count", 0) > 0:
                setattr(supervisor, "_stop_flag", True)

        monkeypatch.setattr("scripts.supervisor.signal.signal", lambda *args, **kwargs: None)
        monkeypatch.setattr("scripts.supervisor._load_state", lambda: state)
        monkeypatch.setattr("scripts.supervisor._save_state", fake_save_state)
        monkeypatch.setattr("scripts.supervisor._sweep_stale_depthhf_marker", lambda current: 0)
        monkeypatch.setattr("scripts.supervisor._find_rtb_backend_pids", lambda exclude_pid=None: [])
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: 1234 if port == 8000 and health_calls[0] == 0 else None)
        monkeypatch.setattr(
            "scripts.supervisor._probe_port",
            _probe_port_from_pid_fn(lambda port: 1234 if port == 8000 and health_calls[0] == 0 else None),
        )
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: pid == 1234)
        monkeypatch.setattr("scripts.supervisor._get", fake_get)
        monkeypatch.setattr("scripts.supervisor._restart_backend", fake_restart)
        monkeypatch.setattr("scripts.supervisor._ensure_frontend", lambda current: None)
        monkeypatch.setattr("scripts.supervisor._ensure_recorder", lambda current: True)
        monkeypatch.setattr("scripts.supervisor._ensure_l2_raw_recorder", lambda current: True)
        monkeypatch.setattr("scripts.supervisor._graceful_shutdown", lambda current: True)
        monkeypatch.setattr("scripts.supervisor.HEALTH_INTERVAL_S", 1)
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda seconds: None)

        supervisor._stop_flag = False
        supervisor._run_supervisor_loop()

        assert state["recorder_status_timeout_count"] == 0
        assert state["recorder_not_running_count"] == 0
        assert state["l2_recorder_status_timeout_count"] == 0, "L2 timeout counter must reset on declared-dead"
        assert state["l2_recorder_not_running_count"] == 0, "L2 not-running counter must reset on declared-dead"

    def test_no_response_ceiling_resets_l2_recorder_counters_too(self, monkeypatch):
        """Fix A: the 'backend completely non-responsive' branch (no-response
        backoff path, distinct from the free-port branch) must also reset the
        L2 debounce counters — same 'stale counts would trigger false restarts'
        reasoning as the HF counters it already reset."""
        import scripts.supervisor as supervisor

        state = {
            "supervisor_pid": None,
            "started_at": None,
            "backend_pid": None,
            "frontend_pid": None,
            "restart_count": 0,
            "last_restart": None,
            "last_restart_reason": None,
            "restart_timestamps": [],
            "hot_path_degraded_count": 0,
            "backend_no_response_count": 5,
            "cooldown_count": 0,
            "in_cooldown": False,
            "cooldown_until": None,
            "recorder_status_timeout_count": 7,
            "recorder_not_running_count": 4,
            "l2_recorder_status_timeout_count": 6,
            "l2_recorder_not_running_count": 3,
        }
        health_calls = [0]

        def fake_get(path, timeout=5):
            if path == "/health/hot-path":
                health_calls[0] += 1
                if health_calls[0] == 1:
                    return {"healthy": True}
                return None
            return {"running": False}

        def fake_restart(current, initial_startup=False, reason=None):
            setattr(supervisor, "_stop_flag", True)
            return False

        monkeypatch.setattr("scripts.supervisor.signal.signal", lambda *args, **kwargs: None)
        monkeypatch.setattr("scripts.supervisor._load_state", lambda: state)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda current: None)
        monkeypatch.setattr("scripts.supervisor._sweep_stale_depthhf_marker", lambda current: 0)
        monkeypatch.setattr("scripts.supervisor._find_rtb_backend_pids", lambda exclude_pid=None: [])
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: 1234 if port == 8000 else None)
        monkeypatch.setattr("scripts.supervisor._probe_port", _probe_port_from_pid_fn(lambda port: 1234 if port == 8000 else None))
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: pid == 1234)
        monkeypatch.setattr("scripts.supervisor._get", fake_get)
        monkeypatch.setattr("scripts.supervisor._restart_backend", fake_restart)
        monkeypatch.setattr("scripts.supervisor._ensure_frontend", lambda current: None)
        monkeypatch.setattr("scripts.supervisor._ensure_recorder", lambda current: True)
        monkeypatch.setattr("scripts.supervisor._ensure_l2_raw_recorder", lambda current: True)
        monkeypatch.setattr("scripts.supervisor._graceful_shutdown", lambda current: True)
        monkeypatch.setattr("scripts.supervisor.HEALTH_INTERVAL_S", 1)
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda seconds: None)

        supervisor._stop_flag = False
        supervisor._run_supervisor_loop()

        assert state["recorder_status_timeout_count"] == 0
        assert state["recorder_not_running_count"] == 0
        assert state["l2_recorder_status_timeout_count"] == 0, "L2 timeout counter must reset when backend is unresponsive"
        assert state["l2_recorder_not_running_count"] == 0, "L2 not-running counter must reset when backend is unresponsive"

    def test_no_response_dead_restart_persists_reason(self, monkeypatch):
        """Ceiling-triggered no-response restart persists reason='dead' before restart."""
        import scripts.supervisor as supervisor

        state = {
            "supervisor_pid": None,
            "started_at": None,
            "backend_pid": None,
            "frontend_pid": None,
            "restart_count": 0,
            "last_restart": None,
            "last_restart_reason": None,
            "restart_timestamps": [],
            "hot_path_degraded_count": 0,
            "backend_no_response_count": 5,
            "cooldown_count": 0,
            "in_cooldown": False,
            "cooldown_until": None,
            "recorder_status_timeout_count": 7,
            "recorder_not_running_count": 4,
        }
        saved_states: list[dict] = []
        health_calls = [0]
        restart_reasons: list[str | None] = []

        def fake_get(path, timeout=5):
            if path == "/health/hot-path":
                health_calls[0] += 1
                if health_calls[0] == 1:
                    return {"healthy": True}
                return None
            return {"running": False}

        def fake_restart(current, initial_startup=False, reason=None):
            restart_reasons.append(reason)
            assert current["last_restart_reason"] == "dead"
            setattr(supervisor, "_stop_flag", True)
            return False

        monkeypatch.setattr("scripts.supervisor.signal.signal", lambda *args, **kwargs: None)
        monkeypatch.setattr("scripts.supervisor._load_state", lambda: state)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda current: saved_states.append(dict(current)))
        monkeypatch.setattr("scripts.supervisor._sweep_stale_depthhf_marker", lambda current: 0)
        monkeypatch.setattr("scripts.supervisor._find_rtb_backend_pids", lambda exclude_pid=None: [])
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: 1234 if port == 8000 else None)
        monkeypatch.setattr("scripts.supervisor._probe_port", _probe_port_from_pid_fn(lambda port: 1234 if port == 8000 else None))
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: pid == 1234)
        monkeypatch.setattr("scripts.supervisor._get", fake_get)
        monkeypatch.setattr("scripts.supervisor._restart_backend", fake_restart)
        monkeypatch.setattr("scripts.supervisor._ensure_frontend", lambda current: None)
        monkeypatch.setattr("scripts.supervisor._ensure_recorder", lambda current: True)
        monkeypatch.setattr("scripts.supervisor._graceful_shutdown", lambda current: True)
        monkeypatch.setattr("scripts.supervisor.HEALTH_INTERVAL_S", 1)
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda seconds: None)

        supervisor._stop_flag = False
        supervisor._run_supervisor_loop()

        assert restart_reasons == ["dead"]
        assert state["last_restart_reason"] == "dead"
        assert any(snapshot.get("last_restart_reason") == "dead" for snapshot in saved_states)


class TestUntrustedActionBlock:
    """All restart/stop/flush/health actions blocked when trust is untrusted."""

    def test_safe_kill_port_8000_blocks_untrusted(self, monkeypatch):
        """_safe_kill_port_8000 returns None for untrusted occupant (no kill)."""
        from scripts.supervisor import _safe_kill_port_8000

        monkeypatch.setattr(
            "scripts.supervisor._get_pid_from_port", lambda port: 9999
        )
        monkeypatch.setattr(
            "scripts.supervisor._is_pid_trusted_backend", lambda pid: False,
        )
        monkeypatch.setattr(
            "scripts.supervisor._kill_pid", lambda pid, tree=False: None,
        )
        monkeypatch.setattr("scripts.supervisor.logger", __import__("logging").getLogger("test"))

        state = {"backend_pid": None}
        result = _safe_kill_port_8000(state)
        assert result is None, "Must not kill untrusted occupant"

    def test_confirm_stop_blocks_untrusted(self, monkeypatch):
        """confirm_stop skips when port is untrusted."""
        from scripts.supervisor import confirm_stop

        monkeypatch.setattr(
            "scripts.supervisor._is_port_8000_trusted",
            lambda: (False, 9999),
        )
        monkeypatch.setattr("scripts.supervisor.logger", __import__("logging").getLogger("test"))

        assert confirm_stop({}, max_wait_s=1.0) is False


class TestConfirmStop:
    """confirm_stop() flushes DepthHF recorder and confirms stopped before teardown."""

    def test_confirm_stop_exists(self):
        """confirm_stop() helper is importable."""
        from scripts.supervisor import confirm_stop
        assert callable(confirm_stop)

    def test_confirm_stop_skips_when_untrusted(self, monkeypatch):
        """confirm_stop returns False immediately when port is untrusted."""
        from scripts.supervisor import confirm_stop

        monkeypatch.setattr(
            "scripts.supervisor._is_port_8000_trusted",
            lambda: (False, 9999),
        )
        monkeypatch.setattr("scripts.supervisor.logger", __import__("logging").getLogger("test"))

        result = confirm_stop({}, max_wait_s=1.0)
        assert result is False, "Must return False when untrusted"

    def test_confirm_stop_revalidates_before_each_status_poll(self, monkeypatch):
        """Polling must stop once the current port-8000 listener is no longer trusted."""
        from scripts.supervisor import BackendTrust, confirm_stop

        trust_calls = {"count": 0}
        status_calls: list[str] = []

        def fake_trust():
            trust_calls["count"] += 1
            if trust_calls["count"] <= 2:
                return BackendTrust("trusted", 12345, "project-owned uvicorn backend")
            return BackendTrust("untrusted", 99999, "port 8000 occupied by a process that is not project-owned")

        def fake_get(path, timeout=3):
            status_calls.append(path)
            return {"running": True}

        now = [1000.0]

        monkeypatch.setattr(
            "scripts.supervisor._is_port_8000_trusted",
            lambda: (True, 12345),
        )
        monkeypatch.setattr("scripts.supervisor._get_backend_trust", fake_trust)
        monkeypatch.setattr(
            "scripts.supervisor._post",
            lambda path, timeout=10: (200, {"status": "stopped", "session_snapshots": 3}),
        )
        monkeypatch.setattr("scripts.supervisor._get", fake_get)
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor.time.time", lambda: now[0])
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: now.__setitem__(0, now[0] + s))

        result = confirm_stop({"backend_pid": 12345}, max_wait_s=4.0)

        assert result is False
        assert status_calls == ["/recorder/depth-hf/status"]
        assert trust_calls["count"] >= 3

    def test_confirm_stop_treats_failed_stop_response_as_unsafe(self, monkeypatch):
        """A failed recorder stop response must not be treated as safe shutdown."""
        from scripts.supervisor import confirm_stop

        get_calls: list[str] = []

        monkeypatch.setattr(
            "scripts.supervisor._is_port_8000_trusted",
            lambda: (True, 12345),
        )
        monkeypatch.setattr(
            "scripts.supervisor._trusted_post",
            lambda path, timeout=10: (500, {"status": "stop_failed", "reason": "final_flush_failed"}),
        )
        monkeypatch.setattr(
            "scripts.supervisor._trusted_get",
            lambda path, timeout=3: get_calls.append(path) or {"running": False},
        )
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: True)

        assert confirm_stop({"backend_pid": 12345}, max_wait_s=1.0) is False
        assert get_calls == [], "failed stop response must short-circuit before status polling"

    def test_confirm_stop_treats_stopped_but_dirty_status_as_unsafe(self, monkeypatch):
        """A non-running recorder with a dirty failed-stop state is still unsafe."""
        from scripts.supervisor import confirm_stop

        status_calls: list[str] = []
        now = [0.0]

        monkeypatch.setattr(
            "scripts.supervisor._is_port_8000_trusted",
            lambda: (True, 12345),
        )
        monkeypatch.setattr(
            "scripts.supervisor._trusted_post",
            lambda path, timeout=10: (409, {"detail": "already stopped"}),
        )
        monkeypatch.setattr(
            "scripts.supervisor._trusted_get",
            lambda path, timeout=3: status_calls.append(path) or {
                "running": False,
                "status": "stop_failed",
                "stop_failed": True,
                "writer_lock": True,
                "dirty_buffer": True,
                "pending_buffer_count": 2,
            },
        )
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor.time.time", lambda: now[0])
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: now.__setitem__(0, now[0] + s))

        assert confirm_stop({"backend_pid": 12345}, max_wait_s=1.0) is False
        assert status_calls == ["/recorder/depth-hf/status"]

    def test_depth_hf_stop_route_surfaces_failed_final_flush(self, monkeypatch):
        """The API must convert a failed final flush into a non-200 stop response."""
        import asyncio
        from types import SimpleNamespace

        from fastapi import HTTPException

        from backend.api import routes

        class FakeRecorder:
            _running = True

            def get_status(self):
                return {"running": True, "status": "running"}

            async def stop(self):
                return {
                    "status": "stop_failed",
                    "reason": "final_flush_failed",
                    "error": "disk full",
                    "buffered_snapshots": 3,
                }

        routes.set_app_state(SimpleNamespace(depth_hf_recorder=FakeRecorder()))

        with __import__("pytest").raises(HTTPException) as exc_info:
            asyncio.run(routes.stop_depth_hf_recorder())

        assert exc_info.value.status_code == 500
        assert exc_info.value.detail["status"] == "stop_failed"
        assert exc_info.value.detail["reason"] == "final_flush_failed"
        routes.set_app_state(None)

    def test_depth_hf_stop_route_allows_retry_after_failed_stop_state(self, monkeypatch):
        """The API must retry/surface failed-stop state even when _running is already false."""
        import asyncio
        from types import SimpleNamespace

        from fastapi import HTTPException

        from backend.api import routes

        class FakeRecorder:
            _running = False

            def get_status(self):
                return {
                    "running": False,
                    "status": "stop_failed",
                    "stop_failed": True,
                    "writer_lock": True,
                    "dirty_buffer": True,
                    "pending_buffer_count": 2,
                }

            async def stop(self):
                return {
                    "status": "stop_failed",
                    "reason": "final_flush_failed",
                    "error": "disk full",
                    "pending_buffer_count": 2,
                }

        routes.set_app_state(SimpleNamespace(depth_hf_recorder=FakeRecorder()))

        with __import__("pytest").raises(HTTPException) as exc_info:
            asyncio.run(routes.stop_depth_hf_recorder())

        assert exc_info.value.status_code == 500
        assert exc_info.value.detail["status"] == "stop_failed"
        routes.set_app_state(None)

    def test_depth_hf_stop_route_rejects_unsafe_inactive_status_without_stop_failed(self, monkeypatch):
        """Unsafe stopped status must not collapse into a safe-looking inactive 409."""
        import asyncio
        from types import SimpleNamespace

        from fastapi import HTTPException

        from backend.api import routes

        stop_calls = {"count": 0}

        class FakeRecorder:
            _running = False

            def get_status(self):
                return {
                    "running": False,
                    "status": "stopped",
                    "stop_failed": False,
                    "writer_lock": True,
                    "dirty_buffer": True,
                    "pending_buffer_count": 1,
                }

            async def stop(self):
                stop_calls["count"] += 1
                return {"status": "already_stopped"}

        routes.set_app_state(SimpleNamespace(depth_hf_recorder=FakeRecorder()))

        with __import__("pytest").raises(HTTPException) as exc_info:
            asyncio.run(routes.stop_depth_hf_recorder())

        assert exc_info.value.status_code == 500
        assert exc_info.value.detail["status"] == "stop_unsafe"
        assert exc_info.value.detail["reason"] == "inactive_but_unsafe"
        assert stop_calls["count"] == 0
        routes.set_app_state(None)


class TestEnsureL2RawRecorder:
    """_ensure_l2_raw_recorder() mirrors _ensure_recorder() for the L2RawRecorder."""

    def test_ensure_l2_raw_recorder_exists(self):
        from scripts.supervisor import _ensure_l2_raw_recorder
        assert callable(_ensure_l2_raw_recorder)

    def test_ensure_l2_raw_recorder_returns_true_when_already_running(self, monkeypatch):
        from scripts.supervisor import _ensure_l2_raw_recorder

        post_calls: list[str] = []
        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, 1234))
        monkeypatch.setattr(
            "scripts.supervisor._trusted_get",
            lambda path, timeout=5, **kw: {"running": True} if path == "/recorder/depth-l2-raw/status" else None,
        )
        monkeypatch.setattr(
            "scripts.supervisor._trusted_post",
            lambda path, timeout=15, **kw: post_calls.append(path) or (200, {"status": "started"}),
        )
        monkeypatch.setattr("scripts.supervisor.logger", __import__("logging").getLogger("test"))

        assert _ensure_l2_raw_recorder({}) is True
        assert post_calls == [], "must not POST /start when already running"

    def test_ensure_l2_raw_recorder_starts_when_not_running(self, monkeypatch):
        """Manual-start endpoint gets auto-started by the supervisor (lazy instantiation)."""
        from scripts.supervisor import _ensure_l2_raw_recorder

        post_calls: list[str] = []
        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, 1234))
        monkeypatch.setattr(
            "scripts.supervisor._trusted_get",
            lambda path, timeout=5, **kw: {"status": "not_initialized", "running": False},
        )
        monkeypatch.setattr(
            "scripts.supervisor._trusted_post",
            lambda path, timeout=15, **kw: post_calls.append(path) or (200, {"status": "started"}),
        )
        monkeypatch.setattr("scripts.supervisor.logger", __import__("logging").getLogger("test"))

        assert _ensure_l2_raw_recorder({}) is True
        assert post_calls == ["/recorder/depth-l2-raw/start"]

    def test_ensure_l2_raw_recorder_treats_409_as_success(self, monkeypatch):
        from scripts.supervisor import _ensure_l2_raw_recorder

        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, 1234))
        monkeypatch.setattr(
            "scripts.supervisor._trusted_get",
            lambda path, timeout=5, **kw: {"running": False},
        )
        monkeypatch.setattr(
            "scripts.supervisor._trusted_post",
            lambda path, timeout=15, **kw: (409, {"detail": "already active"}),
        )
        monkeypatch.setattr("scripts.supervisor.logger", __import__("logging").getLogger("test"))

        assert _ensure_l2_raw_recorder({}) is True

    def test_ensure_l2_raw_recorder_skips_when_untrusted(self, monkeypatch):
        from scripts.supervisor import _ensure_l2_raw_recorder

        get_calls: list[str] = []
        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (False, 9999))
        monkeypatch.setattr(
            "scripts.supervisor._trusted_get",
            lambda path, timeout=5, **kw: get_calls.append(path) or {"running": True},
        )
        monkeypatch.setattr("scripts.supervisor.logger", __import__("logging").getLogger("test"))

        assert _ensure_l2_raw_recorder({}) is False
        assert get_calls == [], "must never poll L2 status on untrusted occupant"

    def test_ensure_l2_raw_recorder_fails_after_retries_exhausted(self, monkeypatch):
        from scripts.supervisor import _ensure_l2_raw_recorder

        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, 1234))
        monkeypatch.setattr(
            "scripts.supervisor._trusted_get",
            lambda path, timeout=5, **kw: {"running": False},
        )
        monkeypatch.setattr(
            "scripts.supervisor._trusted_post",
            lambda path, timeout=15, **kw: (500, {"detail": "boom"}),
        )
        monkeypatch.setattr("scripts.supervisor.RECORDER_RETRY_COUNT", 2)
        monkeypatch.setattr("scripts.supervisor.RECORDER_RETRY_WAIT_S", 0)
        monkeypatch.setattr("scripts.supervisor.logger", __import__("logging").getLogger("test"))

        assert _ensure_l2_raw_recorder({}) is False


class TestL2RawRecorderWarmupAutoStart:
    """Touchpoint 1: L2 auto-start is attempted right after HFRecorder during warm-up."""

    def _base_state(self) -> dict:
        return {
            "supervisor_pid": None,
            "started_at": None,
            "backend_pid": None,
            "frontend_pid": None,
            "restart_count": 0,
            "last_restart": None,
            "last_restart_reason": None,
            "restart_timestamps": [],
            "hot_path_degraded_count": 0,
            "backend_no_response_count": 0,
            "cooldown_count": 0,
            "in_cooldown": False,
            "cooldown_until": None,
            "recorder_status_timeout_count": 0,
            "recorder_not_running_count": 0,
            "l2_recorder_status_timeout_count": 0,
            "l2_recorder_not_running_count": 0,
        }

    def test_startup_healthy_backend_calls_ensure_l2_raw_recorder_after_hf(self, monkeypatch):
        """During the healthy-at-startup branch, L2 must be ensured right after HFRecorder."""
        import scripts.supervisor as supervisor

        state = self._base_state()
        calls: list[str] = []

        def fake_get(path, timeout=5):
            if path == "/health/hot-path":
                return {"healthy": True}
            return {"running": False}

        monkeypatch.setattr("scripts.supervisor.signal.signal", lambda *args, **kwargs: None)
        monkeypatch.setattr("scripts.supervisor._load_state", lambda: state)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda current: None)
        monkeypatch.setattr("scripts.supervisor._sweep_stale_depthhf_marker", lambda current: 0)
        monkeypatch.setattr("scripts.supervisor._find_rtb_backend_pids", lambda exclude_pid=None: [])
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: 1234 if port == 8000 else None)
        monkeypatch.setattr("scripts.supervisor._probe_port", _probe_port_from_pid_fn(lambda port: 1234 if port == 8000 else None))
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: pid == 1234)
        monkeypatch.setattr("scripts.supervisor._get", fake_get)
        monkeypatch.setattr("scripts.supervisor._ensure_recorder", lambda current: calls.append("hf") or True)
        monkeypatch.setattr("scripts.supervisor._ensure_l2_raw_recorder", lambda current: calls.append("l2") or True)
        monkeypatch.setattr(
            "scripts.supervisor._ensure_frontend",
            lambda current: setattr(supervisor, "_stop_flag", True),
        )
        monkeypatch.setattr("scripts.supervisor._graceful_shutdown", lambda current: True)
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda seconds: None)

        supervisor._stop_flag = False
        supervisor._run_supervisor_loop()

        assert calls == ["hf", "l2"], "L2 must be ensured right after HFRecorder during warm-up"


class TestL2RawRecorderRestartOnDeath:
    """Touchpoint 2: a dead L2RawRecorder is relaunched via the same debounce mechanism
    used for HFRecorder — silent death means permanent loss of a capture-or-lose-forever
    stream, so this restart-on-death path is critical."""

    def _base_state(self) -> dict:
        return {
            "supervisor_pid": None,
            "started_at": None,
            "backend_pid": None,
            "frontend_pid": None,
            "restart_count": 0,
            "last_restart": None,
            "last_restart_reason": None,
            "restart_timestamps": [],
            "hot_path_degraded_count": 0,
            "backend_no_response_count": 0,
            "cooldown_count": 0,
            "in_cooldown": False,
            "cooldown_until": None,
            "recorder_status_timeout_count": 0,
            "recorder_not_running_count": 0,
            "l2_recorder_status_timeout_count": 0,
            "l2_recorder_not_running_count": 0,
        }

    def test_l2_recorder_not_running_restarts_after_consecutive_fails_threshold(self, monkeypatch):
        """L2 running=false for L2_RECORDER_RESTART_CONSECUTIVE_FAILS consecutive cycles
        triggers _ensure_l2_raw_recorder — same debounce contract as the HFRecorder.

        Note: _ensure_l2_raw_recorder is also called once unconditionally during startup
        warm-up (see TestL2RawRecorderWarmupAutoStart) — this test isolates the MAIN-LOOP
        debounce-triggered calls by tracking a "post-startup" phase marker (flipped by
        _ensure_frontend, which fires exactly once right after warm-up completes).
        """
        import scripts.supervisor as supervisor

        state = self._base_state()
        phase = {"post_startup": False}
        loop_l2_calls = [0]
        loop_hf_calls = [0]

        def fake_get(path, timeout=5):
            if path == "/health/hot-path":
                return {"healthy": True}
            if path == "/recorder/depth-hf/status":
                return {"running": True}  # HFRecorder healthy — must not trigger HF restart
            if path == "/recorder/depth-l2-raw/status":
                return {"running": False}  # L2 dead every cycle
            return {"running": False}

        def fake_ensure_l2(current):
            if phase["post_startup"]:
                loop_l2_calls[0] += 1
                setattr(supervisor, "_stop_flag", True)
            return True

        def fake_ensure_hf(current):
            if phase["post_startup"]:
                loop_hf_calls[0] += 1
            return True

        def mark_post_startup(current):
            phase["post_startup"] = True

        monkeypatch.setattr("scripts.supervisor.signal.signal", lambda *args, **kwargs: None)
        monkeypatch.setattr("scripts.supervisor._load_state", lambda: state)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda current: None)
        monkeypatch.setattr("scripts.supervisor._sweep_stale_depthhf_marker", lambda current: 0)
        monkeypatch.setattr("scripts.supervisor._find_rtb_backend_pids", lambda exclude_pid=None: [])
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: 1234 if port == 8000 else None)
        monkeypatch.setattr("scripts.supervisor._probe_port", _probe_port_from_pid_fn(lambda port: 1234 if port == 8000 else None))
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: pid == 1234)
        monkeypatch.setattr("scripts.supervisor._get", fake_get)
        monkeypatch.setattr("scripts.supervisor._ensure_recorder", fake_ensure_hf)
        monkeypatch.setattr("scripts.supervisor._ensure_l2_raw_recorder", fake_ensure_l2)
        monkeypatch.setattr("scripts.supervisor._ensure_frontend", mark_post_startup)
        monkeypatch.setattr("scripts.supervisor._graceful_shutdown", lambda current: True)
        monkeypatch.setattr("scripts.supervisor.HEALTH_INTERVAL_S", 1)
        monkeypatch.setattr("scripts.supervisor.L2_RECORDER_RESTART_CONSECUTIVE_FAILS", 2)
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda seconds: None)

        supervisor._stop_flag = False
        supervisor._run_supervisor_loop()

        assert loop_l2_calls[0] == 1, "restart must fire exactly once the debounce threshold is reached"
        assert loop_hf_calls[0] == 0, "HFRecorder must never be restarted — it reports running=True"
        assert state["l2_recorder_not_running_count"] == 0, "counter must reset after triggering restart"

    def test_l2_recorder_below_threshold_does_not_restart(self, monkeypatch):
        """Below L2_RECORDER_RESTART_CONSECUTIVE_FAILS, no restart — tolerates transient blips.

        Same post-startup phase isolation as the threshold test above.
        """
        import scripts.supervisor as supervisor

        state = self._base_state()
        phase = {"post_startup": False}
        loop_l2_calls = [0]

        def fake_get(path, timeout=5):
            if path == "/health/hot-path":
                return {"healthy": True}
            if path == "/recorder/depth-hf/status":
                return {"running": True}
            if path == "/recorder/depth-l2-raw/status":
                return {"running": False}
            return {"running": False}

        def fake_ensure_l2(current):
            if phase["post_startup"]:
                loop_l2_calls[0] += 1
            return True

        def mark_post_startup(current):
            phase["post_startup"] = True

        def stop_after_first_cycle(current):
            # _log_periodic_status runs at the END of the healthy-branch handling
            # (after the L2 debounce block), only inside the main loop — never
            # during startup warm-up. Stopping here isolates exactly one
            # post-startup cycle.
            setattr(supervisor, "_stop_flag", True)

        monkeypatch.setattr("scripts.supervisor.signal.signal", lambda *args, **kwargs: None)
        monkeypatch.setattr("scripts.supervisor._load_state", lambda: state)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda current: None)
        monkeypatch.setattr("scripts.supervisor._sweep_stale_depthhf_marker", lambda current: 0)
        monkeypatch.setattr("scripts.supervisor._find_rtb_backend_pids", lambda exclude_pid=None: [])
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: 1234 if port == 8000 else None)
        monkeypatch.setattr("scripts.supervisor._probe_port", _probe_port_from_pid_fn(lambda port: 1234 if port == 8000 else None))
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: pid == 1234)
        monkeypatch.setattr("scripts.supervisor._get", fake_get)
        monkeypatch.setattr("scripts.supervisor._ensure_recorder", lambda current: True)
        monkeypatch.setattr("scripts.supervisor._ensure_l2_raw_recorder", fake_ensure_l2)
        monkeypatch.setattr("scripts.supervisor._ensure_frontend", mark_post_startup)
        monkeypatch.setattr("scripts.supervisor._graceful_shutdown", lambda current: True)
        monkeypatch.setattr("scripts.supervisor.HEALTH_INTERVAL_S", 1)
        monkeypatch.setattr("scripts.supervisor.STATUS_LOG_INTERVAL_S", 0)
        monkeypatch.setattr("scripts.supervisor._log_periodic_status", stop_after_first_cycle)
        monkeypatch.setattr("scripts.supervisor.L2_RECORDER_RESTART_CONSECUTIVE_FAILS", 2)
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda seconds: None)

        supervisor._stop_flag = False
        supervisor._run_supervisor_loop()

        assert loop_l2_calls[0] == 0, "single cycle below the debounce threshold must not restart"
        assert state["l2_recorder_not_running_count"] == 1


class TestConfirmStopL2RawRecorder:
    """Touchpoint 3: confirm_stop() flushes the L2RawRecorder after the HFRecorder,
    before destructive teardown. HFRecorder behavior must remain unchanged."""

    def test_confirm_stop_flushes_l2_after_hf_success(self, monkeypatch):
        """Happy path: HF flush confirms stopped, then L2 flush confirms stopped too."""
        from scripts.supervisor import confirm_stop

        post_calls: list[str] = []
        get_calls: list[str] = []

        def fake_post(path, timeout=10):
            post_calls.append(path)
            return 200, {"status": "stopped", "session_snapshots": 3, "session_diffs": 5, "session_checkpoints": 1}

        def fake_get(path, timeout=3):
            get_calls.append(path)
            return {"running": False, "writer_lock": False, "dirty_buffer": False, "stop_failed": False}

        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, 1234))
        monkeypatch.setattr("scripts.supervisor._trusted_post", fake_post)
        monkeypatch.setattr("scripts.supervisor._trusted_get", fake_get)
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor.logger", __import__("logging").getLogger("test"))

        assert confirm_stop({"backend_pid": 12345}, max_wait_s=2.0) is True
        assert post_calls == ["/recorder/depth-hf/stop", "/recorder/depth-l2-raw/stop"]
        assert get_calls == ["/recorder/depth-hf/status", "/recorder/depth-l2-raw/status"]

    def test_confirm_stop_skips_l2_when_hf_flush_unsafe(self, monkeypatch):
        """If the HFRecorder flush fails/unsafe, L2 must never be touched (short-circuit)."""
        from scripts.supervisor import confirm_stop

        post_calls: list[str] = []

        def fake_post(path, timeout=10):
            post_calls.append(path)
            return 500, {"status": "stop_failed"}

        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, 1234))
        monkeypatch.setattr("scripts.supervisor._trusted_post", fake_post)
        monkeypatch.setattr(
            "scripts.supervisor._trusted_get",
            lambda path, timeout=3: (_ for _ in ()).throw(AssertionError("must not poll status when HF flush fails")),
        )
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor.logger", __import__("logging").getLogger("test"))

        assert confirm_stop({"backend_pid": 12345}, max_wait_s=1.0) is False
        assert post_calls == ["/recorder/depth-hf/stop"], "L2 stop must not be called when HF flush is unsafe"

    def test_confirm_stop_treats_l2_not_initialized_as_safe(self, monkeypatch):
        """L2 is lazy/manual-start: if it was never started, /stop returns 503 and the
        subsequent status poll reports not_initialized — both must be treated as safe
        (nothing to flush), not as a failure."""
        from scripts.supervisor import confirm_stop

        def fake_post(path, timeout=10):
            if path == "/recorder/depth-hf/stop":
                return 200, {"status": "stopped", "session_snapshots": 0}
            return 503, {"detail": "DepthL2RawRecorder no inicializado"}

        def fake_get(path, timeout=3):
            if path == "/recorder/depth-hf/status":
                return {"running": False, "writer_lock": False, "dirty_buffer": False, "stop_failed": False}
            return {"status": "not_initialized", "running": False}

        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, 1234))
        monkeypatch.setattr("scripts.supervisor._trusted_post", fake_post)
        monkeypatch.setattr("scripts.supervisor._trusted_get", fake_get)
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor.logger", __import__("logging").getLogger("test"))

        assert confirm_stop({"backend_pid": 12345}, max_wait_s=1.0) is True

    def test_confirm_stop_treats_l2_dirty_status_as_unsafe(self, monkeypatch):
        """A non-running L2 recorder with pending diff/checkpoint buffers is unsafe."""
        from scripts.supervisor import confirm_stop

        status_calls: list[str] = []

        def fake_post(path, timeout=10):
            if path == "/recorder/depth-hf/stop":
                return 200, {"status": "stopped", "session_snapshots": 0}
            return 409, {"detail": "already stopped"}

        def fake_get(path, timeout=3):
            if path == "/recorder/depth-hf/status":
                return {"running": False, "writer_lock": False, "dirty_buffer": False, "stop_failed": False}
            status_calls.append(path)
            return {
                "running": False,
                "status": "stopped",
                "writer_lock": False,
                "dirty_buffer": True,
                "pending_diff_count": 3,
                "pending_checkpoint_count": 0,
            }

        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, 1234))
        monkeypatch.setattr("scripts.supervisor._trusted_post", fake_post)
        monkeypatch.setattr("scripts.supervisor._trusted_get", fake_get)
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor.logger", __import__("logging").getLogger("test"))

        assert confirm_stop({"backend_pid": 12345}, max_wait_s=1.0) is False
        assert status_calls == ["/recorder/depth-l2-raw/status"]

    def test_is_safe_l2_recorder_stopped_status_helper(self):
        from scripts.supervisor import _is_safe_l2_recorder_stopped_status

        assert _is_safe_l2_recorder_stopped_status(None) is False
        assert _is_safe_l2_recorder_stopped_status({"running": True}) is False
        assert _is_safe_l2_recorder_stopped_status({"running": False}) is True
        assert _is_safe_l2_recorder_stopped_status(
            {"running": False, "pending_diff_count": 1}
        ) is False
        assert _is_safe_l2_recorder_stopped_status(
            {"running": False, "pending_checkpoint_count": 2}
        ) is False
        assert _is_safe_l2_recorder_stopped_status(
            {"running": False, "writer_lock": True}
        ) is False
        assert _is_safe_l2_recorder_stopped_status(
            {"running": False, "stop_failed": True}
        ) is False


class TestCmdStopFlushesL2RawRecorder:
    """cmd_stop() CLI path (`python scripts/supervisor.py stop`) must flush BOTH
    HFRecorder and L2RawRecorder — this is the exact command an operator runs on
    the VPS, so a missing L2 flush means silent loss of buffered diffs/checkpoints
    (capture-or-lose-forever data)."""

    def _base_state(self) -> dict:
        return {
            "backend_pid": 22222,
            "frontend_pid": 11111,
            "supervisor_pid": 33333,
            "in_cooldown": False,
            "cooldown_until": None,
        }

    def test_cmd_stop_flushes_both_recorders_happy_path(self, monkeypatch, capsys):
        """Both HF and L2 get POSTed /stop, in order, with output confirming each."""
        from scripts.supervisor import cmd_stop

        post_calls: list[str] = []

        def fake_post(path, timeout=35):
            post_calls.append(path)
            if path == "/recorder/depth-hf/stop":
                return 200, {"status": "stopped", "session_snapshots": 42}
            return 200, {"status": "stopped", "session_diffs": 100, "session_checkpoints": 7}

        monkeypatch.setattr("scripts.supervisor._load_state", lambda: self._base_state())
        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, 22222))
        monkeypatch.setattr("scripts.supervisor._should_query_trusted_backend", lambda trusted, occupant: True)
        monkeypatch.setattr("scripts.supervisor._trusted_post", fake_post)
        monkeypatch.setattr("scripts.supervisor._wait_for_recorder_stopped", lambda state, max_wait_s=30: True)
        monkeypatch.setattr("scripts.supervisor._wait_for_l2_raw_recorder_stopped", lambda state, max_wait_s=30: True)
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: pid in {11111, 22222, 33333})
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_frontend", lambda pid, supervisor_pid=None: True)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_supervisor", lambda pid: True)
        # A real kill removes the PID; the post-kill poll must see it dead.
        monkeypatch.setattr("scripts.supervisor._poll_pid_dead", lambda pid, max_wait_s=5.0, interval_s=0.25: True)
        monkeypatch.setattr("scripts.supervisor._kill_pid", lambda pid, tree=False: None)
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._kill_all_rtb_backends", lambda exclude_pid=None: 0)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: None)
        # B1: el gate final del puerto 8000 lee _probe_port directamente.
        monkeypatch.setattr(
            "scripts.supervisor._probe_port",
            lambda port: PortProbe(state="free", pid=None, reason="test"),
        )

        cmd_stop()
        out = capsys.readouterr().out

        assert post_calls == ["/recorder/depth-hf/stop", "/recorder/depth-l2-raw/stop"]
        assert "hfrecorder detenido" in out.lower()
        assert "42" in out
        assert "l2rawrecorder detenido" in out.lower()
        assert "100" in out and "7" in out

    def test_cmd_stop_flushes_l2_when_hf_not_active(self, monkeypatch, capsys):
        """Even when HF was not active (404/409), the L2 flush must still be attempted."""
        from scripts.supervisor import cmd_stop

        post_calls: list[str] = []

        def fake_post(path, timeout=35):
            post_calls.append(path)
            if path == "/recorder/depth-hf/stop":
                return 409, {"detail": "not active"}
            return 200, {"status": "stopped", "session_diffs": 3, "session_checkpoints": 1}

        monkeypatch.setattr("scripts.supervisor._load_state", lambda: self._base_state())
        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, 22222))
        monkeypatch.setattr("scripts.supervisor._should_query_trusted_backend", lambda trusted, occupant: True)
        monkeypatch.setattr("scripts.supervisor._trusted_post", fake_post)
        monkeypatch.setattr("scripts.supervisor._wait_for_l2_raw_recorder_stopped", lambda state, max_wait_s=30: True)
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: pid in {11111, 22222, 33333})
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_frontend", lambda pid, supervisor_pid=None: True)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_supervisor", lambda pid: True)
        # A real kill removes the PID; the post-kill poll must see it dead.
        monkeypatch.setattr("scripts.supervisor._poll_pid_dead", lambda pid, max_wait_s=5.0, interval_s=0.25: True)
        monkeypatch.setattr("scripts.supervisor._kill_pid", lambda pid, tree=False: None)
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._kill_all_rtb_backends", lambda exclude_pid=None: 0)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: None)
        # B1: el gate final del puerto 8000 lee _probe_port directamente.
        monkeypatch.setattr(
            "scripts.supervisor._probe_port",
            lambda port: PortProbe(state="free", pid=None, reason="test"),
        )

        cmd_stop()
        out = capsys.readouterr().out

        assert post_calls == ["/recorder/depth-hf/stop", "/recorder/depth-l2-raw/stop"]
        assert "hfrecorder no estaba activo" in out.lower()
        assert "l2rawrecorder detenido" in out.lower()

    def test_cmd_stop_treats_l2_not_initialized_as_not_active(self, monkeypatch, capsys):
        """L2 lazy/manual-start: /stop returning 503 (never instantiated) is reported
        as 'not active', not as a failure — mirrors the HF 404/409 handling."""
        from scripts.supervisor import cmd_stop

        def fake_post(path, timeout=35):
            if path == "/recorder/depth-hf/stop":
                return 200, {"status": "stopped", "session_snapshots": 0}
            return 503, {"detail": "DepthL2RawRecorder no inicializado"}

        wait_l2_calls: list[bool] = []

        monkeypatch.setattr("scripts.supervisor._load_state", lambda: self._base_state())
        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, 22222))
        monkeypatch.setattr("scripts.supervisor._should_query_trusted_backend", lambda trusted, occupant: True)
        monkeypatch.setattr("scripts.supervisor._trusted_post", fake_post)
        monkeypatch.setattr("scripts.supervisor._wait_for_recorder_stopped", lambda state, max_wait_s=30: True)
        monkeypatch.setattr(
            "scripts.supervisor._wait_for_l2_raw_recorder_stopped",
            lambda state, max_wait_s=30: wait_l2_calls.append(True) or True,
        )
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: pid in {11111, 22222, 33333})
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_frontend", lambda pid, supervisor_pid=None: True)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_supervisor", lambda pid: True)
        # A real kill removes the PID; the post-kill poll must see it dead.
        monkeypatch.setattr("scripts.supervisor._poll_pid_dead", lambda pid, max_wait_s=5.0, interval_s=0.25: True)
        monkeypatch.setattr("scripts.supervisor._kill_pid", lambda pid, tree=False: None)
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._kill_all_rtb_backends", lambda exclude_pid=None: 0)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: None)
        # B1: el gate final del puerto 8000 lee _probe_port directamente.
        monkeypatch.setattr(
            "scripts.supervisor._probe_port",
            lambda port: PortProbe(state="free", pid=None, reason="test"),
        )

        cmd_stop()
        out = capsys.readouterr().out

        assert "l2rawrecorder no estaba activo/inicializado" in out.lower()
        assert wait_l2_calls == [], "must not poll status when L2 was never initialized (503)"

    def test_cmd_stop_does_not_print_success_when_l2_200_body_status_is_not_stopped(self, monkeypatch, capsys):
        """D3: HTTP 200 alone must not gate the success message — the body's own
        `status` decides. A 200 response whose body status is neither `stopped`
        nor `already_stopped` (e.g. a stale/malformed body) must not be reported
        as a clean stop, and must still fall through to the status-confirm poll."""
        from scripts.supervisor import cmd_stop

        wait_l2_calls: list[bool] = []

        def fake_post(path, timeout=35):
            if path == "/recorder/depth-hf/stop":
                return 200, {"status": "stopped", "session_snapshots": 0}
            return 200, {"status": "stop_failed", "reason": "final_flush_failed"}

        monkeypatch.setattr("scripts.supervisor._load_state", lambda: self._base_state())
        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, 22222))
        monkeypatch.setattr("scripts.supervisor._should_query_trusted_backend", lambda trusted, occupant: True)
        monkeypatch.setattr("scripts.supervisor._trusted_post", fake_post)
        monkeypatch.setattr("scripts.supervisor._wait_for_recorder_stopped", lambda state, max_wait_s=30: True)
        monkeypatch.setattr(
            "scripts.supervisor._wait_for_l2_raw_recorder_stopped",
            lambda state, max_wait_s=30: wait_l2_calls.append(True) or True,
        )
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: pid in {11111, 22222, 33333})
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_frontend", lambda pid, supervisor_pid=None: True)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_supervisor", lambda pid: True)
        # A real kill removes the PID; the post-kill poll must see it dead.
        monkeypatch.setattr("scripts.supervisor._poll_pid_dead", lambda pid, max_wait_s=5.0, interval_s=0.25: True)
        monkeypatch.setattr("scripts.supervisor._kill_pid", lambda pid, tree=False: None)
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._kill_all_rtb_backends", lambda exclude_pid=None: 0)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: None)
        # B1: el gate final del puerto 8000 lee _probe_port directamente.
        monkeypatch.setattr(
            "scripts.supervisor._probe_port",
            lambda port: PortProbe(state="free", pid=None, reason="test"),
        )

        cmd_stop()
        out = capsys.readouterr().out

        assert "l2rawrecorder detenido" not in out.lower()
        assert "status inseguro" in out.lower()
        assert wait_l2_calls == [True], "must still poll status to confirm, not trust the misleading 200"

    def test_cmd_stop_aborts_when_l2_recorder_stop_state_is_unsafe(self, monkeypatch, capsys):
        """L2 flush confirming an unsafe/dirty state must abort the destructive teardown
        exactly like the HFRecorder does — no kills should happen."""
        from scripts.supervisor import cmd_stop

        killed_pids: list[int] = []

        def fake_post(path, timeout=35):
            if path == "/recorder/depth-hf/stop":
                return 200, {"status": "stopped", "session_snapshots": 0}
            return 200, {"status": "stopped", "session_diffs": 0, "session_checkpoints": 0}

        monkeypatch.setattr("scripts.supervisor._load_state", lambda: self._base_state())
        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, 22222))
        monkeypatch.setattr("scripts.supervisor._should_query_trusted_backend", lambda trusted, occupant: True)
        monkeypatch.setattr("scripts.supervisor._trusted_post", fake_post)
        monkeypatch.setattr("scripts.supervisor._wait_for_recorder_stopped", lambda state, max_wait_s=30: True)
        monkeypatch.setattr("scripts.supervisor._wait_for_l2_raw_recorder_stopped", lambda state, max_wait_s=30: False)
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: pid in {11111, 22222, 33333})
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_frontend", lambda pid, supervisor_pid=None: True)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_supervisor", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor._kill_pid", lambda pid, tree=False: killed_pids.append(pid))
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._kill_all_rtb_backends", lambda exclude_pid=None: 0)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: None)

        cmd_stop()
        out = capsys.readouterr().out

        assert killed_pids == [], "must not kill anything when L2 flush is unsafe/unconfirmed"
        assert "l2rawrecorder quedó en estado inseguro" in out.lower()
        assert "abortando shutdown manual" in out.lower()

    def test_cmd_stop_untrusted_occupant_skips_both_recorder_flushes(self, monkeypatch, capsys):
        """The untrusted-occupant guard must gate BOTH recorders — no POST at all."""
        from scripts.supervisor import cmd_stop

        post_calls: list[str] = []

        monkeypatch.setattr("scripts.supervisor._load_state", lambda: self._base_state())
        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (False, 9999))
        monkeypatch.setattr("scripts.supervisor._should_query_trusted_backend", lambda trusted, occupant: False)
        monkeypatch.setattr(
            "scripts.supervisor._trusted_post",
            lambda path, timeout=35: post_calls.append(path) or (200, {"status": "stopped"}),
        )
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: pid in {11111, 22222, 33333})
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_frontend", lambda pid, supervisor_pid=None: True)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_supervisor", lambda pid: True)
        # A real kill removes the PID; the post-kill poll must see it dead.
        monkeypatch.setattr("scripts.supervisor._poll_pid_dead", lambda pid, max_wait_s=5.0, interval_s=0.25: True)
        monkeypatch.setattr("scripts.supervisor._kill_pid", lambda pid, tree=False: None)
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._kill_all_rtb_backends", lambda exclude_pid=None: 0)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: None)
        # B1: el gate final del puerto 8000 lee _probe_port directamente.
        monkeypatch.setattr(
            "scripts.supervisor._probe_port",
            lambda port: PortProbe(state="free", pid=None, reason="test"),
        )

        cmd_stop()
        out = capsys.readouterr().out

        assert post_calls == [], "untrusted occupant must block flush of BOTH recorders"
        assert "no se controlan procesos no confiables" in out.lower()


class TestCmdStopDoesNotKillUnflushedOrphans:
    """G9: cmd_stop() must not silently lose a sibling orphan's L2 buffer.

    When port 8000 is occupied by an untrusted (non-project) PID, the
    HFRecorder/L2RawRecorder flush is skipped entirely (nothing to POST to).
    In that case a trusted project orphan uvicorn (different session, not
    holding port 8000) was previously killed anyway by the unconditional
    `_kill_all_rtb_backends()` sweep at the end of cmd_stop — losing its
    unflushed L2 buffer. Without `--force`, that orphan must be left alive.
    """

    def _base_state(self) -> dict:
        return {
            "backend_pid": None,
            "frontend_pid": None,
            "supervisor_pid": None,
            "in_cooldown": False,
            "cooldown_until": None,
        }

    def test_untrusted_port_skips_orphan_kill_without_force(self, monkeypatch, capsys):
        from scripts.supervisor import cmd_stop

        kill_all_calls: list[int | None] = []

        monkeypatch.setattr("scripts.supervisor._load_state", lambda: self._base_state())
        # Port 8000 occupied by an untrusted (foreign) PID -> flush is skipped.
        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (False, 99999))
        monkeypatch.setattr("scripts.supervisor._should_query_trusted_backend", lambda trusted, occupant: False)
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: False)
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: None)
        # B1: el gate final del puerto 8000 lee _probe_port directamente.
        monkeypatch.setattr(
            "scripts.supervisor._probe_port",
            lambda port: PortProbe(state="free", pid=None, reason="test"),
        )
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: None)
        monkeypatch.setattr(
            "scripts.supervisor._kill_all_rtb_backends",
            lambda exclude_pid=None: kill_all_calls.append(exclude_pid) or 1,
        )
        # A trusted orphan of THIS project exists (e.g. a sibling session).
        monkeypatch.setattr(
            "scripts.supervisor._find_rtb_backend_pids",
            lambda exclude_pid=None: [55555],
        )

        cmd_stop()
        out = capsys.readouterr().out

        assert kill_all_calls == [], "orphan sweep must NOT run when the flush was skipped"
        assert "55555" in out
        assert "--force" in out

    def test_force_attempts_cooperative_orphan_stop_even_when_flush_was_skipped(self, monkeypatch, capsys):
        """CS-02b: --force no longer kills orphans — it bypasses the G9 flush
        skip only to ATTEMPT the cooperative stop of each orphan. The attempt
        is recorded and the orphan is never taskkilled."""
        from scripts.supervisor import cmd_stop

        kill_all_calls: list[int | None] = []
        coop_attempts: list[int] = []

        monkeypatch.setattr("scripts.supervisor._load_state", lambda: self._base_state())
        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (False, 99999))
        monkeypatch.setattr("scripts.supervisor._should_query_trusted_backend", lambda trusted, occupant: False)
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: pid == 55555)
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: None)
        # B1: el gate final del puerto 8000 lee _probe_port directamente.
        monkeypatch.setattr(
            "scripts.supervisor._probe_port",
            lambda port: PortProbe(state="free", pid=None, reason="test"),
        )
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: None)
        monkeypatch.setattr(
            "scripts.supervisor._kill_all_rtb_backends",
            lambda exclude_pid=None: kill_all_calls.append(exclude_pid) or 1,
        )
        monkeypatch.setattr(
            "scripts.supervisor._request_cooperative_backend_stop",
            lambda state, pid, **k: coop_attempts.append(pid) or "clean",
        )
        monkeypatch.setattr(
            "scripts.supervisor._find_rtb_backend_pids",
            lambda exclude_pid=None: [55555],
        )

        cmd_stop(force=True)
        out = capsys.readouterr().out

        assert coop_attempts == [55555], "--force must attempt the cooperative stop of the orphan"
        assert kill_all_calls == [], "--force must NEVER taskkill backend orphans (CS-02b)"
        assert "cooperativamente" in out.lower() or "cooperative" in out.lower()

    def test_trusted_port_still_sweeps_orphans_cooperatively(self, monkeypatch, capsys):
        """CS-02b: a free/trusted port 8000 still runs the orphan sweep
        unconditionally (flush WAS attempted or port was free) — but the sweep
        is now cooperative-only: attempt recorded, no taskkill, refusals listed."""
        from scripts.supervisor import cmd_stop

        kill_all_calls: list[int | None] = []
        coop_attempts: list[int] = []

        monkeypatch.setattr("scripts.supervisor._load_state", lambda: self._base_state())
        # Port free -> trusted=True, occupant=None -> _should_query_trusted_backend is False
        # (nothing to flush because nothing is listening), but this is NOT the
        # untrusted-occupant case — treat it as flush-attempted-or-moot, same
        # as historical behavior (no orphan-kill skip).
        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, None))
        monkeypatch.setattr("scripts.supervisor._should_query_trusted_backend", lambda trusted, occupant: False)
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: pid == 55555)
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: None)
        # B1: el gate final del puerto 8000 lee _probe_port directamente.
        monkeypatch.setattr(
            "scripts.supervisor._probe_port",
            lambda port: PortProbe(state="free", pid=None, reason="test"),
        )
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: None)
        monkeypatch.setattr(
            "scripts.supervisor._kill_all_rtb_backends",
            lambda exclude_pid=None: kill_all_calls.append(exclude_pid) or 0,
        )
        monkeypatch.setattr(
            "scripts.supervisor._request_cooperative_backend_stop",
            lambda state, pid, **k: coop_attempts.append(pid) or "refused",
        )
        monkeypatch.setattr(
            "scripts.supervisor._find_rtb_backend_pids",
            lambda exclude_pid=None: [55555],
        )

        cmd_stop()
        out = capsys.readouterr().out

        assert coop_attempts == [55555], "the orphan sweep must attempt the cooperative stop"
        assert kill_all_calls == [], "the orphan sweep must NEVER taskkill backends (CS-02b)"
        assert "55555" in out and "no se mata" in out, "a refused orphan is listed explicitly"


class TestOrphanSweep:
    """Stale DepthHF writer marker cleaned when holder PID is dead."""

    def test_sweep_stale_marker_function_exists(self):
        """_sweep_stale_depthhf_marker is importable."""
        from scripts.supervisor import _sweep_stale_depthhf_marker
        assert callable(_sweep_stale_depthhf_marker)

    def test_stale_marker_cleaned_when_pid_dead(self, tmp_path, monkeypatch):
        """Marker removed when holder PID is no longer alive."""
        from scripts.supervisor import _sweep_stale_depthhf_marker
        import json

        # The sweeper looks at ROOT_DIR/data/btcusdt/depth_snapshots/.writer_lock
        depth_dir = tmp_path / "data" / "btcusdt" / "depth_snapshots"
        depth_dir.mkdir(parents=True)
        marker = depth_dir / ".writer_lock"
        marker.write_text(json.dumps({
            "pid": 99999,
            "started_at": "2026-01-01T00:00:00",
        }))

        monkeypatch.setattr("scripts.supervisor.ROOT_DIR", tmp_path)
        monkeypatch.setattr(
            "scripts.supervisor._pid_liveness", lambda pid: False,
        )

        cleaned = _sweep_stale_depthhf_marker({})
        assert cleaned == 1
        assert not marker.exists(), "Stale marker must be removed"

    def test_marker_preserved_when_pid_alive(self, tmp_path, monkeypatch):
        """Marker kept intact when holder PID is still running."""
        from scripts.supervisor import _sweep_stale_depthhf_marker
        import json

        depth_dir = tmp_path / "data" / "btcusdt" / "depth_snapshots"
        depth_dir.mkdir(parents=True)
        marker = depth_dir / ".writer_lock"
        marker.write_text(json.dumps({
            "pid": 12345,
            "started_at": "2026-01-01T00:00:00",
        }))

        monkeypatch.setattr("scripts.supervisor.ROOT_DIR", tmp_path)
        monkeypatch.setattr(
            "scripts.supervisor._pid_liveness", lambda pid: True if pid == 12345 else False,
        )

        cleaned = _sweep_stale_depthhf_marker({})
        assert cleaned == 0
        assert marker.exists(), "Active marker must be preserved"

    def test_corrupt_marker_cleaned(self, tmp_path, monkeypatch):
        """Stale corrupt marker file is removed during sweep."""
        from scripts.supervisor import _sweep_stale_depthhf_marker

        depth_dir = tmp_path / "data" / "btcusdt" / "depth_snapshots"
        depth_dir.mkdir(parents=True)
        marker = depth_dir / ".writer_lock"
        marker.write_text("not valid json {{{")

        monkeypatch.setattr("scripts.supervisor.ROOT_DIR", tmp_path)
        monkeypatch.setattr("scripts.supervisor.time.time", lambda: marker.stat().st_mtime + 10.0)

        cleaned = _sweep_stale_depthhf_marker({})
        assert cleaned == 1
        assert not marker.exists(), "Corrupt marker must be removed"

    def test_fresh_partial_marker_is_preserved(self, tmp_path, monkeypatch):
        """Fresh partial markers must not be deleted while a writer may still be creating them."""
        from scripts.supervisor import _sweep_stale_depthhf_marker

        depth_dir = tmp_path / "data" / "btcusdt" / "depth_snapshots"
        depth_dir.mkdir(parents=True)
        marker = depth_dir / ".writer_lock"
        marker.write_text("", encoding="utf-8")

        monkeypatch.setattr("scripts.supervisor.ROOT_DIR", tmp_path)
        monkeypatch.setattr("scripts.supervisor.time.time", lambda: marker.stat().st_mtime + 1.0)

        cleaned = _sweep_stale_depthhf_marker({})
        assert cleaned == 0
        assert marker.exists(), "Fresh partial marker must be preserved"

    def test_fresh_non_dict_marker_is_preserved(self, tmp_path, monkeypatch):
        """Fresh valid-JSON but non-dict marker metadata must be grace-windowed."""
        from scripts.supervisor import _sweep_stale_depthhf_marker

        depth_dir = tmp_path / "data" / "btcusdt" / "depth_snapshots"
        depth_dir.mkdir(parents=True)
        marker = depth_dir / ".writer_lock"
        marker.write_text('["not", "metadata"]', encoding="utf-8")

        monkeypatch.setattr("scripts.supervisor.ROOT_DIR", tmp_path)
        monkeypatch.setattr("scripts.supervisor.time.time", lambda: marker.stat().st_mtime + 1.0)

        cleaned = _sweep_stale_depthhf_marker({})
        assert cleaned == 0
        assert marker.exists(), "Fresh non-dict marker must be preserved"

    def test_stale_non_int_pid_marker_is_cleaned(self, tmp_path, monkeypatch):
        """Stale malformed metadata with non-int pid must be cleaned safely."""
        from scripts.supervisor import _sweep_stale_depthhf_marker
        import json

        depth_dir = tmp_path / "data" / "btcusdt" / "depth_snapshots"
        depth_dir.mkdir(parents=True)
        marker = depth_dir / ".writer_lock"
        marker.write_text(json.dumps({"pid": "not-an-int", "started_at": "2026-01-01T00:00:00"}))

        monkeypatch.setattr("scripts.supervisor.ROOT_DIR", tmp_path)
        monkeypatch.setattr("scripts.supervisor.time.time", lambda: marker.stat().st_mtime + 10.0)

        cleaned = _sweep_stale_depthhf_marker({})
        assert cleaned == 1
        assert not marker.exists(), "Stale non-int pid marker must be removed"

    def test_no_marker_returns_zero(self, tmp_path, monkeypatch):
        """Returns 0 when no writer marker exists."""
        from scripts.supervisor import _sweep_stale_depthhf_marker

        depth_dir = tmp_path / "data" / "btcusdt" / "depth_snapshots"
        depth_dir.mkdir(parents=True)
        monkeypatch.setattr("scripts.supervisor.ROOT_DIR", tmp_path)

        cleaned = _sweep_stale_depthhf_marker({})
        assert cleaned == 0


class TestSweepStaleL2RawMarker:
    """D4: stale L2RawRecorder writer marker escape hatch (sibling-clone zombie).

    Mirrors TestOrphanSweep (DepthHF) for depth_l2_raw/.writer_lock — same
    safe semantics: only clears when the holder PID is verifiably dead (or
    the marker is corrupt/partial past the grace window); a marker held by
    a live PID is never touched.
    """

    def test_sweep_stale_l2_raw_marker_function_exists(self):
        from scripts.supervisor import _sweep_stale_l2_raw_marker
        assert callable(_sweep_stale_l2_raw_marker)

    def test_stale_l2_marker_cleaned_when_pid_dead(self, tmp_path, monkeypatch):
        from scripts.supervisor import _sweep_stale_l2_raw_marker
        import json

        l2_dir = tmp_path / "data" / "btcusdt" / "depth_l2_raw"
        l2_dir.mkdir(parents=True)
        marker = l2_dir / ".writer_lock"
        marker.write_text(json.dumps({"pid": 99999, "started_at": "2026-01-01T00:00:00"}))

        monkeypatch.setattr("scripts.supervisor.ROOT_DIR", tmp_path)
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: False)

        cleaned = _sweep_stale_l2_raw_marker({})
        assert cleaned == 1
        assert not marker.exists(), "Stale L2 marker must be removed"

    def test_l2_marker_preserved_when_pid_alive(self, tmp_path, monkeypatch):
        from scripts.supervisor import _sweep_stale_l2_raw_marker
        import json

        l2_dir = tmp_path / "data" / "btcusdt" / "depth_l2_raw"
        l2_dir.mkdir(parents=True)
        marker = l2_dir / ".writer_lock"
        marker.write_text(json.dumps({"pid": 12345, "started_at": "2026-01-01T00:00:00"}))

        monkeypatch.setattr("scripts.supervisor.ROOT_DIR", tmp_path)
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: pid == 12345)

        cleaned = _sweep_stale_l2_raw_marker({})
        assert cleaned == 0
        assert marker.exists(), "Live-PID L2 marker must be preserved — never stomp a live holder"

    def test_no_l2_marker_returns_zero(self, tmp_path, monkeypatch):
        from scripts.supervisor import _sweep_stale_l2_raw_marker

        l2_dir = tmp_path / "data" / "btcusdt" / "depth_l2_raw"
        l2_dir.mkdir(parents=True)
        monkeypatch.setattr("scripts.supervisor.ROOT_DIR", tmp_path)

        assert _sweep_stale_l2_raw_marker({}) == 0


class TestWriterMarkerSweepFailClosed:
    """C2 (JD round 1): los sweeps que BORRAN writer markers deben ser
    fail-closed como los starts que los adquieren — solo un False confirmado
    de `_pid_liveness` habilita el unlink. `None` (tasklist glitch) NO puede
    leerse como 'muerto': el sweep corre en CADA boot del supervisor y un
    glitch transitorio borraría el marker de un writer posiblemente vivo
    (dos writers ⇒ parquet irrecuperable)."""

    def _hf_marker(self, tmp_path) -> "Path":
        import json
        depth_dir = tmp_path / "data" / "btcusdt" / "depth_snapshots"
        depth_dir.mkdir(parents=True)
        marker = depth_dir / ".writer_lock"
        marker.write_text(json.dumps({"pid": 99999, "started_at": "2026-01-01T00:00:00"}))
        return marker

    def _l2_marker(self, tmp_path) -> "Path":
        import json
        l2_dir = tmp_path / "data" / "btcusdt" / "depth_l2_raw"
        l2_dir.mkdir(parents=True)
        marker = l2_dir / ".writer_lock"
        marker.write_text(json.dumps({"pid": 99999, "started_at": "2026-01-01T00:00:00"}))
        return marker

    def test_hf_sweep_preserves_marker_when_liveness_indeterminate(self, tmp_path, monkeypatch):
        from scripts.supervisor import _sweep_stale_depthhf_marker

        marker = self._hf_marker(tmp_path)
        monkeypatch.setattr("scripts.supervisor.ROOT_DIR", tmp_path)
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: None)

        cleaned = _sweep_stale_depthhf_marker({})
        assert cleaned == 0
        assert marker.exists(), (
            "liveness indeterminada (None) NO es 'muerto' — el sweep no puede "
            "borrar el marker de un writer posiblemente vivo"
        )

    def test_l2_sweep_preserves_marker_when_liveness_indeterminate(self, tmp_path, monkeypatch):
        from scripts.supervisor import _sweep_stale_l2_raw_marker

        marker = self._l2_marker(tmp_path)
        monkeypatch.setattr("scripts.supervisor.ROOT_DIR", tmp_path)
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: None)

        cleaned = _sweep_stale_l2_raw_marker({})
        assert cleaned == 0
        assert marker.exists()

    def test_cmd_clear_l2_marker_default_refuses_when_indeterminate(self, tmp_path, monkeypatch, capsys):
        """Sin --force, liveness indeterminada preserva el marker y el CLI
        le explica al operador cómo forzar con intención explícita."""
        from scripts.supervisor import cmd_clear_l2_marker

        marker = self._l2_marker(tmp_path)
        monkeypatch.setattr("scripts.supervisor.ROOT_DIR", tmp_path)
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: None)

        cmd_clear_l2_marker()
        out = capsys.readouterr().out
        assert marker.exists()
        assert "--force" in out

    def test_cmd_clear_l2_marker_force_deletes_with_loud_warning(self, tmp_path, monkeypatch, capsys):
        """--force es el override manual deliberado: borra incondicionalmente
        pero avisa FUERTE que es destructivo."""
        from scripts.supervisor import cmd_clear_l2_marker

        marker = self._l2_marker(tmp_path)
        monkeypatch.setattr("scripts.supervisor.ROOT_DIR", tmp_path)
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: None)

        cmd_clear_l2_marker(force=True)
        out = capsys.readouterr().out
        assert not marker.exists(), "--force debe borrar el marker (override manual)"
        assert "force" in out.lower()

    # ── W3: escape hatch equivalente para el HF (antes solo existía en L2) ──

    def test_cmd_clear_hf_marker_exists(self):
        from scripts.supervisor import cmd_clear_hf_marker
        assert callable(cmd_clear_hf_marker)

    def test_cmd_clear_hf_marker_cleans_stale(self, tmp_path, monkeypatch, capsys):
        from scripts.supervisor import cmd_clear_hf_marker

        marker = self._hf_marker(tmp_path)
        monkeypatch.setattr("scripts.supervisor.ROOT_DIR", tmp_path)
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: False)

        cmd_clear_hf_marker()
        out = capsys.readouterr().out
        assert "huérfano limpiado" in out.lower()
        assert not marker.exists()

    def test_cmd_clear_hf_marker_default_refuses_when_indeterminate(self, tmp_path, monkeypatch, capsys):
        from scripts.supervisor import cmd_clear_hf_marker

        marker = self._hf_marker(tmp_path)
        monkeypatch.setattr("scripts.supervisor.ROOT_DIR", tmp_path)
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: None)

        cmd_clear_hf_marker()
        out = capsys.readouterr().out
        assert marker.exists()
        assert "--force" in out

    def test_cmd_clear_hf_marker_force_deletes(self, tmp_path, monkeypatch, capsys):
        from scripts.supervisor import cmd_clear_hf_marker

        marker = self._hf_marker(tmp_path)
        monkeypatch.setattr("scripts.supervisor.ROOT_DIR", tmp_path)
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: None)

        cmd_clear_hf_marker(force=True)
        assert not marker.exists()


class TestCmdClearL2Marker:
    """D4 CLI escape hatch: `supervisor.py clear-l2-marker`."""

    def test_cmd_clear_l2_marker_exists_and_is_registered(self):
        from scripts.supervisor import cmd_clear_l2_marker
        assert callable(cmd_clear_l2_marker)

    def test_cmd_clear_l2_marker_no_marker_present(self, tmp_path, monkeypatch, capsys):
        from scripts.supervisor import cmd_clear_l2_marker

        monkeypatch.setattr("scripts.supervisor.ROOT_DIR", tmp_path)
        (tmp_path / "data" / "btcusdt" / "depth_l2_raw").mkdir(parents=True)

        cmd_clear_l2_marker()
        out = capsys.readouterr().out
        assert "nada que limpiar" in out.lower()

    def test_cmd_clear_l2_marker_cleans_stale(self, tmp_path, monkeypatch, capsys):
        from scripts.supervisor import cmd_clear_l2_marker
        import json

        l2_dir = tmp_path / "data" / "btcusdt" / "depth_l2_raw"
        l2_dir.mkdir(parents=True)
        marker = l2_dir / ".writer_lock"
        marker.write_text(json.dumps({"pid": 88888, "started_at": "2026-01-01T00:00:00"}))

        monkeypatch.setattr("scripts.supervisor.ROOT_DIR", tmp_path)
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: False)

        cmd_clear_l2_marker()
        out = capsys.readouterr().out
        assert "huérfano limpiado" in out.lower()
        assert not marker.exists()

    def test_cmd_clear_l2_marker_refuses_live_pid(self, tmp_path, monkeypatch, capsys):
        """Never stomp a marker whose PID is verifiably alive."""
        from scripts.supervisor import cmd_clear_l2_marker
        import json

        l2_dir = tmp_path / "data" / "btcusdt" / "depth_l2_raw"
        l2_dir.mkdir(parents=True)
        marker = l2_dir / ".writer_lock"
        marker.write_text(json.dumps({"pid": 12345, "started_at": "2026-01-01T00:00:00"}))

        monkeypatch.setattr("scripts.supervisor.ROOT_DIR", tmp_path)
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: True)

        cmd_clear_l2_marker()
        out = capsys.readouterr().out
        assert "no se limpió" in out.lower()
        assert marker.exists(), "Live-PID marker must survive the CLI escape hatch"


class TestCmdStatusSurfacesL2WriterLockOccupied:
    """D4: cmd_status must surface writer_lock-occupied / stop_failed while the
    L2RawRecorder is NOT running — the operator-visible half of the escape hatch."""

    def _minimal_state(self) -> dict:
        return {
            "backend_pid": None, "frontend_pid": None, "supervisor_pid": None,
            "restart_count": 0, "last_restart": None,
            "cooldown_count": 0, "in_cooldown": False, "cooldown_until": None,
        }

    def test_cmd_status_surfaces_writer_lock_occupied_while_stopped(self, monkeypatch, capsys):
        from scripts.supervisor import cmd_status

        monkeypatch.setattr("scripts.supervisor._load_state", lambda: self._minimal_state())
        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, 1234))
        monkeypatch.setattr("scripts.supervisor._should_query_trusted_backend", lambda trusted, occupant: True)

        def fake_trusted_get(path, timeout=5, **kw):
            if path == "/recorder/depth-hf/status":
                return {"running": False}
            if path == "/recorder/depth-l2-raw/status":
                return {
                    "running": False, "writer_lock": True, "stop_failed": False,
                    "stop_failure_reason": None, "pending_diff_count": 0, "pending_checkpoint_count": 0,
                }
            return None

        monkeypatch.setattr("scripts.supervisor._trusted_get", fake_trusted_get)
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: False)
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: None)

        cmd_status()
        out = capsys.readouterr().out
        assert "writer_lock ocupado" in out.lower()
        assert "clear-l2-marker" in out.lower()

    def test_cmd_status_surfaces_stop_failed_while_stopped(self, monkeypatch, capsys):
        from scripts.supervisor import cmd_status

        monkeypatch.setattr("scripts.supervisor._load_state", lambda: self._minimal_state())
        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, 1234))
        monkeypatch.setattr("scripts.supervisor._should_query_trusted_backend", lambda trusted, occupant: True)

        def fake_trusted_get(path, timeout=5, **kw):
            if path == "/recorder/depth-hf/status":
                return {"running": False}
            if path == "/recorder/depth-l2-raw/status":
                return {
                    "running": False, "writer_lock": False, "stop_failed": True,
                    "stop_failure_reason": "final_flush_failed",
                    "pending_diff_count": 3, "pending_checkpoint_count": 1,
                }
            return None

        monkeypatch.setattr("scripts.supervisor._trusted_get", fake_trusted_get)
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: False)
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: None)

        cmd_status()
        out = capsys.readouterr().out
        assert "stop_failed" in out.lower()
        assert "final_flush_failed" in out.lower()

    def test_cmd_status_surfaces_l2_health_counters_when_nonzero(self, monkeypatch, capsys):
        """R4-2: cmd_status must surface the L2 recorder's tap_error_count /
        dropped_diff_count / dropped_checkpoint_count -- the whole point of the
        G2 observability fix is that an operator can SEE a broken tap or
        sustained drops without grepping logs."""
        from scripts.supervisor import cmd_status

        monkeypatch.setattr("scripts.supervisor._load_state", lambda: self._minimal_state())
        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, 1234))
        monkeypatch.setattr("scripts.supervisor._should_query_trusted_backend", lambda trusted, occupant: True)

        def fake_trusted_get(path, timeout=5, **kw):
            if path == "/recorder/depth-hf/status":
                return {"running": False}
            if path == "/recorder/depth-l2-raw/status":
                return {
                    "running": True, "writer_lock": True, "stop_failed": False,
                    "stop_failure_reason": None, "pending_diff_count": 0, "pending_checkpoint_count": 0,
                    "current_session_duration_minutes": 5.0, "current_session_diffs": 10,
                    "current_session_checkpoints": 2, "config": {},
                    "tap_error_count": 3, "dropped_diff_count": 42, "dropped_checkpoint_count": 0,
                    "last_tap_error": "ValueError: boom",
                }
            return None

        monkeypatch.setattr("scripts.supervisor._trusted_get", fake_trusted_get)
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: False)
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: None)

        cmd_status()
        out = capsys.readouterr().out
        assert "warn" in out.lower()
        assert "tap_errors=3" in out
        assert "dropped_diff=42" in out
        assert "boom" in out

    def test_cmd_status_omits_l2_health_warning_when_counters_zero(self, monkeypatch, capsys):
        """R4-2 negative case: healthy counters (all zero) must NOT print the
        WARN health line -- avoids noise on the common case."""
        from scripts.supervisor import cmd_status

        monkeypatch.setattr("scripts.supervisor._load_state", lambda: self._minimal_state())
        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, 1234))
        monkeypatch.setattr("scripts.supervisor._should_query_trusted_backend", lambda trusted, occupant: True)

        def fake_trusted_get(path, timeout=5, **kw):
            if path == "/recorder/depth-hf/status":
                return {"running": False}
            if path == "/recorder/depth-l2-raw/status":
                return {
                    "running": True, "writer_lock": True, "stop_failed": False,
                    "stop_failure_reason": None, "pending_diff_count": 0, "pending_checkpoint_count": 0,
                    "current_session_duration_minutes": 5.0, "current_session_diffs": 10,
                    "current_session_checkpoints": 2, "config": {},
                    "tap_error_count": 0, "dropped_diff_count": 0, "dropped_checkpoint_count": 0,
                    "last_tap_error": None,
                }
            return None

        monkeypatch.setattr("scripts.supervisor._trusted_get", fake_trusted_get)
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: False)
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: None)

        cmd_status()
        out = capsys.readouterr().out
        assert "warn salud" not in out.lower()


class TestTrustBeforeHealthQuery:
    """Port trust must be proven before any /health/hot-path query is sent."""

    def test_free_port_skips_hot_path_query(self, monkeypatch):
        from scripts.supervisor import _get_hot_path_if_trusted

        get_calls: list[str] = []

        monkeypatch.setattr("scripts.supervisor._get_backend_trust", lambda: __import__("scripts.supervisor").supervisor.BackendTrust("free", None, "port 8000 is free"))
        monkeypatch.setattr(
            "scripts.supervisor._get",
            lambda path, timeout=5: get_calls.append(path) or {"healthy": True},
        )

        trust, data = _get_hot_path_if_trusted()

        assert trust.status == "free"
        assert data is None
        assert get_calls == []

    def test_startup_untrusted_occupant_skips_hot_path_query(self, monkeypatch, caplog):
        import logging
        import scripts.supervisor as supervisor

        state = {
            "supervisor_pid": None,
            "started_at": None,
            "backend_pid": None,
            "frontend_pid": None,
            "restart_count": 0,
            "last_restart": None,
            "last_restart_reason": None,
            "restart_timestamps": [],
            "hot_path_degraded_count": 0,
            "backend_no_response_count": 0,
            "cooldown_count": 0,
            "in_cooldown": False,
            "cooldown_until": None,
            "recorder_status_timeout_count": 0,
            "recorder_not_running_count": 0,
        }
        health_calls: list[str] = []

        def forbidden_get(path, timeout=5):
            health_calls.append(path)
            return {"healthy": True}

        monkeypatch.setattr("scripts.supervisor.signal.signal", lambda *args, **kwargs: None)
        monkeypatch.setattr("scripts.supervisor._load_state", lambda: state)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda current: None)
        monkeypatch.setattr("scripts.supervisor._sweep_stale_depthhf_marker", lambda current: 0)
        monkeypatch.setattr("scripts.supervisor._find_rtb_backend_pids", lambda exclude_pid=None: [])
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: 9999 if port == 8000 else None)
        monkeypatch.setattr("scripts.supervisor._probe_port", _probe_port_from_pid_fn(lambda port: 9999 if port == 8000 else None))
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: False)
        monkeypatch.setattr("scripts.supervisor._get", forbidden_get)
        monkeypatch.setattr("scripts.supervisor._restart_backend", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not restart")))
        monkeypatch.setattr("scripts.supervisor._start_uvicorn", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not start uvicorn")))
        monkeypatch.setattr("scripts.supervisor._ensure_frontend", lambda current: setattr(supervisor, "_stop_flag", True))
        monkeypatch.setattr("scripts.supervisor._ensure_recorder", lambda current: (_ for _ in ()).throw(AssertionError("must not touch recorder")))
        monkeypatch.setattr("scripts.supervisor._graceful_shutdown", lambda current: True)
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda seconds: None)

        supervisor._stop_flag = False
        with caplog.at_level(logging.ERROR, logger="supervisor"):
            supervisor._run_supervisor_loop()

        assert health_calls == []
        assert any("untrusted_occupant" in record.getMessage() for record in caplog.records)

    def test_main_loop_untrusted_occupant_skips_hot_path_query(self, monkeypatch, caplog):
        import logging
        import scripts.supervisor as supervisor

        state = {
            "supervisor_pid": None,
            "started_at": None,
            "backend_pid": None,
            "frontend_pid": None,
            "restart_count": 0,
            "last_restart": None,
            "last_restart_reason": None,
            "restart_timestamps": [],
            "hot_path_degraded_count": 0,
            "backend_no_response_count": 0,
            "cooldown_count": 0,
            "in_cooldown": False,
            "cooldown_until": None,
            "recorder_status_timeout_count": 0,
            "recorder_not_running_count": 0,
        }
        health_calls: list[str] = []
        port_calls = {"count": 0}

        def forbidden_get(path, timeout=5):
            if path == "/health/hot-path":
                health_calls.append(path)
            return {"healthy": True}

        def fake_port_pid(port):
            if port != 8000:
                return None
            port_calls["count"] += 1
            return 1234 if port_calls["count"] <= 2 else 9999

        monkeypatch.setattr("scripts.supervisor.signal.signal", lambda *args, **kwargs: None)
        monkeypatch.setattr("scripts.supervisor._load_state", lambda: state)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda current: None)
        monkeypatch.setattr("scripts.supervisor._sweep_stale_depthhf_marker", lambda current: 0)
        monkeypatch.setattr("scripts.supervisor._find_rtb_backend_pids", lambda exclude_pid=None: [])
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", fake_port_pid)
        monkeypatch.setattr("scripts.supervisor._probe_port", _probe_port_from_pid_fn(fake_port_pid))
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: pid == 1234)
        monkeypatch.setattr("scripts.supervisor._get", forbidden_get)
        monkeypatch.setattr("scripts.supervisor._restart_backend", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not restart")))
        monkeypatch.setattr("scripts.supervisor._ensure_frontend", lambda current: None)
        monkeypatch.setattr("scripts.supervisor._ensure_recorder", lambda current: True)
        monkeypatch.setattr("scripts.supervisor._graceful_shutdown", lambda current: True)
        monkeypatch.setattr("scripts.supervisor.HEALTH_INTERVAL_S", 1)
        monkeypatch.setattr("scripts.supervisor.STATUS_LOG_INTERVAL_S", 0)
        monkeypatch.setattr("scripts.supervisor._log_periodic_status", lambda current: setattr(supervisor, "_stop_flag", True))
        monkeypatch.setattr("scripts.supervisor._stop_flag", False)
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda seconds: None)

        with caplog.at_level(logging.ERROR, logger="supervisor"):
            supervisor._run_supervisor_loop()

        assert health_calls == ["/health/hot-path"]
        assert any("untrusted_occupant" in record.getMessage() for record in caplog.records)


class TestTrustedControlPlaneRevalidation:
    """Every control-plane/status HTTP call must re-check current backend trust."""

    def test_log_periodic_status_skips_scheduler_when_trust_changes(self, monkeypatch):
        from scripts.supervisor import BackendTrust, _log_periodic_status

        trust_calls = {"count": 0}
        get_calls: list[str] = []
        info_logs: list[str] = []

        class FakeLogger:
            def info(self, msg, *args):
                info_logs.append(msg % args if args else msg)

            def warning(self, msg, *args):
                raise AssertionError(msg % args if args else msg)

            def debug(self, msg, *args):
                raise AssertionError(msg % args if args else msg)

            def error(self, msg, *args):
                raise AssertionError(msg % args if args else msg)

        def fake_trust():
            trust_calls["count"] += 1
            if trust_calls["count"] == 1:
                return BackendTrust("trusted", 12345, "project-owned uvicorn backend")
            return BackendTrust("untrusted", 99999, "port 8000 occupied by a process that is not project-owned")

        def fake_get(path, timeout=5):
            get_calls.append(path)
            if path == "/recorder/depth-hf/status":
                return {"running": True, "current_session_duration_minutes": 1, "current_session_snapshots": 2, "total_snapshots": 3, "total_size_mb": 4.5}
            return {"running": True, "avg_cycle_ms": 1.0, "max_cycle_ms": 2.0, "cycles_total": 3}

        monkeypatch.setattr(
            "scripts.supervisor._is_port_8000_trusted",
            lambda: (True, 12345),
        )
        monkeypatch.setattr("scripts.supervisor._get_backend_trust", fake_trust)
        monkeypatch.setattr("scripts.supervisor._get", fake_get)
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: False)
        monkeypatch.setattr("scripts.supervisor.logger", FakeLogger())

        _log_periodic_status({"frontend_pid": None, "restart_count": 0})

        assert get_calls == ["/recorder/depth-hf/status"]
        assert trust_calls["count"] >= 2
        assert any("Scheduler: N/A" in msg for msg in info_logs)


# ═══════════════════════════════════════════════════════════════════════════════
# Phase 4 Tests — DepthHF Single-Writer + Sidecar Visibility
# ═══════════════════════════════════════════════════════════════════════════════


class TestDepthHFWriterMarker:
    """Writer marker lifecycle: acquire on start, release on stop."""

    def test_writer_marker_path_property(self):
        """_writer_marker_path returns the correct path under depth_snapshots/."""
        from backend.recorder.depth_hf_recorder import DepthHFRecorder

        rec = DepthHFRecorder(data_dir="/tmp/test_data", symbol="btcusdt")
        marker_path = rec._writer_marker_path
        assert "depth_snapshots" in marker_path
        assert marker_path.endswith(".writer_lock")

    def test_writer_marker_created_on_start(self, tmp_path):
        """start() creates the .writer_lock marker with PID metadata."""
        import json, os, asyncio
        from backend.recorder.depth_hf_recorder import DepthHFRecorder

        depth_dir = tmp_path / "btcusdt" / "depth_snapshots"
        depth_dir.mkdir(parents=True)

        rec = DepthHFRecorder(data_dir=str(tmp_path), symbol="btcusdt")
        rec._dom_store = _FakeDOMStore()

        async def run():
            result = await rec.start()
            return result

        started = asyncio.run(run())
        assert started is True
        marker_path = rec._writer_marker_path
        assert os.path.exists(marker_path), "Writer marker must exist after start"
        meta = json.loads(open(marker_path).read())
        assert "pid" in meta
        assert meta["pid"] == os.getpid()

        # Cleanup
        asyncio.run(rec.stop())

    def test_writer_marker_released_on_stop(self, tmp_path):
        """stop() removes the .writer_lock marker."""
        import os, asyncio
        from backend.recorder.depth_hf_recorder import DepthHFRecorder

        depth_dir = tmp_path / "btcusdt" / "depth_snapshots"
        depth_dir.mkdir(parents=True)

        rec = DepthHFRecorder(data_dir=str(tmp_path), symbol="btcusdt")
        rec._dom_store = _FakeDOMStore()

        asyncio.run(rec.start())
        marker_path = rec._writer_marker_path
        assert os.path.exists(marker_path)

        asyncio.run(rec.stop())
        assert not os.path.exists(marker_path), "Writer marker must be removed on stop"

    def test_start_fails_when_marker_held_by_live_process(self, tmp_path):
        """start() returns False when marker is held by a live process (409-like)."""
        import json, os, asyncio
        from backend.recorder.depth_hf_recorder import DepthHFRecorder

        depth_dir = tmp_path / "btcusdt" / "depth_snapshots"
        depth_dir.mkdir(parents=True)

        marker_path = depth_dir / ".writer_lock"
        marker_path.write_text(json.dumps({
            "pid": os.getpid(),  # this process IS alive
        }))

        rec = DepthHFRecorder(data_dir=str(tmp_path), symbol="btcusdt")
        rec._dom_store = _FakeDOMStore()

        started = asyncio.run(rec.start())
        assert started is False, "Must reject start when marker held by live PID"


class TestDepthHFStatus:
    """DepthHF status exposes writer_lock + recovery sidecars."""

    def test_writer_lock_in_status(self, tmp_path):
        """get_status() includes writer_lock boolean."""
        import os, asyncio
        from backend.recorder.depth_hf_recorder import DepthHFRecorder

        depth_dir = tmp_path / "btcusdt" / "depth_snapshots"
        depth_dir.mkdir(parents=True)

        rec = DepthHFRecorder(data_dir=str(tmp_path), symbol="btcusdt")
        rec._dom_store = _FakeDOMStore()

        status = rec.get_status()
        assert "writer_lock" in status, "get_status must include writer_lock"
        assert isinstance(status["writer_lock"], bool)

        asyncio.run(rec.start())
        status = rec.get_status()
        assert status["writer_lock"] is True

        asyncio.run(rec.stop())
        status = rec.get_status()
        assert status["writer_lock"] is False

    def test_recovery_sidecars_in_status(self, tmp_path):
        """get_status() lists recovery sidecar files with size/rows."""
        import os, asyncio
        from backend.recorder.depth_hf_recorder import DepthHFRecorder

        depth_dir = tmp_path / "btcusdt" / "depth_snapshots"
        depth_dir.mkdir(parents=True)

        rec = DepthHFRecorder(data_dir=str(tmp_path), symbol="btcusdt")
        rec._dom_store = _FakeDOMStore()

        status = rec.get_status()
        assert "recovery_sidecars_count" in status
        assert "recovery_sidecars" in status
        assert isinstance(status["recovery_sidecars_count"], int)
        assert isinstance(status["recovery_sidecars"], list)


class TestDepthHFSidecarLogging:
    """Sidecar recovery files logged on start, never auto-merged."""

    def test_log_recovery_sidecars_function_exists(self):
        """_log_recovery_sidecars is callable."""
        from backend.recorder.depth_hf_recorder import DepthHFRecorder

        rec = DepthHFRecorder()
        assert callable(rec._log_recovery_sidecars)

    def test_sidecar_logging_in_start(self, tmp_path, caplog):
        """start() logs warning for existing recovery sidecar files."""
        import logging, os, asyncio
        from backend.recorder.depth_hf_recorder import DepthHFRecorder

        depth_dir = tmp_path / "btcusdt" / "depth_snapshots"
        depth_dir.mkdir(parents=True)

        # Create a fake sidecar file
        sidecar_path = depth_dir / "2026-01-01.recovery_1234567890.parquet"
        import pandas as pd
        df = pd.DataFrame({"timestamp": [1000, 2000]})
        df.to_parquet(sidecar_path, compression="snappy", index=False)

        rec = DepthHFRecorder(data_dir=str(tmp_path), symbol="btcusdt")
        rec._dom_store = _FakeDOMStore()

        # Patch logger
        import logging as log_mod
        hf_logger = log_mod.getLogger("backend.recorder.depth_hf_recorder")

        with caplog.at_level(logging.WARNING, logger="backend.recorder.depth_hf_recorder"):
            asyncio.run(rec.start())

        # Should log about the sidecar
        warnings = [r.message for r in caplog.records if r.levelno >= logging.WARNING]
        sidecar_msgs = [m for m in warnings if "sidecar" in m.lower() or "recovery" in m.lower()]
        assert len(sidecar_msgs) >= 1, f"Expected sidecar warning log, got: {warnings}"

        # Cleanup
        asyncio.run(rec.stop())


# ═══════════════════════════════════════════════════════════════════════════════
# Phase 3 Tests — UTC Day Windows + Parquet Validation
# ═══════════════════════════════════════════════════════════════════════════════


class TestUtcDayBoundaries:
    """UTC day-window helper returns correct ms boundaries regardless of host TZ."""

    def test_utc_day_bounds_function_exists(self):
        """_utc_day_bounds is importable from data_downloader."""
        from backend.backtest.data_downloader import DataDownloader
        assert callable(DataDownloader._utc_day_bounds)

    def test_utc_day_bounds_returns_utc_midnight_ms(self):
        """A UTC date produces start at 00:00:00.000 UTC and end at 23:59:59.999 UTC."""
        import datetime
        from backend.backtest.data_downloader import DataDownloader

        date = datetime.date(2026, 3, 15)
        start_ms, end_ms = DataDownloader._utc_day_bounds(date)

        # Verify start is midnight UTC in ms
        expected_start = int(datetime.datetime(2026, 3, 15, tzinfo=datetime.timezone.utc).timestamp() * 1000)
        assert start_ms == expected_start, (
            f"Start must be UTC midnight: {start_ms} != {expected_start}"
        )

        # Verify end is 23:59:59.999 UTC in ms
        expected_end = int(datetime.datetime(2026, 3, 15, 23, 59, 59, 999000, tzinfo=datetime.timezone.utc).timestamp() * 1000)
        assert end_ms == expected_end, (
            f"End must be UTC 23:59:59.999: {end_ms} != {expected_end}"
        )

    def test_utc_day_bounds_span_exactly_24h(self):
        """Day window spans exactly 24h minus 1ms (00:00:00.000 to 23:59:59.999)."""
        import datetime
        from backend.backtest.data_downloader import DataDownloader

        date = datetime.date(2026, 6, 1)
        start_ms, end_ms = DataDownloader._utc_day_bounds(date)

        ms_in_day = 24 * 60 * 60 * 1000
        assert end_ms - start_ms == ms_in_day - 1, (
            f"Day window must span 24h minus 1ms, got {end_ms - start_ms}ms"
        )

    def test_utc_day_bounds_cross_dst(self):
        """UTC boundaries are identical regardless of DST transitions on the host."""
        import datetime
        from backend.backtest.data_downloader import DataDownloader

        # March 9 2026 was a DST transition day in US (spring forward)
        date = datetime.date(2026, 3, 9)
        start_ms, end_ms = DataDownloader._utc_day_bounds(date)

        # Should still be exactly 24h in UTC
        ms_in_day = 24 * 60 * 60 * 1000
        assert end_ms - start_ms == ms_in_day - 1, (
            f"DST transition must not affect UTC boundaries"
        )

        # Verify start is divisible by 86400000 (exactly on a UTC day boundary)
        assert start_ms % ms_in_day == 0, (
            f"Start must be exactly on a UTC midnight boundary"
        )

    def test_utc_day_bounds_epoch_day(self):
        """Unix epoch day (1970-01-01) boundary is correct."""
        import datetime
        from backend.backtest.data_downloader import DataDownloader

        date = datetime.date(1970, 1, 1)
        start_ms, end_ms = DataDownloader._utc_day_bounds(date)

        assert start_ms == 0, f"Epoch day start must be 0, got {start_ms}"
        ms_in_day = 24 * 60 * 60 * 1000
        assert end_ms == ms_in_day - 1, f"Epoch day end must be 86399999, got {end_ms}"


class TestParquetValidityInLoader:
    """DataLoader validates parquet structural validity before treating as available."""

    def test_validate_parquet_structural_function_exists(self):
        """Parquet validation helper is importable from data_loader."""
        from backend.backtest.data_loader import DataLoader
        assert callable(DataLoader._validate_parquet_structural)

    def test_valid_parquet_passes(self, tmp_path):
        """A structurally valid parquet file passes validation."""
        import pandas as pd
        from backend.backtest.data_loader import DataLoader

        path = tmp_path / "valid.parquet"
        df = pd.DataFrame({"timestamp": [1, 2, 3]})
        df.to_parquet(path, index=False)

        assert DataLoader._validate_parquet_structural(str(path)) is True

    def test_corrupt_file_fails(self, tmp_path):
        """A corrupt/non-parquet file fails structural validation."""
        from backend.backtest.data_loader import DataLoader

        path = tmp_path / "corrupt.parquet"
        path.write_bytes(b"this is not parquet data")

        assert DataLoader._validate_parquet_structural(str(path)) is False

    def test_empty_file_fails(self, tmp_path):
        """An empty file fails structural validation."""
        from backend.backtest.data_loader import DataLoader

        path = tmp_path / "empty.parquet"
        path.write_bytes(b"")

        assert DataLoader._validate_parquet_structural(str(path)) is False

    def test_missing_file_fails(self):
        """A non-existent path fails structural validation."""
        from backend.backtest.data_loader import DataLoader

        assert DataLoader._validate_parquet_structural("/nonexistent/path.parquet") is False


class TestNoResponseBackoffExactCeiling:
    """_compute_no_response_backoff() hits the ceiling exactly at CEILING_S."""

    def test_backoff_hits_ceiling_exactly(self):
        """At sufficient counter, backoff equals CEILING_S, not just <= CEILING_S."""
        from scripts.supervisor import (
            _compute_no_response_backoff,
            NO_RESPONSE_BACKOFF_CEILING_S,
        )

        # At counter=6: 5 * 2^5 = 160 → min(160, 90) = 90 (hits ceiling)
        b6 = _compute_no_response_backoff(6)
        assert b6 == NO_RESPONSE_BACKOFF_CEILING_S, (
            f"Backoff at counter=6 must equal CEILING_S ({NO_RESPONSE_BACKOFF_CEILING_S}), got {b6}"
        )

        # At counter=100: also capped at ceiling
        b100 = _compute_no_response_backoff(100)
        assert b100 == NO_RESPONSE_BACKOFF_CEILING_S, (
            f"Backoff at counter=100 must equal CEILING_S ({NO_RESPONSE_BACKOFF_CEILING_S}), got {b100}"
        )


# ── Fake DOM store for DepthHF tests (avoids importing the real DOMProcessor) ──
class _FakeDOMStore:
    def get_indicators(self):
        return {"dom_levels": []}


# ═══════════════════════════════════════════════════════════════════════════════
# Fix E — Supervisor heartbeat ownership + reliable stop
# ═══════════════════════════════════════════════════════════════════════════════


def _fresh_iso(offset_s: float = 0.0) -> str:
    """ISO timestamp `offset_s` seconds in the PAST, matching _now_iso() format."""
    from datetime import datetime, timedelta, timezone

    return (
        datetime.now(timezone.utc) - timedelta(seconds=offset_s)
    ).isoformat(timespec="seconds")


def _run_cmd_stop_supervisor_env(
    monkeypatch,
    *,
    sup_pid: int,
    cmdline_trusted: bool,
    heartbeat_pid,
    heartbeat_at,
    force: bool = False,
    poll_dead: bool = True,
):
    """Drive cmd_stop with only the supervisor-kill path exercised.

    Returns (killed_pids, saved_states, systemexit_code_or_None).
    The real _supervisor_heartbeat_is_fresh runs against the injected heartbeat.
    """
    from scripts.supervisor import cmd_stop

    killed_pids: list[int] = []
    saved_states: list[dict] = []

    state = {
        "backend_pid": None,
        "frontend_pid": None,
        "supervisor_pid": sup_pid,
        "in_cooldown": False,
        "cooldown_until": None,
        "supervisor_heartbeat_pid": heartbeat_pid,
        "supervisor_heartbeat_at": heartbeat_at,
    }

    monkeypatch.setattr("scripts.supervisor._load_state", lambda: dict(state))
    monkeypatch.setattr("scripts.supervisor._save_state", lambda s: saved_states.append(dict(s)))
    monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, None))
    monkeypatch.setattr("scripts.supervisor._should_query_trusted_backend", lambda trusted, occupant: False)
    monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: pid == sup_pid)
    # C1: the supervisor entry gate now uses _pid_liveness (tri-state). A trusted
    # cmdline maps to ownership "ours"; an untrusted cmdline maps to "unknown"
    # (WMI silent) so the heartbeat can still vouch — the pre-C3 semantics these
    # tests were written against.
    monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: True if pid == sup_pid else False)
    monkeypatch.setattr("scripts.supervisor._is_pid_trusted_frontend", lambda pid, supervisor_pid=None: False)
    monkeypatch.setattr("scripts.supervisor._is_pid_trusted_supervisor", lambda pid: cmdline_trusted)
    monkeypatch.setattr(
        "scripts.supervisor._supervisor_pid_ownership",
        lambda pid: "ours" if cmdline_trusted else "unknown",
    )
    monkeypatch.setattr("scripts.supervisor._kill_pid", lambda pid, tree=False: killed_pids.append(pid))
    monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda s: None)
    monkeypatch.setattr("scripts.supervisor._kill_all_rtb_backends", lambda exclude_pid=None: 0)
    monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: None)
    # B1: el gate final del puerto 8000 lee _probe_port directamente.
    monkeypatch.setattr(
        "scripts.supervisor._probe_port",
        lambda port: PortProbe(state="free", pid=None, reason="test"),
    )
    monkeypatch.setattr("scripts.supervisor._poll_pid_dead", lambda pid, max_wait_s=5.0, interval_s=0.25: poll_dead)

    exit_code = None
    try:
        cmd_stop(force=force)
    except SystemExit as exc:
        exit_code = exc.code

    return killed_pids, saved_states, exit_code


class TestSupervisorHeartbeatFreshness:
    """_supervisor_heartbeat_is_fresh — positive ownership proof."""

    def test_fresh_beat_same_pid_is_fresh(self):
        from scripts.supervisor import _supervisor_heartbeat_is_fresh

        state = {"supervisor_heartbeat_pid": 4242, "supervisor_heartbeat_at": _fresh_iso(0)}
        assert _supervisor_heartbeat_is_fresh(state, 4242) is True

    def test_stale_beat_is_not_fresh(self):
        from scripts.supervisor import _supervisor_heartbeat_is_fresh

        state = {"supervisor_heartbeat_pid": 4242, "supervisor_heartbeat_at": _fresh_iso(300)}
        assert _supervisor_heartbeat_is_fresh(state, 4242) is False

    def test_pid_mismatch_is_not_fresh(self):
        from scripts.supervisor import _supervisor_heartbeat_is_fresh

        # Beat is recent but self-reports a DIFFERENT pid → not proof for 4242.
        state = {"supervisor_heartbeat_pid": 9999, "supervisor_heartbeat_at": _fresh_iso(0)}
        assert _supervisor_heartbeat_is_fresh(state, 4242) is False

    def test_none_timestamp_is_not_fresh_no_exception(self):
        from scripts.supervisor import _supervisor_heartbeat_is_fresh

        state = {"supervisor_heartbeat_pid": 4242, "supervisor_heartbeat_at": None}
        assert _supervisor_heartbeat_is_fresh(state, 4242) is False

    def test_malformed_timestamp_is_not_fresh_no_exception(self):
        from scripts.supervisor import _supervisor_heartbeat_is_fresh

        state = {"supervisor_heartbeat_pid": 4242, "supervisor_heartbeat_at": "not-a-timestamp"}
        assert _supervisor_heartbeat_is_fresh(state, 4242) is False

    def test_future_timestamp_clock_skew_is_fresh(self):
        from scripts.supervisor import _supervisor_heartbeat_is_fresh

        # A SMALL negative age (benign clock skew, within _HEARTBEAT_FUTURE_TOLERANCE_S)
        # is treated as fresh. (A far-future beat beyond tolerance is NOT fresh — see
        # test_far_future_timestamp_beyond_tolerance_is_not_fresh, C10.)
        state = {"supervisor_heartbeat_pid": 4242, "supervisor_heartbeat_at": _fresh_iso(-10)}
        assert _supervisor_heartbeat_is_fresh(state, 4242) is True


class TestCmdStopHeartbeatOwnership:
    """cmd_stop ownership chain: cmdline → heartbeat → --force → refuse."""

    def test_fresh_heartbeat_untrusted_cmdline_kills(self, monkeypatch):
        sup = 55501
        killed, saved, code = _run_cmd_stop_supervisor_env(
            monkeypatch, sup_pid=sup, cmdline_trusted=False,
            heartbeat_pid=sup, heartbeat_at=_fresh_iso(0), poll_dead=True,
        )
        assert sup in killed
        assert code is None  # confirmed dead → clean exit
        assert saved[-1]["supervisor_pid"] is None  # cleared only when dead

    def test_stale_heartbeat_untrusted_no_force_preserves_and_exits_nonzero(self, monkeypatch):
        sup = 55502
        killed, saved, code = _run_cmd_stop_supervisor_env(
            monkeypatch, sup_pid=sup, cmdline_trusted=False,
            heartbeat_pid=sup, heartbeat_at=_fresh_iso(300), force=False,
        )
        # Ownership unprovable and no --force → do NOT kill the loop.
        assert sup not in killed
        # CRITICAL: the tracked reference survives so status/start still see it.
        assert saved[-1]["supervisor_pid"] == sup
        assert saved[-1]["supervisor_heartbeat_pid"] == sup
        assert code == 1

    def test_stale_heartbeat_untrusted_with_force_kills(self, monkeypatch):
        sup = 55503
        killed, saved, code = _run_cmd_stop_supervisor_env(
            monkeypatch, sup_pid=sup, cmdline_trusted=False,
            heartbeat_pid=sup, heartbeat_at=_fresh_iso(300), force=True, poll_dead=True,
        )
        assert sup in killed
        assert code is None
        assert saved[-1]["supervisor_pid"] is None

    def test_cmdline_trusted_kills_regardless_of_stale_heartbeat(self, monkeypatch):
        sup = 55504
        killed, saved, code = _run_cmd_stop_supervisor_env(
            monkeypatch, sup_pid=sup, cmdline_trusted=True,
            heartbeat_pid=None, heartbeat_at=None, poll_dead=True,
        )
        assert sup in killed
        assert code is None
        assert saved[-1]["supervisor_pid"] is None

    def test_kill_that_fails_to_take_preserves_reference_and_exits_nonzero(self, monkeypatch):
        sup = 55505
        killed, saved, code = _run_cmd_stop_supervisor_env(
            monkeypatch, sup_pid=sup, cmdline_trusted=True,
            heartbeat_pid=sup, heartbeat_at=_fresh_iso(0), poll_dead=False,
        )
        # Kill was attempted but the loop is still alive after the poll.
        assert sup in killed
        assert saved[-1]["supervisor_pid"] == sup  # preserved because still alive
        assert code == 1

    def test_heartbeat_pid_mismatch_is_not_used_as_proof(self, monkeypatch):
        sup = 55506
        # Heartbeat is fresh but reports a foreign pid → not proof for `sup`.
        killed, saved, code = _run_cmd_stop_supervisor_env(
            monkeypatch, sup_pid=sup, cmdline_trusted=False,
            heartbeat_pid=99999, heartbeat_at=_fresh_iso(0), force=False,
        )
        assert sup not in killed
        assert saved[-1]["supervisor_pid"] == sup
        assert code == 1


# ═══════════════════════════════════════════════════════════════════════════════
# Fix F — cold-start vs steady-state backend startup budgets
# ═══════════════════════════════════════════════════════════════════════════════


class TestBackendStartupBudgets:
    """_restart_backend must use the cold-start budget on initial_startup."""

    def _patch_restart_deps(self, monkeypatch, captured):
        from types import SimpleNamespace

        from scripts.supervisor import BackendTrust

        monkeypatch.setattr(
            "scripts.supervisor._get_backend_trust",
            lambda: BackendTrust("free", None, "port 8000 is free"),
        )
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._find_rtb_backend_pids", lambda exclude_pid=None: [])
        monkeypatch.setattr("scripts.supervisor._kill_all_rtb_backends", lambda exclude_pid=None: 0)
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda seconds: None)
        monkeypatch.setattr("scripts.supervisor._start_uvicorn", lambda *a, **k: SimpleNamespace(pid=77777))
        monkeypatch.setattr("scripts.supervisor._record_restart_attempt", lambda state, reason=None: None)

        def _capture_wait(max_wait_s, backend_pid=None):
            captured.append(max_wait_s)
            return True

        monkeypatch.setattr("scripts.supervisor._wait_for_backend", _capture_wait)

    def test_initial_startup_uses_cold_start_budget(self, monkeypatch):
        from scripts.supervisor import BACKEND_COLD_START_WAIT_S, _restart_backend

        captured: list[float] = []
        self._patch_restart_deps(monkeypatch, captured)

        _restart_backend({"backend_pid": None, "last_restart_reason": None}, initial_startup=True)

        assert captured == [BACKEND_COLD_START_WAIT_S]

    def test_steady_state_restart_uses_startup_budget(self, monkeypatch):
        from scripts.supervisor import BACKEND_STARTUP_WAIT_S, _restart_backend

        captured: list[float] = []
        self._patch_restart_deps(monkeypatch, captured)

        _restart_backend({"backend_pid": None, "last_restart_reason": None}, initial_startup=False)

        assert captured == [BACKEND_STARTUP_WAIT_S]

    def test_cold_start_budget_is_larger_than_steady_state_by_default(self):
        from scripts.supervisor import BACKEND_COLD_START_WAIT_S, BACKEND_STARTUP_WAIT_S

        assert BACKEND_COLD_START_WAIT_S > BACKEND_STARTUP_WAIT_S


class TestStartupBudgetClamp:
    """A 0/absurdly-small env override must clamp to the floor, never break startup."""

    def test_zero_env_clamps_to_floor(self, monkeypatch):
        import importlib

        import scripts.supervisor as sup

        monkeypatch.setenv("BACKEND_STARTUP_WAIT_S", "0")
        monkeypatch.setenv("BACKEND_COLD_START_WAIT_S", "1")
        importlib.reload(sup)
        try:
            assert sup.BACKEND_STARTUP_WAIT_S == sup._STARTUP_WAIT_FLOOR_S
            assert sup.BACKEND_COLD_START_WAIT_S == sup._STARTUP_WAIT_FLOOR_S
        finally:
            monkeypatch.delenv("BACKEND_STARTUP_WAIT_S", raising=False)
            monkeypatch.delenv("BACKEND_COLD_START_WAIT_S", raising=False)
            importlib.reload(sup)

    def test_env_helper_floors_directly(self):
        from scripts.supervisor import _STARTUP_WAIT_FLOOR_S, _env_startup_budget

        # Default path (no env set for this name) with a below-floor default.
        assert _env_startup_budget("RTB_NONEXISTENT_BUDGET_VAR", 1) == _STARTUP_WAIT_FLOOR_S
        assert _env_startup_budget("RTB_NONEXISTENT_BUDGET_VAR", 60) == 60


# ═══════════════════════════════════════════════════════════════════════════════
# Round 2 — C1 tri-state liveness, C3/C4 ownership + disown, C5/C8/C9/C10/C12
# ═══════════════════════════════════════════════════════════════════════════════


class TestPidLivenessTriState:
    """_pid_liveness returns True/False/None; _pid_alive collapses None→False (C1)."""

    def _fake_run(self, returncode, stdout):
        from types import SimpleNamespace

        return lambda *a, **k: SimpleNamespace(returncode=returncode, stdout=stdout)

    def test_alive(self, monkeypatch):
        import scripts.supervisor as sup

        # W2: la sonda ahora pide /FO CSV y matchea el campo PID exacto —
        # el stdout fakeado refleja ese contrato (antes: substring sobre /NH).
        monkeypatch.setattr("scripts.supervisor.subprocess.run", self._fake_run(0, '"python.exe","1234","Console","1","50.000 K"\r\n'))
        assert sup._pid_liveness(1234) is True

    def test_confirmed_dead(self, monkeypatch):
        import scripts.supervisor as sup

        monkeypatch.setattr("scripts.supervisor.subprocess.run", self._fake_run(0, "INFO: No tasks are running which match the specified criteria."))
        assert sup._pid_liveness(1234) is False

    def test_unknown_when_subprocess_raises(self, monkeypatch):
        import scripts.supervisor as sup

        def _boom(*a, **k):
            raise TimeoutError("tasklist timed out")

        monkeypatch.setattr("scripts.supervisor.subprocess.run", _boom)
        assert sup._pid_liveness(1234) is None

    def test_unknown_when_nonzero_returncode(self, monkeypatch):
        import scripts.supervisor as sup

        monkeypatch.setattr("scripts.supervisor.subprocess.run", self._fake_run(1, ""))
        assert sup._pid_liveness(1234) is None

    def test_pid_alive_collapses_unknown_to_false(self, monkeypatch):
        """Back-compat lock: _pid_alive must still return False for an
        indeterminate liveness (None), exactly as before _pid_liveness existed."""
        import scripts.supervisor as sup

        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: None)
        assert sup._pid_alive(1234) is False
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: True)
        assert sup._pid_alive(1234) is True
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: False)
        assert sup._pid_alive(1234) is False


class TestPollPidDeadDirect:
    """_poll_pid_dead exercised for real — the C1 regression lock."""

    def test_returns_true_when_liveness_flips_false(self, monkeypatch):
        import scripts.supervisor as sup

        seq = [True, True, False]
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: seq.pop(0))
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: None)
        assert sup._poll_pid_dead(123, max_wait_s=5.0, interval_s=0.01) is True

    def test_returns_false_at_deadline_when_alive(self, monkeypatch):
        import scripts.supervisor as sup

        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: True)
        now = [0.0]
        monkeypatch.setattr("scripts.supervisor.time.time", lambda: now[0])
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: now.__setitem__(0, now[0] + 1.0))
        assert sup._poll_pid_dead(123, max_wait_s=2.0, interval_s=1.0) is False

    def test_returns_false_when_liveness_unknown_at_deadline(self, monkeypatch):
        """C1 regression lock: an indeterminate probe (None) is NOT confirmed
        dead — a transient tasklist glitch must never read as a successful kill."""
        import scripts.supervisor as sup

        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: None)
        now = [0.0]
        monkeypatch.setattr("scripts.supervisor.time.time", lambda: now[0])
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: now.__setitem__(0, now[0] + 1.0))
        assert sup._poll_pid_dead(123, max_wait_s=2.0, interval_s=1.0) is False


class TestSupervisorPidOwnershipTriState:
    """_supervisor_pid_ownership: ours / foreign / unknown (C3)."""

    def test_ours_when_cmdline_matches_repo_script(self, monkeypatch):
        from scripts.supervisor import ROOT_DIR, _supervisor_pid_ownership

        monkeypatch.setattr(
            "scripts.supervisor._get_process_info",
            lambda pid: {
                "ProcessId": pid,
                "ParentProcessId": 1,
                "CommandLine": f'python "{ROOT_DIR / "scripts" / "supervisor.py"}" start',
                "ExecutablePath": r"C:\Python314\python.exe",
            },
        )
        assert _supervisor_pid_ownership(4242) == "ours"

    def test_foreign_when_cmdline_is_sibling_clone(self, monkeypatch):
        from scripts.supervisor import _supervisor_pid_ownership

        monkeypatch.setattr(
            "scripts.supervisor._get_process_info",
            lambda pid: {
                "ProcessId": pid,
                "ParentProcessId": 1,
                "CommandLine": r'C:\Python314\python.exe "C:\Users\ramir\Desktop\RTB-Flow-v1.0-clone\scripts\supervisor.py" start',
                "ExecutablePath": r"C:\Python314\python.exe",
            },
        )
        assert _supervisor_pid_ownership(4242) == "foreign"

    def test_unknown_when_process_info_unavailable(self, monkeypatch):
        from scripts.supervisor import _supervisor_pid_ownership

        monkeypatch.setattr("scripts.supervisor._get_process_info", lambda pid: None)
        assert _supervisor_pid_ownership(4242) == "unknown"


def _run_cmd_stop_ownership(
    monkeypatch,
    *,
    sup_pid,
    ownership,
    heartbeat_at,
    heartbeat_pid=None,
    force=False,
    poll_dead=True,
    liveness=True,
):
    """Drive cmd_stop's supervisor-kill path with an explicit ownership verdict.

    Returns (killed_pids, saved_states, systemexit_code_or_None). The real
    _supervisor_heartbeat_is_fresh / _supervisor_heartbeat_beyond_disown run
    against the injected heartbeat."""
    from scripts.supervisor import cmd_stop

    killed_pids: list[int] = []
    saved_states: list[dict] = []

    state = {
        "backend_pid": None,
        "frontend_pid": None,
        "supervisor_pid": sup_pid,
        "in_cooldown": False,
        "cooldown_until": None,
        "supervisor_heartbeat_pid": sup_pid if heartbeat_pid is None else heartbeat_pid,
        "supervisor_heartbeat_at": heartbeat_at,
    }

    monkeypatch.setattr("scripts.supervisor._load_state", lambda: dict(state))
    monkeypatch.setattr("scripts.supervisor._save_state", lambda s: saved_states.append(dict(s)))
    monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, None))
    monkeypatch.setattr("scripts.supervisor._should_query_trusted_backend", lambda trusted, occupant: False)
    monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: pid == sup_pid)
    monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: (liveness if pid == sup_pid else False))
    monkeypatch.setattr("scripts.supervisor._is_pid_trusted_frontend", lambda pid, supervisor_pid=None: False)
    monkeypatch.setattr("scripts.supervisor._supervisor_pid_ownership", lambda pid: ownership)
    monkeypatch.setattr("scripts.supervisor._kill_pid", lambda pid, tree=False: killed_pids.append(pid))
    monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda s: None)
    monkeypatch.setattr("scripts.supervisor._kill_all_rtb_backends", lambda exclude_pid=None: 0)
    monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: None)
    # B1: el gate final del puerto 8000 lee _probe_port directamente.
    monkeypatch.setattr(
        "scripts.supervisor._probe_port",
        lambda port: PortProbe(state="free", pid=None, reason="test"),
    )
    monkeypatch.setattr("scripts.supervisor._poll_pid_dead", lambda pid, max_wait_s=5.0, interval_s=0.25: poll_dead)

    exit_code = None
    try:
        cmd_stop(force=force)
    except SystemExit as exc:
        exit_code = exc.code
    return killed_pids, saved_states, exit_code


class TestCmdStopKillChainTriState:
    """cmd_stop kill chain: ours/unknown+fresh→kill; refuse; disown; force (C3/C4)."""

    def test_liveness_none_at_entry_gate_preserves_and_exits_nonzero(self, monkeypatch):
        """C1: an indeterminate entry-gate liveness must NOT clear the reference
        nor kill — treat as possibly alive, preserve, exit non-zero."""
        sup = 60001
        killed, saved, code = _run_cmd_stop_ownership(
            monkeypatch, sup_pid=sup, ownership="ours",
            heartbeat_at=_fresh_iso(0), liveness=None,
        )
        assert sup not in killed
        assert saved[-1]["supervisor_pid"] == sup   # preserved
        assert code == 1

    def test_ours_kills(self, monkeypatch):
        sup = 60002
        killed, saved, code = _run_cmd_stop_ownership(
            monkeypatch, sup_pid=sup, ownership="ours",
            heartbeat_at=_fresh_iso(9999), poll_dead=True,   # stale beat irrelevant
        )
        assert sup in killed
        assert code is None
        assert saved[-1]["supervisor_pid"] is None

    def test_unknown_fresh_kills(self, monkeypatch):
        sup = 60003
        killed, saved, code = _run_cmd_stop_ownership(
            monkeypatch, sup_pid=sup, ownership="unknown",
            heartbeat_at=_fresh_iso(0), poll_dead=True,
        )
        assert sup in killed
        assert code is None
        assert saved[-1]["supervisor_pid"] is None

    def test_unknown_stale_refuses_and_preserves(self, monkeypatch):
        from scripts.supervisor import SUPERVISOR_LOOP_HEARTBEAT_STALE_S

        sup = 60004
        killed, saved, code = _run_cmd_stop_ownership(
            monkeypatch, sup_pid=sup, ownership="unknown",
            heartbeat_at=_fresh_iso(SUPERVISOR_LOOP_HEARTBEAT_STALE_S + 60), force=False,
        )
        assert sup not in killed
        assert saved[-1]["supervisor_pid"] == sup
        assert code == 1

    def test_foreign_fresh_refuses_no_kill(self, monkeypatch):
        """C3 regression lock: a reused PID that WMI positively identifies as
        foreign is NEVER killed on a fresh heartbeat alone (contradictory state)."""
        sup = 60005
        killed, saved, code = _run_cmd_stop_ownership(
            monkeypatch, sup_pid=sup, ownership="foreign",
            heartbeat_at=_fresh_iso(0), force=False,
        )
        assert sup not in killed
        assert saved[-1]["supervisor_pid"] == sup   # preserved, not killed
        assert code == 1

    def test_foreign_stale_beyond_disown_disowns_without_kill(self, monkeypatch):
        """C4: foreign PID + beat stale beyond the disown margin → clear the
        reference WITHOUT killing the innocent process, exit 0."""
        from scripts.supervisor import SUPERVISOR_DISOWN_STALE_S

        sup = 60006
        killed, saved, code = _run_cmd_stop_ownership(
            monkeypatch, sup_pid=sup, ownership="foreign",
            heartbeat_at=_fresh_iso(SUPERVISOR_DISOWN_STALE_S + 120), force=False,
        )
        assert sup not in killed                      # nothing killed
        assert saved[-1]["supervisor_pid"] is None    # reference CLEARED
        assert saved[-1]["supervisor_heartbeat_pid"] is None
        assert code is None                           # exit 0 — not an error

    def test_force_kills_when_ownership_unprovable(self, monkeypatch):
        from scripts.supervisor import SUPERVISOR_LOOP_HEARTBEAT_STALE_S

        sup = 60007
        killed, saved, code = _run_cmd_stop_ownership(
            monkeypatch, sup_pid=sup, ownership="unknown",
            heartbeat_at=_fresh_iso(SUPERVISOR_LOOP_HEARTBEAT_STALE_S + 60),
            force=True, poll_dead=True,
        )
        assert sup in killed
        assert code is None
        assert saved[-1]["supervisor_pid"] is None


class TestHeartbeatFreshnessEdgeCases:
    """_supervisor_heartbeat_is_fresh — C10 far-future + C12 non-int pid."""

    def test_far_future_beyond_tolerance_is_not_fresh(self):
        """C10: a beat far in the future (beyond tolerance) must NOT be fresh —
        a corrupted/clock-skewed future timestamp cannot authorise a kill forever."""
        from scripts.supervisor import _supervisor_heartbeat_is_fresh

        state = {"supervisor_heartbeat_pid": 4242, "supervisor_heartbeat_at": _fresh_iso(-3600)}
        assert _supervisor_heartbeat_is_fresh(state, 4242) is False

    def test_empty_string_timestamp_is_not_fresh(self):
        from scripts.supervisor import _supervisor_heartbeat_is_fresh

        state = {"supervisor_heartbeat_pid": 4242, "supervisor_heartbeat_at": ""}
        assert _supervisor_heartbeat_is_fresh(state, 4242) is False

    def test_non_int_tracked_pid_is_not_fresh(self):
        """C12: a non-int supervisor_heartbeat_pid from a corrupt state file must
        be treated as absent — never matched, never passed toward a kill."""
        from scripts.supervisor import _supervisor_heartbeat_is_fresh

        state = {"supervisor_heartbeat_pid": "not-an-int", "supervisor_heartbeat_at": _fresh_iso(0)}
        assert _supervisor_heartbeat_is_fresh(state, 4242) is False


class TestCmdStatusSupervisorHeartbeat:
    """cmd_status: live+fresh → Activo; live+stale → zombie warning + last beat (C5)."""

    def _base_state(self, sup_pid, heartbeat_at):
        return {
            "supervisor_pid": sup_pid,
            "started_at": "2026-07-09T00:00:00+00:00",
            "backend_pid": None,
            "frontend_pid": None,
            "restart_count": 0,
            "cooldown_count": 0,
            "in_cooldown": False,
            "supervisor_heartbeat_pid": sup_pid,
            "supervisor_heartbeat_at": heartbeat_at,
        }

    def _patch_common(self, monkeypatch, state):
        monkeypatch.setattr("scripts.supervisor._load_state", lambda: dict(state))
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: pid == state["supervisor_pid"])
        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, None))
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: None)
        monkeypatch.setattr("scripts.supervisor._trusted_get", lambda path, timeout=5: None)

    def test_live_fresh_beat_shows_activo(self, monkeypatch, capsys):
        from scripts.supervisor import cmd_status

        state = self._base_state(70001, _fresh_iso(0))
        self._patch_common(monkeypatch, state)
        cmd_status()
        out = capsys.readouterr().out
        assert "Activo" in out

    def test_live_stale_beat_shows_zombie_with_last_beat(self, monkeypatch, capsys):
        from scripts.supervisor import SUPERVISOR_LOOP_HEARTBEAT_STALE_S, cmd_status

        beat = _fresh_iso(SUPERVISOR_LOOP_HEARTBEAT_STALE_S + 120)
        state = self._base_state(70002, beat)
        self._patch_common(monkeypatch, state)
        cmd_status()
        out = capsys.readouterr().out
        assert "no late" in out.lower()
        assert "Último latido" in out
        # The stale beat's timestamp is surfaced (date part, T→space).
        assert beat.split("T")[0] in out


class TestBackendStartupBudgetDefaultsAndC9:
    """C2 default budgets + C9 cold>=steady clamp."""

    def test_default_budget_values(self):
        from scripts.supervisor import BACKEND_COLD_START_WAIT_S, BACKEND_STARTUP_WAIT_S

        assert BACKEND_STARTUP_WAIT_S == 90    # covers seeding on every restart
        assert BACKEND_COLD_START_WAIT_S == 120  # first-boot cold-cache overhead too

    def test_env_override_inverting_budgets_clamps_cold_up(self, monkeypatch):
        import importlib

        import scripts.supervisor as sup

        monkeypatch.setenv("BACKEND_STARTUP_WAIT_S", "100")
        monkeypatch.setenv("BACKEND_COLD_START_WAIT_S", "50")
        importlib.reload(sup)
        try:
            assert sup.BACKEND_STARTUP_WAIT_S == 100
            assert sup.BACKEND_COLD_START_WAIT_S == 100  # C9: clamped UP to steady
        finally:
            monkeypatch.delenv("BACKEND_STARTUP_WAIT_S", raising=False)
            monkeypatch.delenv("BACKEND_COLD_START_WAIT_S", raising=False)
            importlib.reload(sup)


class TestStartupClampWarningBuffered:
    """C8: a below-floor clamp is buffered at import and emitted via logger."""

    def test_clamp_warning_buffered_and_emitted_on_setup_logging(self, monkeypatch, caplog):
        import importlib
        import logging

        import scripts.supervisor as sup

        monkeypatch.setenv("BACKEND_STARTUP_WAIT_S", "1")  # below floor → buffered
        importlib.reload(sup)
        try:
            assert sup._STARTUP_CLAMP_WARNINGS, "clamp warning must be buffered at import"
            with caplog.at_level(logging.WARNING, logger="supervisor"):
                sup._setup_logging()
            msgs = [r.getMessage() for r in caplog.records]
            assert any("BACKEND_STARTUP_WAIT_S=1" in m for m in msgs), msgs
        finally:
            monkeypatch.delenv("BACKEND_STARTUP_WAIT_S", raising=False)
            importlib.reload(sup)


class TestBeatHelper:
    """_beat refreshes only the heartbeat keys, persists, and never raises (C5)."""

    def test_beat_with_state_touches_only_heartbeat_keys(self, monkeypatch):
        import os

        import scripts.supervisor as sup

        saved: list[dict] = []
        monkeypatch.setattr("scripts.supervisor._save_state", lambda s: saved.append(dict(s)))
        state = {"backend_pid": 999, "confirm_stop_abort_streak": 3, "restart_count": 7}
        sup._beat(state)
        assert state["supervisor_heartbeat_pid"] == os.getpid()
        assert state["supervisor_heartbeat_at"]
        assert state["backend_pid"] == 999            # untouched
        assert state["confirm_stop_abort_streak"] == 3
        assert state["restart_count"] == 7
        assert saved and saved[-1]["supervisor_heartbeat_pid"] == os.getpid()

    def test_beat_without_state_does_load_save_touching_only_heartbeat(self, monkeypatch):
        import os

        import scripts.supervisor as sup

        store = {"backend_pid": 7, "restart_count": 5}
        monkeypatch.setattr("scripts.supervisor._load_state", lambda: dict(store))
        saved: dict = {}
        monkeypatch.setattr("scripts.supervisor._save_state", lambda s: saved.update(s))
        sup._beat()
        assert saved["supervisor_heartbeat_pid"] == os.getpid()
        assert saved["supervisor_heartbeat_at"]
        assert saved["backend_pid"] == 7              # preserved
        assert saved["restart_count"] == 5

    def test_beat_never_raises(self, monkeypatch):
        import scripts.supervisor as sup

        def _boom(_s):
            raise RuntimeError("disk full")

        monkeypatch.setattr("scripts.supervisor._save_state", _boom)
        sup._beat({"x": 1})  # must not raise


class TestWaitForBackendBeatsWhilePolling:
    """C5: _wait_for_backend refreshes the heartbeat during its long poll."""

    def test_beats_during_multi_iteration_wait(self, monkeypatch):
        import scripts.supervisor as sup
        from scripts.supervisor import BackendTrust

        store: dict = {}
        monkeypatch.setattr("scripts.supervisor._load_state", lambda: dict(store))
        monkeypatch.setattr("scripts.supervisor._save_state", lambda s: store.update(s))

        calls = [0]

        def fake_get(path, timeout=5):
            calls[0] += 1
            return {"healthy": calls[0] >= 2}   # not ready on the first poll

        monkeypatch.setattr("scripts.supervisor._get", fake_get)
        monkeypatch.setattr("scripts.supervisor._get_backend_trust", lambda: BackendTrust("trusted", 123, "ok"))
        # F3: _wait_for_backend now probes _pid_liveness directly (tri-state),
        # not _pid_alive.
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: True)
        _now = [1000.0]
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: _now.__setitem__(0, _now[0] + s))
        monkeypatch.setattr("scripts.supervisor.time.time", lambda: _now[0])

        assert sup._wait_for_backend(max_wait_s=30.0, backend_pid=123) is True
        assert calls[0] >= 2                                   # polled more than once
        assert store.get("supervisor_heartbeat_at")           # C5: beat refreshed


class TestWaitForBackendLivenessTriState:
    """F3: _wait_for_backend must only abort on a DEFINITIVE liveness=False —
    an indeterminate probe (None, transient tasklist glitch) must keep polling
    instead of declaring a possibly-healthy, still-seeding uvicorn dead."""

    def test_indeterminate_liveness_keeps_polling_until_healthy(self, monkeypatch):
        import scripts.supervisor as sup
        from scripts.supervisor import BackendTrust

        monkeypatch.setattr("scripts.supervisor._load_state", lambda: {})
        monkeypatch.setattr("scripts.supervisor._save_state", lambda s: None)
        monkeypatch.setattr("scripts.supervisor._get_backend_trust", lambda: BackendTrust("trusted", 321, "ok"))

        calls = [0]

        def fake_get(path, timeout=5):
            calls[0] += 1
            return {"healthy": calls[0] >= 3}

        monkeypatch.setattr("scripts.supervisor._get", fake_get)
        # Liveness stays indeterminate (None) every poll — must NOT be treated
        # as "confirmed dead".
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: None)
        _now = [1000.0]
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: _now.__setitem__(0, _now[0] + s))
        monkeypatch.setattr("scripts.supervisor.time.time", lambda: _now[0])

        assert sup._wait_for_backend(max_wait_s=30.0, backend_pid=321) is True
        assert calls[0] >= 3

    def test_definitive_false_liveness_aborts_immediately(self, monkeypatch):
        import scripts.supervisor as sup
        from scripts.supervisor import BackendTrust

        monkeypatch.setattr("scripts.supervisor._load_state", lambda: {})
        monkeypatch.setattr("scripts.supervisor._save_state", lambda s: None)
        monkeypatch.setattr("scripts.supervisor._get_backend_trust", lambda: BackendTrust("trusted", 321, "ok"))

        get_calls: list[str] = []
        monkeypatch.setattr(
            "scripts.supervisor._get",
            lambda path, timeout=5: get_calls.append(path) or {"healthy": True},
        )
        # Liveness confirmed absent → must abort WITHOUT ever querying /health.
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: False)
        _now = [1000.0]
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: _now.__setitem__(0, _now[0] + s))
        monkeypatch.setattr("scripts.supervisor.time.time", lambda: _now[0])

        assert sup._wait_for_backend(max_wait_s=30.0, backend_pid=321) is False
        assert get_calls == []


class TestWaitForBackendBeatThrottle:
    """F5: the heartbeat inside _wait_for_backend must be throttled to at most
    once per ~10s window, not once per 2s poll tick — but always beat on the
    first iteration."""

    def test_beat_throttled_across_many_iterations(self, monkeypatch):
        import scripts.supervisor as sup
        from scripts.supervisor import BackendTrust

        beat_calls: list[float] = []
        monkeypatch.setattr("scripts.supervisor._beat", lambda state=None: beat_calls.append(_now[0]))
        monkeypatch.setattr("scripts.supervisor._get_backend_trust", lambda: BackendTrust("trusted", 321, "ok"))
        # Never healthy — forces the loop to run until the deadline, exercising
        # many 2s poll ticks over a wait long enough to cross several 10s windows.
        monkeypatch.setattr("scripts.supervisor._get", lambda path, timeout=5: {"healthy": False})
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: True)
        _now = [1000.0]
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: _now.__setitem__(0, _now[0] + s))
        monkeypatch.setattr("scripts.supervisor.time.time", lambda: _now[0])

        # 40s wait at 2s/poll = ~20 iterations; throttled to ~10s → expect ~4-5 beats.
        assert sup._wait_for_backend(max_wait_s=40.0, backend_pid=321) is False
        assert len(beat_calls) >= 1
        assert len(beat_calls) <= 6, f"expected throttled beats (~4-5), got {len(beat_calls)}"
        # First iteration must always beat.
        assert beat_calls[0] == 1000.0
        # No two beats closer than ~10s apart.
        for prev, cur in zip(beat_calls, beat_calls[1:]):
            assert cur - prev >= 10.0


class TestRestartBackendPersistsPidBeforeWait:
    """F4: backend_pid must be persisted BEFORE the long _wait_for_backend
    blocking wait, so a concurrent status/_beat round-trip never observes the
    STALE, already-killed backend_pid while a new uvicorn is actively starting."""

    def test_backend_pid_saved_before_wait_for_backend_runs(self, monkeypatch):
        from types import SimpleNamespace

        from scripts.supervisor import BackendTrust, _restart_backend

        saved_states: list[dict] = []
        observed_pid_at_wait_entry: list[object] = []

        monkeypatch.setattr(
            "scripts.supervisor._get_backend_trust",
            lambda: BackendTrust("free", None, "port 8000 is free"),
        )
        monkeypatch.setattr(
            "scripts.supervisor.confirm_stop",
            lambda state, max_wait_s=15.0: (_ for _ in ()).throw(AssertionError("must be skipped")),
        )
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: saved_states.append(dict(state)))
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._find_rtb_backend_pids", lambda exclude_pid=None: [])
        monkeypatch.setattr("scripts.supervisor._kill_all_rtb_backends", lambda exclude_pid=None: 0)
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda seconds: None)
        monkeypatch.setattr(
            "scripts.supervisor._start_uvicorn",
            lambda *a, **k: SimpleNamespace(pid=99887),
        )

        def fake_wait(max_wait_s, backend_pid=None):
            # At the moment _wait_for_backend is entered, the LAST persisted
            # state must already carry the NEW backend_pid, not None/stale.
            observed_pid_at_wait_entry.append(saved_states[-1]["backend_pid"])
            return True

        monkeypatch.setattr("scripts.supervisor._wait_for_backend", fake_wait)
        monkeypatch.setattr("scripts.supervisor._record_restart_attempt", lambda state, reason=None: None)

        state = {"backend_pid": None, "last_restart_reason": None}
        result = _restart_backend(state, reason="dead")

        assert result is True
        assert observed_pid_at_wait_entry == [99887]
        assert saved_states[-1]["backend_pid"] == 99887


class TestSupervisorPidOwnershipNullCommandLine:
    """F2: a present-but-unreadable CommandLine (None/blank) must map to
    'unknown', never 'foreign' — WMI could not READ the cmdline, which is not
    a positive foreign identification."""

    def test_none_commandline_is_unknown(self, monkeypatch):
        from scripts.supervisor import _supervisor_pid_ownership

        monkeypatch.setattr(
            "scripts.supervisor._get_process_info",
            lambda pid: {"ProcessId": pid, "ParentProcessId": 1, "CommandLine": None, "ExecutablePath": None},
        )
        assert _supervisor_pid_ownership(4242) == "unknown"

    def test_blank_commandline_is_unknown(self, monkeypatch):
        from scripts.supervisor import _supervisor_pid_ownership

        monkeypatch.setattr(
            "scripts.supervisor._get_process_info",
            lambda pid: {"ProcessId": pid, "ParentProcessId": 1, "CommandLine": "   ", "ExecutablePath": None},
        )
        assert _supervisor_pid_ownership(4242) == "unknown"

    def test_nonempty_nonmatching_commandline_is_still_foreign(self, monkeypatch):
        from scripts.supervisor import _supervisor_pid_ownership

        monkeypatch.setattr(
            "scripts.supervisor._get_process_info",
            lambda pid: {
                "ProcessId": pid,
                "ParentProcessId": 1,
                "CommandLine": r"C:\Windows\System32\notepad.exe",
                "ExecutablePath": r"C:\Windows\System32\notepad.exe",
            },
        )
        assert _supervisor_pid_ownership(4242) == "foreign"

    def test_is_pid_trusted_supervisor_unchanged_for_all_three(self, monkeypatch):
        """_is_pid_trusted_supervisor delegates via == 'ours'; its behavior must
        be identical for none/blank ('unknown') and non-empty-mismatch ('foreign')."""
        from scripts.supervisor import _is_pid_trusted_supervisor

        monkeypatch.setattr(
            "scripts.supervisor._get_process_info",
            lambda pid: {"ProcessId": pid, "ParentProcessId": 1, "CommandLine": None, "ExecutablePath": None},
        )
        assert _is_pid_trusted_supervisor(4242) is False   # unknown → not trusted

        monkeypatch.setattr(
            "scripts.supervisor._get_process_info",
            lambda pid: {"ProcessId": pid, "ParentProcessId": 1, "CommandLine": "", "ExecutablePath": None},
        )
        assert _is_pid_trusted_supervisor(4242) is False   # blank → not trusted

        monkeypatch.setattr(
            "scripts.supervisor._get_process_info",
            lambda pid: {
                "ProcessId": pid,
                "ParentProcessId": 1,
                "CommandLine": r"C:\Windows\System32\notepad.exe",
                "ExecutablePath": None,
            },
        )
        assert _is_pid_trusted_supervisor(4242) is False   # foreign → not trusted


class TestCmdStopNullCommandLineNotDisowned:
    """F2 integration/regression lock: OUR OWN live loop, whose cmdline WMI
    cannot read (None), plus a heartbeat stale beyond the disown margin, must
    land in the 'unknown'+stale → REFUSE branch (reference preserved, exit 1) —
    NOT be disowned. Disowning would recreate the invisible-orphan bug for a
    live-but-wedged loop wearing the new 'unknown' dress."""

    def test_null_cmdline_stale_beat_refuses_preserves_reference(self, monkeypatch):
        from scripts.supervisor import SUPERVISOR_DISOWN_STALE_S, cmd_stop

        sup_pid = 60101
        state = {
            "backend_pid": None,
            "frontend_pid": None,
            "supervisor_pid": sup_pid,
            "in_cooldown": False,
            "cooldown_until": None,
            "supervisor_heartbeat_pid": sup_pid,
            "supervisor_heartbeat_at": _fresh_iso(SUPERVISOR_DISOWN_STALE_S + 120),
        }
        saved_states: list[dict] = []
        killed_pids: list[int] = []

        monkeypatch.setattr("scripts.supervisor._load_state", lambda: dict(state))
        monkeypatch.setattr("scripts.supervisor._save_state", lambda s: saved_states.append(dict(s)))
        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, None))
        monkeypatch.setattr("scripts.supervisor._should_query_trusted_backend", lambda trusted, occupant: False)
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: pid == sup_pid)
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: pid == sup_pid)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_frontend", lambda pid, supervisor_pid=None: False)
        # Deliberately do NOT mock _supervisor_pid_ownership — let the real
        # implementation run against a WMI info dict with an unreadable cmdline.
        monkeypatch.setattr(
            "scripts.supervisor._get_process_info",
            lambda pid: {"ProcessId": pid, "ParentProcessId": 1, "CommandLine": None, "ExecutablePath": None},
        )
        monkeypatch.setattr("scripts.supervisor._kill_pid", lambda pid, tree=False: killed_pids.append(pid))
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda s: None)
        monkeypatch.setattr("scripts.supervisor._kill_all_rtb_backends", lambda exclude_pid=None: 0)
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: None)
        # B1: el gate final del puerto 8000 lee _probe_port directamente.
        monkeypatch.setattr(
            "scripts.supervisor._probe_port",
            lambda port: PortProbe(state="free", pid=None, reason="test"),
        )
        monkeypatch.setattr("scripts.supervisor._poll_pid_dead", lambda pid, max_wait_s=5.0, interval_s=0.25: True)

        exit_code = None
        try:
            cmd_stop(force=False)
        except SystemExit as exc:
            exit_code = exc.code

        assert sup_pid not in killed_pids
        assert saved_states[-1]["supervisor_pid"] == sup_pid   # reference PRESERVED
        assert exit_code == 1


class TestCmdStartLivenessGate:
    """F1: cmd_start's duplicate-instance guard must be fail-closed on the
    tracked supervisor PID's tri-state liveness. Only a CONFIRMED-absent PID
    (liveness=False) may proceed; both True and None (indeterminate) refuse."""

    def test_daemon_refuses_to_spawn_on_indeterminate_liveness(self, monkeypatch):
        from scripts.supervisor import cmd_start

        popen_calls: list[object] = []
        monkeypatch.setattr("scripts.supervisor._load_state", lambda: {"supervisor_pid": 70101})
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: None)
        monkeypatch.setattr(
            "scripts.supervisor.subprocess.Popen",
            lambda *a, **kw: popen_calls.append((a, kw)) or (_ for _ in ()).throw(
                AssertionError("must not spawn a second supervisor on indeterminate liveness")
            ),
        )

        exit_code = None
        try:
            cmd_start(daemon=True)
        except SystemExit as exc:
            exit_code = exc.code
        assert exit_code is not None and exit_code != 0
        assert popen_calls == []

    def test_daemon_refuses_to_spawn_on_confirmed_alive(self, monkeypatch):
        from scripts.supervisor import cmd_start

        popen_calls: list[object] = []
        monkeypatch.setattr("scripts.supervisor._load_state", lambda: {"supervisor_pid": 70102})
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: True)
        monkeypatch.setattr(
            "scripts.supervisor.subprocess.Popen",
            lambda *a, **kw: popen_calls.append((a, kw)) or (_ for _ in ()).throw(
                AssertionError("must not spawn a second supervisor when tracked pid is confirmed alive")
            ),
        )

        exit_code = None
        try:
            cmd_start(daemon=True)
        except SystemExit as exc:
            exit_code = exc.code
        assert exit_code is not None and exit_code != 0
        assert popen_calls == []

    def test_daemon_proceeds_on_confirmed_absent(self, monkeypatch, tmp_path):
        from types import SimpleNamespace

        from scripts.supervisor import cmd_start

        popen_calls: list[object] = []
        saved_states: list[dict] = []

        monkeypatch.setattr("scripts.supervisor._load_state", lambda: {"supervisor_pid": 70103})
        monkeypatch.setattr("scripts.supervisor._save_state", lambda s: saved_states.append(dict(s)))
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: False)
        monkeypatch.setattr(
            "scripts.supervisor._get_process_info",
            lambda pid: {"CommandLine": r"python C:\sibling-clone\scripts\supervisor.py start", "CreationDate": "2026-11-12T03:02:49Z"},
        )
        monkeypatch.setattr("scripts.supervisor.LOGS_DIR", tmp_path)
        monkeypatch.setattr(
            "scripts.supervisor.subprocess.Popen",
            lambda *a, **kw: popen_calls.append((a, kw)) or SimpleNamespace(pid=55555),
        )

        cmd_start(daemon=True)   # must NOT raise SystemExit

        assert len(popen_calls) == 1
        # The parent never enrolls the child's identity: the PID could have been
        # reused by another process (e.g. a sibling clone's supervisor) already.
        assert "supervisor_identity_pid" not in saved_states[-1]
        assert "supervisor_identity_created" not in saved_states[-1]
        assert saved_states[-1]["supervisor_pid"] == 55555

    def test_foreground_refuses_to_run_on_indeterminate_liveness(self, monkeypatch):
        from scripts.supervisor import cmd_start

        loop_calls: list[str] = []
        monkeypatch.setattr("scripts.supervisor._load_state", lambda: {"supervisor_pid": 70104})
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: None)
        monkeypatch.setattr("scripts.supervisor.os.getpid", lambda: 999999)  # != tracked pid
        monkeypatch.setattr(
            "scripts.supervisor._run_supervisor_loop",
            lambda: loop_calls.append("ran") or (_ for _ in ()).throw(
                AssertionError("must not run the loop on indeterminate liveness")
            ),
        )
        monkeypatch.setattr("scripts.supervisor._setup_logging", lambda: None)

        exit_code = None
        try:
            cmd_start(daemon=False)
        except SystemExit as exc:
            exit_code = exc.code
        assert exit_code is not None and exit_code != 0
        assert loop_calls == []

    def test_foreground_proceeds_on_confirmed_absent(self, monkeypatch):
        from scripts.supervisor import cmd_start

        loop_calls: list[str] = []
        monkeypatch.setattr("scripts.supervisor._load_state", lambda: {"supervisor_pid": 70105})
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: False)
        monkeypatch.setattr("scripts.supervisor.os.getpid", lambda: 999999)
        monkeypatch.setattr("scripts.supervisor._setup_logging", lambda: None)
        monkeypatch.setattr("scripts.supervisor._run_supervisor_loop", lambda **kw: loop_calls.append("ran"))

        cmd_start(daemon=False)   # must NOT raise SystemExit

        assert loop_calls == ["ran"]
