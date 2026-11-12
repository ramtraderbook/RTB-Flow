"""Tri-state port probe tests (fix/supervisor-netstat-tristate).

Root cause: ``_get_pid_from_port`` collapsed a netstat ``TimeoutExpired`` (or
any subprocess failure) into ``None`` — indistinguishable from "port free".
``_get_backend_trust`` then mapped that ``None`` to ``status="free"``, and the
main loop restarted a HEALTHY backend immediately with no backoff. This is
exactly the tri-state collapse already fixed for ``_pid_liveness`` (C1) —
mirrored here for the port probe.

Fix: ``_probe_port`` uses a direct TCP connect as the PRIMARY signal (a
``ConnectionRefusedError`` proves "free" without ever touching netstat), and
netstat ONLY as a secondary, identity-only step once TCP has already proven
the port occupied. Any failure at either layer resolves to "indeterminate",
never "free".

Mirrors the mocking style of test_supervisor_reliability.py.

Run with:
    python -m pytest backend/tests/test_supervisor_port_probe_tristate.py -v
"""
from __future__ import annotations

from types import SimpleNamespace


# ═══════════════════════════════════════════════════════════════════════════════
# _probe_port — low-level tri-state probe
# ═══════════════════════════════════════════════════════════════════════════════


class TestProbePortTriState:
    """_probe_port(port) -> PortProbe(state='free'|'occupied'|'indeterminate')."""

    def _fake_netstat_run(self, returncode, stdout):
        return lambda *a, **k: SimpleNamespace(returncode=returncode, stdout=stdout, stderr="")

    def test_tcp_refused_returns_free_without_calling_netstat(self, monkeypatch):
        """A ConnectionRefusedError proves the port free — netstat must NOT run
        (a free port proven in <1ms should be immune to netstat/subprocess load)."""
        import scripts.supervisor as sup

        netstat_calls: list[tuple] = []

        def fake_connect(addr, timeout=None):
            raise ConnectionRefusedError("refused")

        def fake_run(*a, **k):
            netstat_calls.append((a, k))
            raise AssertionError("netstat must not run when TCP connect is refused")

        monkeypatch.setattr("scripts.supervisor.socket.create_connection", fake_connect)
        monkeypatch.setattr("scripts.supervisor.subprocess.run", fake_run)

        probe = sup._probe_port(8000)

        assert probe.state == "free"
        assert probe.pid is None
        assert netstat_calls == []

    def test_tcp_timeout_with_both_signals_failed_returns_indeterminate(self, monkeypatch):
        """A TCP-layer timeout followed by a netstat that ALSO fails must
        resolve to 'indeterminate', never collapse into 'free' — this is the
        ONLY true indeterminate (both signals failed)."""
        import subprocess
        import scripts.supervisor as sup

        def fake_connect(addr, timeout=None):
            raise TimeoutError("connect timed out")

        def fake_run(*a, **k):
            raise subprocess.TimeoutExpired(cmd="netstat", timeout=15)

        monkeypatch.setattr("scripts.supervisor.socket.create_connection", fake_connect)
        monkeypatch.setattr("scripts.supervisor.subprocess.run", fake_run)

        probe = sup._probe_port(8000)

        assert probe.state == "indeterminate"
        assert probe.pid is None
        assert probe.state != "free"

    def test_netstat_timeout_after_tcp_occupied_returns_indeterminate(self, monkeypatch):
        """TCP connects (port occupied) but netstat TimeoutExpired while
        resolving PID identity — must be indeterminate, NEVER free (the
        16:59/20:00/01:04 UTC false-restart bug: a busy netstat should never
        downgrade an already-proven-occupied port back to 'free')."""
        import subprocess
        import scripts.supervisor as sup

        class _FakeSocket:
            def close(self):
                pass

        def fake_connect(addr, timeout=None):
            return _FakeSocket()

        def fake_run(*a, **k):
            raise subprocess.TimeoutExpired(cmd="netstat", timeout=15)

        monkeypatch.setattr("scripts.supervisor.socket.create_connection", fake_connect)
        monkeypatch.setattr("scripts.supervisor.subprocess.run", fake_run)

        probe = sup._probe_port(8000)

        assert probe.state == "indeterminate"
        assert probe.pid is None

    def test_netstat_nonzero_rc_after_tcp_occupied_returns_indeterminate(self, monkeypatch):
        """netstat running but returning a non-zero rc while TCP already
        proved occupied must also resolve to indeterminate, not free."""
        import scripts.supervisor as sup

        class _FakeSocket:
            def close(self):
                pass

        monkeypatch.setattr("scripts.supervisor.socket.create_connection", lambda addr, timeout=None: _FakeSocket())
        monkeypatch.setattr("scripts.supervisor.subprocess.run", self._fake_netstat_run(1, ""))

        probe = sup._probe_port(8000)

        assert probe.state == "indeterminate"
        assert probe.pid is None

    def test_clean_netstat_match_returns_occupied_with_pid(self, monkeypatch):
        """TCP occupied + netstat clean run with a LISTENING match on the port
        → occupied with the resolved pid."""
        import scripts.supervisor as sup

        class _FakeSocket:
            def close(self):
                pass

        netstat_stdout = (
            "  Proto  Local Address          Foreign Address        State           PID\n"
            "  TCP    0.0.0.0:8000           0.0.0.0:0              LISTENING       4242\n"
        )
        monkeypatch.setattr("scripts.supervisor.socket.create_connection", lambda addr, timeout=None: _FakeSocket())
        monkeypatch.setattr("scripts.supervisor.subprocess.run", self._fake_netstat_run(0, netstat_stdout))

        probe = sup._probe_port(8000)

        assert probe.state == "occupied"
        assert probe.pid == 4242

    def test_sock_close_oserror_does_not_break_the_probe(self, monkeypatch):
        """F9 (A-004): un OSError en sock.close() tras un connect exitoso no
        debe propagar (mataría el supervisor 24/7 sin guard top-level) ni
        alterar el resultado — el socket ya probó 'ocupado'."""
        import scripts.supervisor as sup

        class _ExplodingCloseSocket:
            def close(self):
                raise OSError("close failed")

        netstat_stdout = (
            "  Proto  Local Address          Foreign Address        State           PID\n"
            "  TCP    0.0.0.0:8000           0.0.0.0:0              LISTENING       4242\n"
        )
        monkeypatch.setattr(
            "scripts.supervisor.socket.create_connection",
            lambda addr, timeout=None: _ExplodingCloseSocket(),
        )
        monkeypatch.setattr("scripts.supervisor.subprocess.run", self._fake_netstat_run(0, netstat_stdout))

        probe = sup._probe_port(8000)

        assert probe.state == "occupied"
        assert probe.pid == 4242

    def test_clean_netstat_no_match_after_tcp_occupied_returns_indeterminate(self, monkeypatch):
        """TCP proved occupied but netstat's clean run found no LISTENING
        match for the port (listener died between the two probes) — a
        contradiction, NOT proof of 'free'."""
        import scripts.supervisor as sup

        class _FakeSocket:
            def close(self):
                pass

        netstat_stdout = (
            "  Proto  Local Address          Foreign Address        State           PID\n"
            "  TCP    0.0.0.0:9999           0.0.0.0:0              LISTENING       111\n"
        )
        monkeypatch.setattr("scripts.supervisor.socket.create_connection", lambda addr, timeout=None: _FakeSocket())
        monkeypatch.setattr("scripts.supervisor.subprocess.run", self._fake_netstat_run(0, netstat_stdout))

        probe = sup._probe_port(8000)

        assert probe.state == "indeterminate"
        assert probe.pid is None


class TestSlowRstNetstatFallback:
    """Regression: hosts que retrasan el RST de loopback ~2s (medido 2.05s en
    este host, 6/6 trials). Con el timeout TCP viejo de 2s, el connect a un
    puerto GENUINAMENTE LIBRE timeouteaba ~40ms ANTES de que llegara el
    refusal → 'indeterminate' perpetuo → confirm_stop abortaba el arranque →
    supervisor brickeado. Fix: timeout TCP con margen (PORT_PROBE_TCP_TIMEOUT_S
    > latencia RST) + fallback a netstat en TCP-timeout para resolver el
    estado POSITIVAMENTE (netstat limpio sin listener = libre confirmado)."""

    def _fake_netstat_run(self, returncode, stdout):
        return lambda *a, **k: SimpleNamespace(returncode=returncode, stdout=stdout, stderr="")

    NETSTAT_NO_LISTENER_8000 = (
        "  Proto  Local Address          Foreign Address        State           PID\n"
        "  TCP    0.0.0.0:9999           0.0.0.0:0              LISTENING       111\n"
    )
    NETSTAT_LISTENER_8000 = (
        "  Proto  Local Address          Foreign Address        State           PID\n"
        "  TCP    0.0.0.0:8000           0.0.0.0:0              LISTENING       4242\n"
    )

    def test_tcp_timeout_with_clean_netstat_no_listener_returns_free(self, monkeypatch):
        """THE regression pin: TCP timeout (RST lento) + netstat corre limpio
        y NO ve listener en 8000 → 'free' (confirmación positiva), NO
        'indeterminate'. Antes del fix esto retornaba indeterminate y
        brickeaba el supervisor en hosts con RST lento."""
        import socket
        import scripts.supervisor as sup

        def fake_connect(addr, timeout=None):
            raise socket.timeout("timed out")

        monkeypatch.setattr("scripts.supervisor.socket.create_connection", fake_connect)
        monkeypatch.setattr("scripts.supervisor.subprocess.run", self._fake_netstat_run(0, self.NETSTAT_NO_LISTENER_8000))

        probe = sup._probe_port(8000)

        assert probe.state == "free"
        assert probe.pid is None

    def test_tcp_timeout_with_clean_netstat_listener_returns_occupied_with_pid(self, monkeypatch):
        """TCP timeout + netstat limpio CON listener en 8000 → occupied + pid."""
        import socket
        import scripts.supervisor as sup

        def fake_connect(addr, timeout=None):
            raise socket.timeout("timed out")

        monkeypatch.setattr("scripts.supervisor.socket.create_connection", fake_connect)
        monkeypatch.setattr("scripts.supervisor.subprocess.run", self._fake_netstat_run(0, self.NETSTAT_LISTENER_8000))

        probe = sup._probe_port(8000)

        assert probe.state == "occupied"
        assert probe.pid == 4242

    def test_tcp_timeout_with_netstat_timeout_returns_indeterminate(self, monkeypatch):
        """TCP timeout + netstat TAMBIÉN timeoutea → indeterminate (ambas
        señales fallaron — el único indeterminate verdadero)."""
        import socket
        import subprocess
        import scripts.supervisor as sup

        def fake_connect(addr, timeout=None):
            raise socket.timeout("timed out")

        def fake_run(*a, **k):
            raise subprocess.TimeoutExpired(cmd="netstat", timeout=15)

        monkeypatch.setattr("scripts.supervisor.socket.create_connection", fake_connect)
        monkeypatch.setattr("scripts.supervisor.subprocess.run", fake_run)

        probe = sup._probe_port(8000)

        assert probe.state == "indeterminate"
        assert probe.pid is None

    def test_tcp_timeout_with_netstat_nonzero_rc_returns_indeterminate(self, monkeypatch):
        """TCP timeout + netstat rc!=0 → indeterminate, nunca free."""
        import socket
        import scripts.supervisor as sup

        def fake_connect(addr, timeout=None):
            raise socket.timeout("timed out")

        monkeypatch.setattr("scripts.supervisor.socket.create_connection", fake_connect)
        monkeypatch.setattr("scripts.supervisor.subprocess.run", self._fake_netstat_run(1, ""))

        probe = sup._probe_port(8000)

        assert probe.state == "indeterminate"
        assert probe.pid is None

    def test_non_refused_oserror_also_falls_back_to_netstat(self, monkeypatch):
        """Un OSError no-refused (p.ej. EADDRNOTAVAIL) también resuelve vía
        netstat en vez de ir directo a indeterminate."""
        import scripts.supervisor as sup

        def fake_connect(addr, timeout=None):
            raise OSError("weird transient error")

        monkeypatch.setattr("scripts.supervisor.socket.create_connection", fake_connect)
        monkeypatch.setattr("scripts.supervisor.subprocess.run", self._fake_netstat_run(0, self.NETSTAT_NO_LISTENER_8000))

        probe = sup._probe_port(8000)

        assert probe.state == "free"

    def test_probe_timeout_constant_exceeds_observed_rst_latency(self):
        """Garantía del margen: el timeout TCP nombrado debe superar con
        margen la latencia de refusal observada (~2.05s en este host)."""
        import scripts.supervisor as sup

        assert sup.PORT_PROBE_TCP_TIMEOUT_S >= 4.0

    def test_netstat_timeout_alone_never_yields_free_on_any_tcp_outcome(self, monkeypatch):
        """Garantía anti-colapso: un netstat que falla/timeoutea NUNCA produce
        'free', sea cual sea el resultado TCP que llevó a consultarlo (timeout
        u occupied). El colapso except→None→'free' no debe reintroducirse."""
        import socket
        import subprocess
        import scripts.supervisor as sup

        def netstat_timeout_run(*a, **k):
            raise subprocess.TimeoutExpired(cmd="netstat", timeout=15)

        monkeypatch.setattr("scripts.supervisor.subprocess.run", netstat_timeout_run)

        # Caso 1: TCP timeout → netstat timeoutea → indeterminate.
        monkeypatch.setattr(
            "scripts.supervisor.socket.create_connection",
            lambda addr, timeout=None: (_ for _ in ()).throw(socket.timeout("timed out")),
        )
        probe = sup._probe_port(8000)
        assert probe.state != "free"
        assert probe.state == "indeterminate"

        # Caso 2: TCP conectó (occupied) → netstat timeoutea → indeterminate.
        class _FakeSocket:
            def close(self):
                pass

        monkeypatch.setattr(
            "scripts.supervisor.socket.create_connection",
            lambda addr, timeout=None: _FakeSocket(),
        )
        probe = sup._probe_port(8000)
        assert probe.state != "free"
        assert probe.state == "indeterminate"


class TestGetPidFromPortLegacyWrapper:
    """_get_pid_from_port preserves the historical int|None contract for the
    informational/never-kill call sites (frontend port 5173 checks, _kill_port,
    shutdown warnings) — it must NEVER surface 'indeterminate' distinctly."""

    def test_occupied_returns_pid(self, monkeypatch):
        import scripts.supervisor as sup
        from scripts.supervisor import PortProbe

        monkeypatch.setattr("scripts.supervisor._probe_port", lambda port: PortProbe(state="occupied", pid=777, reason="x"))
        assert sup._get_pid_from_port(8000) == 777

    def test_free_returns_none(self, monkeypatch):
        import scripts.supervisor as sup
        from scripts.supervisor import PortProbe

        monkeypatch.setattr("scripts.supervisor._probe_port", lambda port: PortProbe(state="free", pid=None, reason="x"))
        assert sup._get_pid_from_port(8000) is None

    def test_indeterminate_returns_none(self, monkeypatch):
        """Legacy wrapper collapses indeterminate to None too — by design,
        its ONLY consumers are informational/never-kill paths where a missed
        kill is always safe. Lifecycle paths must NOT use this wrapper."""
        import scripts.supervisor as sup
        from scripts.supervisor import PortProbe

        monkeypatch.setattr("scripts.supervisor._probe_port", lambda port: PortProbe(state="indeterminate", pid=None, reason="x"))
        assert sup._get_pid_from_port(8000) is None


# ═══════════════════════════════════════════════════════════════════════════════
# _get_backend_trust — must never collapse indeterminate into 'free'
# ═══════════════════════════════════════════════════════════════════════════════


class TestGetBackendTrustIndeterminate:
    def test_indeterminate_probe_never_becomes_free(self, monkeypatch):
        import scripts.supervisor as sup
        from scripts.supervisor import PortProbe

        monkeypatch.setattr(
            "scripts.supervisor._probe_port",
            lambda port: PortProbe(state="indeterminate", pid=None, reason="TCP probe failed: timed out"),
        )
        result = sup._get_backend_trust()

        assert result.status == "indeterminate"
        assert result.status != "free"
        assert result.pid is None

    def test_is_port_8000_trusted_maps_indeterminate_to_false_none(self, monkeypatch):
        import scripts.supervisor as sup
        from scripts.supervisor import PortProbe

        monkeypatch.setattr(
            "scripts.supervisor._probe_port",
            lambda port: PortProbe(state="indeterminate", pid=None, reason="x"),
        )
        trusted, occupant = sup._is_port_8000_trusted()

        assert trusted is False
        assert occupant is None


# ═══════════════════════════════════════════════════════════════════════════════
# Main-loop regression — the actual 16:59/20:00/01:04 UTC bug
#
# All of these tests must survive the STARTUP verification block first (it
# always runs before `while not _stop_flag:`). The shared `_wire_loop` helper
# below feeds a clean, healthy, trusted-and-adopted startup (no restart, no
# orphan kill) and only switches `_probe_port`/`_get` to the scenario under
# test once `_ensure_frontend` fires — which happens exactly once, right
# after startup completes and right before the main loop begins.
# ═══════════════════════════════════════════════════════════════════════════════


def _base_state(**overrides) -> dict:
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
        "l2_recorder_status_timeout_count": 0,
        "l2_recorder_not_running_count": 0,
    }
    state.update(overrides)
    return state


def _wire_loop(monkeypatch, state, *, probe_after_startup, get_after_startup, restart_fn=None, max_post_startup_cycles=1):
    """Wire a ``_run_supervisor_loop`` scenario with a clean STARTUP phase
    (trusted, healthy, adopted — zero restarts, zero kills) and switch to the
    scenario probes/health responses only once the main loop begins.

    ``max_post_startup_cycles`` bounds how many main-loop iterations run
    after startup — this is the primary stop mechanism (some scenarios, like
    a free port, never call ``_get`` at all, so a health-response-based
    counter cannot be relied on universally). Callers that need the loop to
    stop earlier (e.g. via ``_restart_backend``) may still do so.

    Returns the ``restart_calls`` list (appended to by the default
    ``restart_fn`` unless the caller supplies its own).
    """
    import scripts.supervisor as sup
    from scripts.supervisor import PortProbe

    post_startup = {"flag": False}
    post_startup_cycles = {"n": 0}
    restart_calls: list[tuple] = []

    def fake_probe(port):
        if not post_startup["flag"]:
            return PortProbe(state="occupied", pid=1234, reason="startup: trusted backend")
        post_startup_cycles["n"] += 1
        if post_startup_cycles["n"] >= max_post_startup_cycles:
            setattr(sup, "_stop_flag", True)
        return probe_after_startup(port)

    def fake_get(path, timeout=5):
        if not post_startup["flag"]:
            if path == "/health/hot-path":
                return {"healthy": True}
            return {"running": True}
        return get_after_startup(path, timeout)

    def mark_post_startup(current):
        post_startup["flag"] = True

    def default_restart_fn(current, initial_startup=False, reason=None):
        restart_calls.append((initial_startup, reason))
        setattr(sup, "_stop_flag", True)
        return False

    monkeypatch.setattr("scripts.supervisor.signal.signal", lambda *a, **k: None)
    monkeypatch.setattr("scripts.supervisor._load_state", lambda: state)
    monkeypatch.setattr("scripts.supervisor._save_state", lambda current: None)
    monkeypatch.setattr("scripts.supervisor._sweep_stale_depthhf_marker", lambda current: 0)
    monkeypatch.setattr("scripts.supervisor._find_rtb_backend_pids", lambda exclude_pid=None: [])
    monkeypatch.setattr("scripts.supervisor._probe_port", fake_probe)
    # Keep the periodic direct identity probe inside the simulated scenario.
    monkeypatch.setattr("scripts.supervisor._netstat_pid_for_port", lambda port: None)
    monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: None)
    monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: pid == 1234)
    monkeypatch.setattr("scripts.supervisor._get", fake_get)
    monkeypatch.setattr("scripts.supervisor._restart_backend", restart_fn or default_restart_fn)
    monkeypatch.setattr("scripts.supervisor._ensure_frontend", mark_post_startup)
    # **kw: los _ensure_* reales aceptan allow_indeterminate_healthy — un
    # mock posicional-only rompería con TypeError cualquier path futuro que
    # los invoque con el kwarg durante un ciclo indeterminate.
    monkeypatch.setattr("scripts.supervisor._ensure_recorder", lambda current, **kw: True)
    monkeypatch.setattr("scripts.supervisor._ensure_l2_raw_recorder", lambda current, **kw: True)
    # Successful teardown must satisfy the supervisor's boolean contract.
    monkeypatch.setattr("scripts.supervisor._graceful_shutdown", lambda current: True)
    monkeypatch.setattr("scripts.supervisor.HEALTH_INTERVAL_S", 1)
    monkeypatch.setattr("scripts.supervisor.time.sleep", lambda seconds: None)

    return restart_calls


class TestMainLoopIndeterminateRegression:
    """The exact production bug: netstat TimeoutExpired + a backend that IS
    answering healthy must never be restarted, and must not accumulate the
    no-response counter."""

    def test_indeterminate_probe_with_healthy_response_skips_restart(self, monkeypatch, caplog):
        import logging
        import scripts.supervisor as sup
        from scripts.supervisor import PortProbe

        state = _base_state()

        def probe_after_startup(port):
            return PortProbe(state="indeterminate", pid=None, reason="TCP probe failed: timed out")

        def get_after_startup(path, timeout):
            if path == "/health/hot-path":
                return {"healthy": True}
            return {"running": True}

        restart_calls = _wire_loop(monkeypatch, state, probe_after_startup=probe_after_startup, get_after_startup=get_after_startup)

        sup._stop_flag = False
        with caplog.at_level(logging.WARNING, logger="supervisor"):
            sup._run_supervisor_loop()

        assert restart_calls == [], "a healthy response on an indeterminate probe must NEVER restart"
        assert state["backend_no_response_count"] == 0, "must reset, not accumulate, on a healthy indeterminate cycle"
        warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
        assert any("indeterminado" in m and "healthy" in m for m in warnings), warnings

    def test_indeterminate_probe_with_dead_health_falls_to_backoff_not_immediate_restart(self, monkeypatch):
        """Indeterminate probe + no healthy response must go through the SAME
        exponential backoff as a fully unresponsive trusted backend — never
        an immediate restart."""
        import scripts.supervisor as sup
        from scripts.supervisor import PortProbe

        state = _base_state()

        def probe_after_startup(port):
            return PortProbe(state="indeterminate", pid=None, reason="x")

        def get_after_startup(path, timeout):
            if path == "/health/hot-path":
                return None
            return {"running": True}

        restart_calls = _wire_loop(monkeypatch, state, probe_after_startup=probe_after_startup, get_after_startup=get_after_startup)

        sup._stop_flag = False
        sup._run_supervisor_loop()

        assert restart_calls == [], "the FIRST indeterminate+dead-health cycle must back off, not restart"
        assert state["backend_no_response_count"] == 1

    def test_indeterminate_backoff_restarts_at_ceiling(self, monkeypatch):
        """A sustained indeterminate probe with no healthy response eventually
        hits the backoff ceiling and IS declared dead — bounded, never stuck
        forever."""
        import math
        import scripts.supervisor as sup
        from scripts.supervisor import PortProbe, NO_RESPONSE_BACKOFF_CEILING_S, NO_RESPONSE_BACKOFF_BASE_S

        ceiling_count = math.ceil(math.log2(NO_RESPONSE_BACKOFF_CEILING_S / NO_RESPONSE_BACKOFF_BASE_S)) + 1
        state = _base_state(backend_no_response_count=ceiling_count)

        def probe_after_startup(port):
            return PortProbe(state="indeterminate", pid=None, reason="x")

        def get_after_startup(path, timeout):
            if path == "/health/hot-path":
                return None
            return {"running": True}

        restart_calls = _wire_loop(monkeypatch, state, probe_after_startup=probe_after_startup, get_after_startup=get_after_startup)

        sup._stop_flag = False
        sup._run_supervisor_loop()

        assert restart_calls == [(False, "dead")], "sustained indeterminate must eventually restart at the ceiling"


class TestMainLoopFreePortStillRestartsWhenGenuinelyDead:
    def test_free_port_no_recent_healthy_restarts_on_first_cycle(self, monkeypatch):
        """A genuinely free port (confirmed TCP refusal), with no recent
        healthy poll on record, restarts immediately — the dead-backend
        safety path must not regress."""
        import scripts.supervisor as sup
        from scripts.supervisor import PortProbe

        # No backend_last_healthy_at ever gets sealed by this scenario (the
        # startup adoption branch does not seal it — only the main loop's
        # healthy branch does, which never runs here).
        state = _base_state()

        def probe_after_startup(port):
            return PortProbe(state="free", pid=None, reason="TCP connect refused")

        def get_after_startup(path, timeout):
            return None

        restart_calls = _wire_loop(monkeypatch, state, probe_after_startup=probe_after_startup, get_after_startup=get_after_startup)

        sup._stop_flag = False
        sup._run_supervisor_loop()

        assert restart_calls == [(False, "dead")]


class TestFreePortImmediateReconfirmation:
    """F4 (R4-005/R4-004): a confirmed-free reading triggers ONE immediate
    in-cycle re-probe (~1s) before restarting. A genuine crash (both probes
    free) restarts within the SAME cycle — no multi-cycle wall-clock tax; a
    single spurious free reading followed by occupied does NOT restart."""

    def test_genuine_crash_restarts_within_one_cycle_even_if_recently_healthy(self, monkeypatch):
        import scripts.supervisor as sup
        from scripts.supervisor import PortProbe
        from datetime import datetime, timezone

        # backend_last_healthy_at sealed "just now" — a backend that just
        # crashed was BY DEFINITION recently healthy; the old 2-cycle guard
        # taxed exactly this common case with +30-60s of downtime.
        state = _base_state(backend_last_healthy_at=datetime.now(timezone.utc).isoformat())

        def probe_after_startup(port):
            return PortProbe(state="free", pid=None, reason="TCP connect refused")

        def get_after_startup(path, timeout):
            return None

        restart_calls = _wire_loop(monkeypatch, state, probe_after_startup=probe_after_startup, get_after_startup=get_after_startup)

        sup._stop_flag = False
        sup._run_supervisor_loop()

        assert restart_calls == [(False, "dead")], (
            "both probes free (genuine crash) must restart within ONE cycle"
        )

    def test_spurious_free_then_indeterminate_reprobe_skips_the_cycle(self, monkeypatch):
        """F4 residual: primera sonda 'free' pero la re-confirmación inmediata
        resuelve 'indeterminate' — NO es una muerte confirmada; el ciclo se
        saltea sin restart (el próximo ciclo re-evalúa)."""
        import scripts.supervisor as sup
        from scripts.supervisor import PortProbe

        state = _base_state()
        probe_states = iter(["free", "indeterminate"])

        def probe_after_startup(port):
            st = next(probe_states, "indeterminate")
            if st == "free":
                return PortProbe(state="free", pid=None, reason="TCP connect refused")
            return PortProbe(state="indeterminate", pid=None, reason="netstat down")

        def get_after_startup(path, timeout):
            return None

        restart_calls = _wire_loop(
            monkeypatch, state,
            probe_after_startup=probe_after_startup,
            get_after_startup=get_after_startup,
            max_post_startup_cycles=2,
        )

        sup._stop_flag = False
        sup._run_supervisor_loop()

        assert restart_calls == [], (
            "free re-probed as indeterminate is NOT a confirmed death — no restart"
        )

    def test_spurious_free_then_occupied_does_not_restart(self, monkeypatch):
        import scripts.supervisor as sup
        from scripts.supervisor import PortProbe

        state = _base_state()
        probe_states = iter(["free", "occupied"])

        def probe_after_startup(port):
            st = next(probe_states, "occupied")
            if st == "occupied":
                return PortProbe(state="occupied", pid=1234, reason="listener back")
            return PortProbe(state="free", pid=None, reason="TCP connect refused")

        def get_after_startup(path, timeout):
            return None

        restart_calls = _wire_loop(
            monkeypatch, state,
            probe_after_startup=probe_after_startup,
            get_after_startup=get_after_startup,
            max_post_startup_cycles=2,
        )

        sup._stop_flag = False
        sup._run_supervisor_loop()

        assert restart_calls == [], (
            "a one-off spurious free reading re-confirmed as occupied must NOT restart"
        )


# ═══════════════════════════════════════════════════════════════════════════════
# Startup orphan sweep — the second netstat tri-state kill hazard
# ═══════════════════════════════════════════════════════════════════════════════


class TestStartupOrphanSweepIndeterminate:
    def test_indeterminate_probe_skips_orphan_kill_entirely(self, monkeypatch, caplog):
        """On an indeterminate port-8000 probe at startup, the orphan sweep
        must be skipped for that pass — never classify a possibly-listening
        PID as an orphan and kill it. The startup flow may still legitimately
        proceed to start a backend once retries are exhausted (see the
        startup-retry tests below) — this test isolates ONLY the kill
        behaviour, not the eventual start decision."""
        import logging
        import scripts.supervisor as sup
        from scripts.supervisor import PortProbe

        state = _base_state()
        kill_calls: list[int] = []
        shutdown_calls: list[dict] = []
        sweep_calls: list[tuple] = []
        sleep_calls: list[float] = []

        class UnexpectedNetstat(BaseException):
            pass

        def reject_netstat(port):
            raise UnexpectedNetstat("unexpected direct netstat probe")

        def bounded_sleep(seconds):
            sleep_calls.append(seconds)
            assert len(sleep_calls) <= 30, "supervisor loop failed to terminate"

        monkeypatch.setattr("scripts.supervisor._netstat_pid_for_port", reject_netstat)
        monkeypatch.setattr("scripts.supervisor.HEALTH_INTERVAL_S", 1)
        monkeypatch.setattr("scripts.supervisor.signal.signal", lambda *a, **k: None)
        monkeypatch.setattr("scripts.supervisor._load_state", lambda: state)
        monkeypatch.setattr("scripts.supervisor._save_state", lambda current: None)
        monkeypatch.setattr("scripts.supervisor._sweep_stale_depthhf_marker", lambda current: 0)
        # A legitimate backend PID IS running (would be misclassified as an
        # orphan if listening_pid collapsed to None on the indeterminate probe).
        monkeypatch.setattr("scripts.supervisor._find_rtb_backend_pids", lambda exclude_pid=None: [5555])
        monkeypatch.setattr("scripts.supervisor._probe_port", lambda port: PortProbe(state="indeterminate", pid=None, reason="TCP probe failed: timed out"))
        monkeypatch.setattr("scripts.supervisor._get_pid_from_port", lambda port: None)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: False)
        monkeypatch.setattr("scripts.supervisor._kill_pid", lambda pid, tree=False: kill_calls.append(pid))
        monkeypatch.setattr("scripts.supervisor._sweep_orphan_backends_cooperative", lambda *a, **kw: sweep_calls.append(a) or [])
        monkeypatch.setattr("scripts.supervisor._get", lambda path, timeout=5: None)
        monkeypatch.setattr(
            "scripts.supervisor._restart_backend",
            lambda current, initial_startup=False, reason=None: setattr(sup, "_stop_flag", True),
        )
        monkeypatch.setattr(
            "scripts.supervisor._ensure_frontend",
            lambda current: setattr(sup, "_stop_flag", True),
        )
        monkeypatch.setattr("scripts.supervisor._ensure_recorder", lambda current, **kw: True)
        monkeypatch.setattr("scripts.supervisor._ensure_l2_raw_recorder", lambda current, **kw: True)
        monkeypatch.setattr("scripts.supervisor._graceful_shutdown", lambda current: shutdown_calls.append(current) or True)
        monkeypatch.setattr("scripts.supervisor.time.sleep", bounded_sleep)

        sup._stop_flag = False
        with caplog.at_level(logging.WARNING, logger="supervisor"):
            sup._run_supervisor_loop()

        assert kill_calls == [], "an indeterminate probe must never trigger an orphan kill"
        assert sweep_calls == [], "an indeterminate probe must skip cooperative orphan sweeping"
        assert state["startup_orphan_sweep_pending"] is True
        assert shutdown_calls == [state], "the simulated successful shutdown must terminate the loop"
        warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
        assert any("indeterminado" in m and "hu" in m for m in warnings), warnings
