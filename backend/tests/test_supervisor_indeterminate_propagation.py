"""Propagación completa del contrato tri-state de puerto 8000 (JD findings F1-F10).

El principio unificador: ``indeterminate`` = "no se puede probar la identidad
del puerto". Debe tolerarse (GETs read-only de health/recorder permitidos,
nunca acción destructiva) en TODOS los consumidores del contrato de trust,
no solo en ``_get_hot_path_if_trusted`` y el branch de restart del loop.

Cubre:
- F1: _wait_for_backend tolera indeterminate vía health GET read-only.
- F2: cmd_stop NUNCA saltea el flush en silencio con probe indeterminado.
- F3: el monitoreo de recorders NO se pausa durante indeterminate-healthy.
- F5: el sweep de huérfanos salteado al arranque se auto-repara al resolverse el probe.
- F7: _log_periodic_status no contradice un healthy recién confirmado.
- F8: confirm_stop distingue indeterminate de untrusted (abort reason propio).
- F10: el WARNING per-cycle del streak indeterminado está rate-limited.

Mirrors the mocking style of test_supervisor_port_probe_tristate.py.

Run with:
    python -m pytest backend/tests/test_supervisor_indeterminate_propagation.py -v
"""
from __future__ import annotations

import logging


# ═══════════════════════════════════════════════════════════════════════════════
# F1 — _wait_for_backend must tolerate an indeterminate probe (netstat blackout)
# ═══════════════════════════════════════════════════════════════════════════════


class TestWaitForBackendIndeterminate:
    def _wire(self, monkeypatch, trust_status, health_response):
        import scripts.supervisor as sup
        from scripts.supervisor import BackendTrust

        monkeypatch.setattr("scripts.supervisor._beat", lambda *a, **k: None)
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: True)
        monkeypatch.setattr(
            "scripts.supervisor._get_backend_trust",
            lambda: BackendTrust(status=trust_status, pid=None, reason="x"),
        )
        monkeypatch.setattr("scripts.supervisor._get", lambda path, timeout=5: health_response)
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: None)
        return sup

    def test_indeterminate_probe_with_healthy_200_succeeds(self, monkeypatch):
        """Netstat blackout + fresh backend answering healthy 200 → the wait
        SUCCEEDS (must not time out and let the caller proc.kill() a healthy
        backend — the A-001 start/kill churn)."""
        sup = self._wire(monkeypatch, "indeterminate", {"healthy": True})
        assert sup._wait_for_backend(max_wait_s=4.0, backend_pid=12345) is True

    def test_indeterminate_probe_with_absent_health_keeps_failing(self, monkeypatch):
        """Indeterminate + no health answer → keep waiting until the budget
        expires (never a false success)."""
        sup = self._wire(monkeypatch, "indeterminate", None)
        assert sup._wait_for_backend(max_wait_s=0.5, backend_pid=12345) is False

    def test_indeterminate_probe_with_degraded_health_keeps_failing(self, monkeypatch):
        sup = self._wire(monkeypatch, "indeterminate", {"healthy": False})
        assert sup._wait_for_backend(max_wait_s=0.5, backend_pid=12345) is False

    def test_untrusted_still_never_polls_health(self, monkeypatch):
        """The tolerance is for indeterminate ONLY — an untrusted occupant
        still gets zero HTTP polls."""
        import scripts.supervisor as sup
        from scripts.supervisor import BackendTrust

        get_calls: list[str] = []

        monkeypatch.setattr("scripts.supervisor._beat", lambda *a, **k: None)
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: True)
        monkeypatch.setattr(
            "scripts.supervisor._get_backend_trust",
            lambda: BackendTrust(status="untrusted", pid=999, reason="x"),
        )
        monkeypatch.setattr(
            "scripts.supervisor._get",
            lambda path, timeout=5: get_calls.append(path) or {"healthy": True},
        )
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: None)

        assert sup._wait_for_backend(max_wait_s=0.5, backend_pid=12345) is False
        assert get_calls == []


# ═══════════════════════════════════════════════════════════════════════════════
# Primitives — _trusted_get / _trusted_post indeterminate tolerance (opt-in)
# ═══════════════════════════════════════════════════════════════════════════════


class TestTrustedCallIndeterminateTolerance:
    def _wire_indeterminate(self, monkeypatch):
        from scripts.supervisor import BackendTrust

        monkeypatch.setattr(
            "scripts.supervisor._get_backend_trust",
            lambda: BackendTrust(status="indeterminate", pid=None, reason="x"),
        )

    def test_trusted_get_default_still_skips_on_indeterminate(self, monkeypatch):
        import scripts.supervisor as sup

        self._wire_indeterminate(monkeypatch)
        monkeypatch.setattr("scripts.supervisor._get", lambda path, timeout=5: {"running": True})
        assert sup._trusted_get("/recorder/depth-hf/status") is None

    def test_trusted_get_allow_flag_performs_readonly_get(self, monkeypatch):
        import scripts.supervisor as sup

        self._wire_indeterminate(monkeypatch)
        monkeypatch.setattr("scripts.supervisor._get", lambda path, timeout=5: {"running": True})
        data = sup._trusted_get(
            "/recorder/depth-hf/status", allow_indeterminate_healthy=True
        )
        assert data == {"running": True}

    def test_trusted_post_allow_flag_requires_health_confirmation(self, monkeypatch):
        """The mutating POST is only tolerated when a read-only health GET
        confirms OUR reachable healthy backend on loopback — proven by the
        instance token this supervisor injected at launch, not by a bare
        healthy-200 (see TestSiblingInstanceIdentityGate)."""
        import scripts.supervisor as sup

        self._wire_indeterminate(monkeypatch)
        posted: list[str] = []
        monkeypatch.setattr(
            "scripts.supervisor._load_state",
            lambda: {"backend_instance_token": "tok-ours"},
        )
        monkeypatch.setattr(
            "scripts.supervisor._get",
            lambda path, timeout=5: (
                {"healthy": True, "instance_token": "tok-ours"}
                if path == "/health/hot-path"
                else None
            ),
        )
        monkeypatch.setattr(
            "scripts.supervisor._post",
            lambda path, timeout=15.0: posted.append(path) or (200, {"status": "stopped"}),
        )
        code, _body = sup._trusted_post(
            "/recorder/depth-hf/stop", allow_indeterminate_healthy=True
        )
        assert code == 200
        assert posted == ["/recorder/depth-hf/stop"]

    def test_trusted_post_allow_flag_skips_when_health_absent(self, monkeypatch):
        import scripts.supervisor as sup
        from scripts.supervisor import POST_SKIPPED_UNTRUSTED

        self._wire_indeterminate(monkeypatch)
        posted: list[str] = []
        monkeypatch.setattr("scripts.supervisor._get", lambda path, timeout=5: None)
        monkeypatch.setattr(
            "scripts.supervisor._post",
            lambda path, timeout=15.0: posted.append(path) or (200, {}),
        )
        code, _body = sup._trusted_post(
            "/recorder/depth-hf/stop", allow_indeterminate_healthy=True
        )
        assert code == POST_SKIPPED_UNTRUSTED
        assert posted == []


# ═══════════════════════════════════════════════════════════════════════════════
# F2 — cmd_stop must never silently skip the recorder flush on indeterminate
# ═══════════════════════════════════════════════════════════════════════════════


class TestCmdStopIndeterminate:
    def _wire_cmd_stop(self, monkeypatch, *, health_healthy: bool):
        import scripts.supervisor as sup

        flush_posts: list[str] = []
        kills: list[int] = []
        # El escenario "our backend answers" incluye el token de instancia que
        # este supervisor habría inyectado al lanzarlo (identity gate).
        state = {
            "backend_pid": 4321,
            "frontend_pid": None,
            "supervisor_pid": None,
            "backend_instance_token": "tok-ours",
        }

        monkeypatch.setattr("scripts.supervisor._print_startup_clamp_warnings", lambda: None)
        monkeypatch.setattr("scripts.supervisor._load_state", lambda: state)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda s: None)
        monkeypatch.setattr(
            "scripts.supervisor._is_port_8000_trusted", lambda: (False, None)
        )
        monkeypatch.setattr(
            "scripts.supervisor._get",
            lambda path, timeout=5: (
                {"healthy": health_healthy, "instance_token": "tok-ours"}
                if path == "/health/hot-path"
                else None
            ),
        )
        monkeypatch.setattr(
            "scripts.supervisor._trusted_post",
            lambda path, timeout=15.0, **kw: flush_posts.append(path)
            or (200, {"status": "stopped", "session_snapshots": 1}),
        )
        monkeypatch.setattr(
            "scripts.supervisor._wait_for_recorder_stopped",
            lambda s, max_wait_s=30, **kw: True,
        )
        monkeypatch.setattr(
            "scripts.supervisor._wait_for_l2_raw_recorder_stopped",
            lambda s, max_wait_s=30, **kw: True,
        )
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: pid == 4321)
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: False)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: True)
        monkeypatch.setattr(
            "scripts.supervisor._kill_pid",
            lambda pid, tree=False: kills.append(pid),
        )
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda s: None)
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: None)
        monkeypatch.setattr("scripts.supervisor._kill_all_rtb_backends", lambda exclude_pid=None: 0)
        monkeypatch.setattr("scripts.supervisor._sweep_stale_depthhf_marker", lambda s: 0)
        # B1: el gate final del puerto 8000 lee _probe_port directamente.
        from scripts.supervisor import PortProbe

        monkeypatch.setattr(
            "scripts.supervisor._probe_port",
            lambda port: PortProbe(state="free", pid=None, reason="test"),
        )
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: None)
        return sup, flush_posts, kills

    def test_indeterminate_healthy_flushes_before_kill(self, monkeypatch, capsys):
        """Indeterminate probe + backend answering healthy → the recorder
        flush IS attempted (B-002: buffers capture-or-lose-forever nunca se
        descartan en silencio por un blip de netstat)."""
        sup, flush_posts, kills = self._wire_cmd_stop(monkeypatch, health_healthy=True)

        sup.cmd_stop()

        assert "/recorder/depth-hf/stop" in flush_posts, "HF flush must be attempted"
        assert "/recorder/depth-l2-raw/stop" in flush_posts, "L2 flush must be attempted"

    def test_indeterminate_unreachable_logs_loudly_never_silent(self, monkeypatch, capsys):
        """Indeterminate + health unreachable → the skip is LOUD (printed),
        never silent."""
        sup, flush_posts, kills = self._wire_cmd_stop(monkeypatch, health_healthy=False)

        sup.cmd_stop()

        out = capsys.readouterr().out
        assert flush_posts == []
        assert "indeterminado" in out.lower(), out


# ═══════════════════════════════════════════════════════════════════════════════
# F3 — recorder monitoring must keep running during an indeterminate-healthy streak
# ═══════════════════════════════════════════════════════════════════════════════


class TestRecorderMonitoringDuringIndeterminateHealthy:
    def test_monitor_recorders_restarts_stopped_recorder_with_allow_flag(self, monkeypatch):
        """indeterminate + healthy + recorder reporting not-running past the
        debounce threshold → the recorder IS restarted (monitoring not paused)."""
        import scripts.supervisor as sup
        from scripts.supervisor import (
            BackendTrust,
            RECORDER_RESTART_CONSECUTIVE_FAILS,
            L2_RECORDER_RESTART_CONSECUTIVE_FAILS,
        )

        ensure_calls: list[str] = []
        state = {
            "recorder_status_timeout_count": 0,
            "recorder_not_running_count": RECORDER_RESTART_CONSECUTIVE_FAILS - 1,
            "l2_recorder_status_timeout_count": 0,
            "l2_recorder_not_running_count": L2_RECORDER_RESTART_CONSECUTIVE_FAILS - 1,
        }

        monkeypatch.setattr(
            "scripts.supervisor._get_backend_trust",
            lambda: BackendTrust(status="indeterminate", pid=None, reason="x"),
        )
        monkeypatch.setattr("scripts.supervisor._get", lambda path, timeout=5: {"running": False})
        monkeypatch.setattr("scripts.supervisor._save_state", lambda s: None)
        monkeypatch.setattr(
            "scripts.supervisor._ensure_recorder",
            lambda s, **kw: ensure_calls.append("hf") or True,
        )
        monkeypatch.setattr(
            "scripts.supervisor._ensure_l2_raw_recorder",
            lambda s, **kw: ensure_calls.append("l2") or True,
        )

        sup._monitor_recorders(state, allow_indeterminate_healthy=True)

        assert "hf" in ensure_calls, "HFRecorder must be re-ensured (monitoring not paused)"
        assert "l2" in ensure_calls, "L2RawRecorder must be re-ensured (monitoring not paused)"

    def test_ensure_recorder_allow_flag_bypasses_indeterminate_gate(self, monkeypatch):
        """_ensure_recorder with the allow flag must not early-return on an
        indeterminate probe — the read-only status GET + health-confirmed
        start POST decide."""
        import scripts.supervisor as sup
        from scripts.supervisor import BackendTrust

        status_gets: list[str] = []

        monkeypatch.setattr(
            "scripts.supervisor._is_port_8000_trusted", lambda: (False, None)
        )
        monkeypatch.setattr(
            "scripts.supervisor._get_backend_trust",
            lambda: BackendTrust(status="indeterminate", pid=None, reason="x"),
        )

        def fake_get(path, timeout=5):
            status_gets.append(path)
            return {"running": True}

        monkeypatch.setattr("scripts.supervisor._get", fake_get)
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: None)

        result = sup._ensure_recorder({}, allow_indeterminate_healthy=True)

        assert result is True
        assert "/recorder/depth-hf/status" in status_gets


# ═══════════════════════════════════════════════════════════════════════════════
# F8 — confirm_stop must distinguish indeterminate from untrusted-foreign
# ═══════════════════════════════════════════════════════════════════════════════


class TestConfirmStopIndeterminate:
    def test_indeterminate_probe_records_distinct_abort_reason(self, monkeypatch, caplog):
        import scripts.supervisor as sup

        state: dict = {}
        monkeypatch.setattr(
            "scripts.supervisor._is_port_8000_trusted", lambda: (False, None)
        )

        with caplog.at_level(logging.WARNING, logger="supervisor"):
            result = sup.confirm_stop(state)

        assert result is False
        assert state.get("confirm_stop_last_abort") == "indeterminate", (
            "an indeterminate probe must NOT be conflated with 'untrusted' — "
            "downstream _restart_backend reads this to skip the settle-wait on "
            "the false premise 'a foreign process owns the port'"
        )
        warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
        assert any("indeterminado" in m for m in warnings), warnings

    def test_untrusted_occupant_keeps_untrusted_reason(self, monkeypatch):
        import scripts.supervisor as sup

        state: dict = {}
        monkeypatch.setattr(
            "scripts.supervisor._is_port_8000_trusted", lambda: (False, 999)
        )
        assert sup.confirm_stop(state) is False
        assert state.get("confirm_stop_last_abort") == "untrusted"


# ═══════════════════════════════════════════════════════════════════════════════
# F7 — _log_periodic_status must not contradict a just-confirmed healthy cycle
# ═══════════════════════════════════════════════════════════════════════════════


class TestPeriodicStatusIndeterminateHealthy:
    def test_status_line_does_not_say_unavailable_when_cycle_was_healthy(self, monkeypatch, caplog):
        import scripts.supervisor as sup
        from scripts.supervisor import BackendTrust

        monkeypatch.setattr(
            "scripts.supervisor._is_port_8000_trusted", lambda: (False, None)
        )
        monkeypatch.setattr(
            "scripts.supervisor._get_backend_trust",
            lambda: BackendTrust(status="indeterminate", pid=None, reason="x"),
        )
        monkeypatch.setattr(
            "scripts.supervisor._get",
            lambda path, timeout=5: {
                "running": True,
                "current_session_duration_minutes": 5,
                "current_session_snapshots": 10,
                "total_snapshots": 100,
                "total_size_mb": 1.0,
            },
        )
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: False)

        with caplog.at_level(logging.INFO, logger="supervisor"):
            sup._log_periodic_status({}, indeterminate_healthy=True)

        status_lines = [
            r.getMessage() for r in caplog.records if "[STATUS]" in r.getMessage()
        ]
        assert status_lines, "a status line must still be emitted"
        # "Frontend: no disponible" es legítimo — lo prohibido es contradecir
        # al backend recién confirmado healthy con "Backend no disponible".
        assert not any("Backend no disponible" in m for m in status_lines), status_lines
        assert any("Backend sano" in m for m in status_lines), status_lines


# ═══════════════════════════════════════════════════════════════════════════════
# F5 / F10 — main-loop level: deferred orphan sweep + rate-limited streak WARNING
# (reuses the _wire_loop harness from test_supervisor_port_probe_tristate)
# ═══════════════════════════════════════════════════════════════════════════════


class TestDeferredStartupOrphanSweep:
    def test_orphan_cooperatively_attempted_once_probe_resolves_after_indeterminate_startup(self, monkeypatch, caplog):
        """CS-02b: startup indeterminate → no kill; later the probe resolves to
        untrusted-occupied → the surviving orphan IS identified and gets a
        COOPERATIVE stop attempt (never a taskkill). While the orphan survives
        (refused/timeout), the pending flag is RETAINED for retry and the
        operator gets an explicit error."""
        import logging

        import scripts.supervisor as sup
        from scripts.supervisor import PortProbe

        state = {
            "supervisor_pid": None,
            "backend_pid": None,
            "frontend_pid": None,
            "restart_count": 0,
            "restart_timestamps": [],
            "in_cooldown": False,
            "cooldown_until": None,
        }
        kill_calls: list[int] = []
        coop_attempts: list[int] = []
        post_startup = {"flag": False}

        def fake_probe(port):
            if not post_startup["flag"]:
                return PortProbe(state="indeterminate", pid=None, reason="netstat down")
            setattr(sup, "_stop_flag", True)
            return PortProbe(state="occupied", pid=9999, reason="foreign listener")

        monkeypatch.setattr("scripts.supervisor.signal.signal", lambda *a, **k: None)
        monkeypatch.setattr("scripts.supervisor._load_state", lambda: state)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda s: None)
        monkeypatch.setattr("scripts.supervisor._sweep_stale_depthhf_marker", lambda s: 0)
        monkeypatch.setattr(
            "scripts.supervisor._find_rtb_backend_pids", lambda exclude_pid=None: [5555]
        )
        monkeypatch.setattr("scripts.supervisor._probe_port", fake_probe)
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: None)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: False)
        monkeypatch.setattr(
            "scripts.supervisor._kill_pid", lambda pid, tree=False: kill_calls.append(pid)
        )
        # CS-02b: the orphan is ALIVE and gets a cooperative attempt (refused:
        # no credentials for a pre-wrapper process) — never a taskkill.
        monkeypatch.setattr(
            "scripts.supervisor._pid_alive", lambda pid: pid == 5555
        )
        monkeypatch.setattr(
            "scripts.supervisor._request_cooperative_backend_stop",
            lambda state, pid, **k: coop_attempts.append(pid) or "refused",
        )
        monkeypatch.setattr("scripts.supervisor._get", lambda path, timeout=5: None)
        monkeypatch.setattr(
            "scripts.supervisor._restart_backend",
            lambda s, initial_startup=False, reason=None: True,
        )
        monkeypatch.setattr(
            "scripts.supervisor._ensure_frontend",
            lambda s: post_startup.__setitem__("flag", True),
        )
        monkeypatch.setattr("scripts.supervisor._ensure_recorder", lambda s, **kw: True)
        monkeypatch.setattr("scripts.supervisor._ensure_l2_raw_recorder", lambda s, **kw: True)
        monkeypatch.setattr("scripts.supervisor._graceful_shutdown", lambda s: True)
        monkeypatch.setattr("scripts.supervisor.HEALTH_INTERVAL_S", 1)
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: None)

        sup._stop_flag = False
        with caplog.at_level(logging.ERROR, logger="supervisor"):
            sup._run_supervisor_loop()

        assert coop_attempts == [5555], (
            "the surviving orphan must get a cooperative stop attempt once the probe recovers"
        )
        assert kill_calls == [], (
            "CS-02b: an orphan backend is NEVER taskkilled — fail-closed cooperative only"
        )
        assert state.get("startup_orphan_sweep_pending") is True, (
            "the pending flag must be RETAINED while an orphan survives without a clean stop"
        )
        assert 9999 not in kill_calls, "the untrusted listener must never be killed"
        assert any("5555" in r.getMessage() for r in caplog.records), (
            "the unstoppable orphan must be reported explicitly to the operator"
        )


class TestSiblingInstanceIdentityGate:
    """JD r2 convergente: /health/hot-path es código genérico compartido por
    CUALQUIER clone de este repo — un 200 healthy NO prueba que el que responde
    sea NUESTRO backend. Con probe indeterminado (identidad indemostrable via
    netstat), un POST mutante solo puede dispararse cuando el token de
    instancia devuelto por el health GET coincide con el que ESTE supervisor
    inyectó al lanzar su uvicorn. Cierra también A2-002 (F6a detectaba un
    ocupante ajeno pero seguía POSTeando)."""

    OUR_TOKEN = "aaaa1111bbbb2222cccc3333dddd4444"
    SIBLING_TOKEN = "ffff9999eeee8888dddd7777cccc6666"

    def _wire(self, monkeypatch, *, state_token, response_token, healthy=True):
        import scripts.supervisor as sup
        from scripts.supervisor import BackendTrust

        posted: list[str] = []
        monkeypatch.setattr(
            "scripts.supervisor._get_backend_trust",
            lambda: BackendTrust(status="indeterminate", pid=None, reason="x"),
        )
        state = {"backend_instance_token": state_token} if state_token else {}
        monkeypatch.setattr("scripts.supervisor._load_state", lambda: state)

        health: dict = {"healthy": healthy}
        if response_token is not None:
            health["instance_token"] = response_token

        monkeypatch.setattr(
            "scripts.supervisor._get",
            lambda path, timeout=5: health if path == "/health/hot-path" else None,
        )
        monkeypatch.setattr(
            "scripts.supervisor._post",
            lambda path, timeout=15.0: posted.append(path) or (200, {"status": "stopped"}),
        )
        return sup, posted

    def test_sibling_healthy_200_with_token_mismatch_never_gets_the_post(self, monkeypatch):
        """EL test que faltaba: blackout de netstat + un sibling/clone RTB
        (mismo código, responde healthy 200) ocupando el 8000 → el POST
        mutante de control de recorder NO se emite."""
        import scripts.supervisor as sup_mod
        from scripts.supervisor import POST_SKIPPED_UNTRUSTED

        sup, posted = self._wire(
            monkeypatch,
            state_token=self.OUR_TOKEN,
            response_token=self.SIBLING_TOKEN,
        )
        code, _body = sup._trusted_post(
            "/recorder/depth-hf/stop", allow_indeterminate_healthy=True
        )
        assert code == POST_SKIPPED_UNTRUSTED
        assert posted == [], (
            "a healthy-200 answerer with a FOREIGN instance token is not our "
            "backend — the mutating POST must never be issued"
        )

    def test_matching_token_allows_the_post(self, monkeypatch):
        sup, posted = self._wire(
            monkeypatch,
            state_token=self.OUR_TOKEN,
            response_token=self.OUR_TOKEN,
        )
        code, _body = sup._trusted_post(
            "/recorder/depth-hf/stop", allow_indeterminate_healthy=True
        )
        assert code == 200
        assert posted == ["/recorder/depth-hf/stop"]

    def test_token_absent_in_response_skips_the_post(self, monkeypatch):
        """Backend viejo (pre-token) o proceso ajeno sin env var → identidad
        no demostrable → fail-closed."""
        from scripts.supervisor import POST_SKIPPED_UNTRUSTED

        sup, posted = self._wire(
            monkeypatch, state_token=self.OUR_TOKEN, response_token=None
        )
        code, _body = sup._trusted_post(
            "/recorder/depth-hf/stop", allow_indeterminate_healthy=True
        )
        assert code == POST_SKIPPED_UNTRUSTED
        assert posted == []

    def test_no_registered_token_skips_even_if_response_echoes_one(self, monkeypatch):
        """Supervisor sin token registrado (backend adoptado, no lanzado por
        él) → no hay identidad que probar → fail-closed."""
        from scripts.supervisor import POST_SKIPPED_UNTRUSTED

        sup, posted = self._wire(
            monkeypatch, state_token=None, response_token=self.SIBLING_TOKEN
        )
        code, _body = sup._trusted_post(
            "/recorder/depth-hf/stop", allow_indeterminate_healthy=True
        )
        assert code == POST_SKIPPED_UNTRUSTED
        assert posted == []

    def test_ensure_recorder_restart_post_not_issued_to_sibling(self, monkeypatch):
        """A2-002: el watchdog detecta el recorder caído (GET read-only sigue
        corriendo) pero el POST /start NO se emite contra un ocupante de
        identidad no probada — se saltea acotado hasta que netstat se recupere
        o la identidad pruebe."""
        import scripts.supervisor as sup
        from scripts.supervisor import BackendTrust

        posted: list[str] = []
        status_gets: list[str] = []

        monkeypatch.setattr(
            "scripts.supervisor._is_port_8000_trusted", lambda: (False, None)
        )
        monkeypatch.setattr(
            "scripts.supervisor._get_backend_trust",
            lambda: BackendTrust(status="indeterminate", pid=None, reason="x"),
        )
        monkeypatch.setattr(
            "scripts.supervisor._load_state",
            lambda: {"backend_instance_token": self.OUR_TOKEN},
        )

        def fake_get(path, timeout=5):
            if path == "/health/hot-path":
                return {"healthy": True, "instance_token": self.SIBLING_TOKEN}
            status_gets.append(path)
            return {"running": False}

        monkeypatch.setattr("scripts.supervisor._get", fake_get)
        monkeypatch.setattr(
            "scripts.supervisor._post",
            lambda path, timeout=15.0: posted.append(path) or (200, {}),
        )
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: None)

        result = sup._ensure_recorder({}, allow_indeterminate_healthy=True)

        assert result is False
        assert "/recorder/depth-hf/status" in status_gets, (
            "read-only STATUS monitoring must keep running on indeterminate"
        )
        assert posted == [], "the restart POST must not reach an unproven occupant"

    def test_start_uvicorn_injects_matching_token_into_env_and_state(
        self, monkeypatch, tmp_path
    ):
        """Round-trip productor: el token que _start_uvicorn persiste en el
        state es EXACTAMENTE el que inyecta por env al uvicorn hijo — es lo
        que /health/hot-path devuelve y el gate compara."""
        from types import SimpleNamespace
        import scripts.supervisor as sup

        monkeypatch.setattr(sup, "LOGS_DIR", tmp_path)
        monkeypatch.setattr(sup, "BACKEND_LOG_PATH", tmp_path / "backend.log")
        popen_kwargs: dict = {}

        def fake_popen(*a, **k):
            popen_kwargs.update(k)
            return SimpleNamespace(pid=1234)

        monkeypatch.setattr(sup.subprocess, "Popen", fake_popen)

        state: dict = {}
        try:
            sup._start_uvicorn(reason="boot", session_restart_count=0, state=state)
        finally:
            if sup._backend_log_handle is not None:
                sup._backend_log_handle.close()
                sup._backend_log_handle = None

        token = state.get("backend_instance_token")
        assert token, "the launch must register an instance token in state"
        env = popen_kwargs.get("env")
        assert env is not None, "the child env must be provided"
        assert env.get("RTB_BACKEND_INSTANCE_TOKEN") == token

    def test_cmd_stop_sibling_takes_the_loud_no_flush_path(self, monkeypatch, capsys):
        """cmd_stop con sibling healthy-200 pero token ajeno → NO POSTea el
        flush a la instancia ajena y avisa FUERTE (nunca silencioso)."""
        import scripts.supervisor as sup

        flush_posts: list[str] = []
        state = {
            "backend_pid": 4321,
            "frontend_pid": None,
            "supervisor_pid": None,
            "backend_instance_token": self.OUR_TOKEN,
        }

        monkeypatch.setattr("scripts.supervisor._print_startup_clamp_warnings", lambda: None)
        monkeypatch.setattr("scripts.supervisor._load_state", lambda: state)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda s: None)
        monkeypatch.setattr(
            "scripts.supervisor._is_port_8000_trusted", lambda: (False, None)
        )
        monkeypatch.setattr(
            "scripts.supervisor._get",
            lambda path, timeout=5: (
                {"healthy": True, "instance_token": self.SIBLING_TOKEN}
                if path == "/health/hot-path"
                else None
            ),
        )
        monkeypatch.setattr(
            "scripts.supervisor._trusted_post",
            lambda path, timeout=15.0, **kw: flush_posts.append(path)
            or (200, {"status": "stopped", "session_snapshots": 1}),
        )
        monkeypatch.setattr(
            "scripts.supervisor._wait_for_recorder_stopped",
            lambda s, max_wait_s=30, **kw: True,
        )
        monkeypatch.setattr(
            "scripts.supervisor._wait_for_l2_raw_recorder_stopped",
            lambda s, max_wait_s=30, **kw: True,
        )
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: pid == 4321)
        monkeypatch.setattr("scripts.supervisor._pid_liveness", lambda pid: False)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor._kill_pid", lambda pid, tree=False: None)
        monkeypatch.setattr("scripts.supervisor._safe_kill_port_8000", lambda s: None)
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: None)
        monkeypatch.setattr("scripts.supervisor._kill_all_rtb_backends", lambda exclude_pid=None: 0)
        monkeypatch.setattr("scripts.supervisor._sweep_stale_depthhf_marker", lambda s: 0)
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: None)

        sup.cmd_stop()

        out = capsys.readouterr().out
        assert flush_posts == [], (
            "cmd_stop must never POST-flush a foreign same-code instance"
        )
        assert "indeterminado" in out.lower(), out


class TestIndeterminateStreakWarningRateLimit:
    def test_streak_warning_is_bounded_not_per_cycle(self, monkeypatch, caplog):
        """12 indeterminate-healthy cycles → the 'omitiendo lifecycle' WARNING
        fires on the first cycle and then only periodically, never one-per-cycle."""
        import scripts.supervisor as sup
        from backend.tests.test_supervisor_port_probe_tristate import (
            _base_state,
            _wire_loop,
        )
        from scripts.supervisor import PortProbe

        state = _base_state()
        cycles = 12

        def probe_after_startup(port):
            return PortProbe(state="indeterminate", pid=None, reason="netstat down")

        def get_after_startup(path, timeout):
            if path == "/health/hot-path":
                return {"healthy": True}
            return {"running": True}

        _wire_loop(
            monkeypatch,
            state,
            probe_after_startup=probe_after_startup,
            get_after_startup=get_after_startup,
            max_post_startup_cycles=cycles * 10,
        )
        # _wire_loop's fake probe counts EVERY _probe_port call (several per
        # cycle now that recorder monitoring keeps running) — bound the loop by
        # cycle count instead: stop after N iterations via the beat hook.
        beat_cycles = {"n": 0}

        def fake_beat(s, now=None):
            beat_cycles["n"] += 1
            if beat_cycles["n"] > cycles:
                setattr(sup, "_stop_flag", True)

        monkeypatch.setattr("scripts.supervisor._beat_and_detect_loop_gap", fake_beat)

        sup._stop_flag = False
        with caplog.at_level(logging.WARNING, logger="supervisor"):
            sup._run_supervisor_loop()

        skip_warnings = [
            r
            for r in caplog.records
            if r.levelno == logging.WARNING and "omitiendo lifecycle" in r.getMessage()
        ]
        assert len(skip_warnings) >= 1, "the FIRST occurrence must still warn"
        assert len(skip_warnings) < cycles / 2, (
            f"the per-cycle WARNING must be rate-limited, got {len(skip_warnings)} "
            f"in {cycles} cycles"
        )
