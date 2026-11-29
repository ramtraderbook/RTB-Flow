"""F3 — tri-state HTTP outcomes + honest L2 stop deadline + settle-before-restart.

The RSS-recycle safety net was field-broken because:
- `_post` collapsed "timeout against a slow-but-alive backend" and "connection
  refused" into the same `(0, None)`, and `_trusted_post` ALSO returned
  `(0, None)` for "trust gate refused, no request made".
- `confirm_stop` treated a client-side timeout of the L2 stop POST as
  "backend no disponible" and aborted, even though the server-side stop()
  usually completed moments later.
- The abort path then re-POSTed /start while the server-side stop() still held
  the writer_lock → HTTP 500.
"""
from __future__ import annotations

import logging

import pytest
import requests

from scripts.supervisor import (
    POST_SKIPPED_UNTRUSTED,
    POST_TIMEOUT,
    POST_UNREACHABLE,
    BackendTrust,
    _post,
    _restart_backend,
    _trusted_post,
    confirm_stop,
)


SAFE_STOPPED_HF = {
    "running": False,
    "status": "stopped",
    "writer_lock": False,
    "dirty_buffer": False,
    "pending_buffer_count": 0,
}
SAFE_STOPPED_L2 = {
    "running": False,
    "status": "stopped",
    "writer_lock": False,
    "dirty_buffer": False,
    "pending_diff_count": 0,
    "pending_checkpoint_count": 0,
}
STOP_IN_FLIGHT_L2 = {
    "running": False,
    "status": "stopping",
    "writer_lock": True,
    "dirty_buffer": True,
    "pending_diff_count": 5,
    "pending_checkpoint_count": 1,
}


class TestPostTriState:
    """F3a: _post/_trusted_post must never conflate the three failure modes."""

    def test_post_read_timeout_returns_timeout_sentinel(self, monkeypatch):
        def fake_post(url, timeout=15.0):
            raise requests.exceptions.ReadTimeout("read timed out")

        monkeypatch.setattr("scripts.supervisor.requests.post", fake_post)
        assert _post("/x") == (POST_TIMEOUT, None)

    def test_post_connect_timeout_is_unreachable_not_slow(self, monkeypatch):
        """ConnectTimeout subclasses Timeout, but it means the backend never
        received the request — it must classify as unreachable."""

        def fake_post(url, timeout=15.0):
            raise requests.exceptions.ConnectTimeout("connect timed out")

        monkeypatch.setattr("scripts.supervisor.requests.post", fake_post)
        assert _post("/x") == (POST_UNREACHABLE, None)

    def test_post_connection_error_returns_unreachable(self, monkeypatch):
        def fake_post(url, timeout=15.0):
            raise requests.exceptions.ConnectionError("refused")

        monkeypatch.setattr("scripts.supervisor.requests.post", fake_post)
        assert _post("/x") == (POST_UNREACHABLE, None)

    def test_trusted_post_trust_refusal_returns_skip_sentinel_without_http(self, monkeypatch):
        monkeypatch.setattr(
            "scripts.supervisor._get_backend_trust",
            lambda: BackendTrust("untrusted", 999, "foreign occupant"),
        )
        monkeypatch.setattr(
            "scripts.supervisor._post",
            lambda path, timeout=15.0: (_ for _ in ()).throw(
                AssertionError("no HTTP request may be made on trust refusal")
            ),
        )
        assert _trusted_post("/x") == (POST_SKIPPED_UNTRUSTED, None)

    def test_sentinels_are_distinct(self):
        assert len({POST_SKIPPED_UNTRUSTED, POST_TIMEOUT, POST_UNREACHABLE}) == 3


class TestConfirmStopTimeoutHandling:
    """F3b: a timed-out stop POST must fall through to the /status poll —
    the server-side stop may complete successfully moments later."""

    def _patch_common(self, monkeypatch, now):
        monkeypatch.setattr("scripts.supervisor._is_port_8000_trusted", lambda: (True, 12345))
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor.time.time", lambda: now[0])
        monkeypatch.setattr(
            "scripts.supervisor.time.sleep", lambda s: now.__setitem__(0, now[0] + s)
        )

    def test_l2_stop_timeout_then_status_confirms_stopped_is_success(self, monkeypatch, caplog):
        now = [1000.0]
        self._patch_common(monkeypatch, now)

        def fake_trusted_post(path, timeout=10):
            if path == "/recorder/depth-hf/stop":
                return 200, {"status": "stopped", "session_snapshots": 3}
            return POST_TIMEOUT, None  # L2 stop: client-side timeout, server still working

        def fake_trusted_get(path, timeout=3):
            if path == "/recorder/depth-hf/status":
                return dict(SAFE_STOPPED_HF)
            return dict(SAFE_STOPPED_L2)  # server-side stop DID complete

        monkeypatch.setattr("scripts.supervisor._trusted_post", fake_trusted_post)
        monkeypatch.setattr("scripts.supervisor._trusted_get", fake_trusted_get)

        state = {"backend_pid": 12345}
        with caplog.at_level(logging.WARNING, logger="supervisor"):
            assert confirm_stop(state, max_wait_s=10.0) is True
        # The timeout must not be reported as "backend no disponible".
        assert not any(
            "no disponible" in r.getMessage() for r in caplog.records
        ), "a timed-out stop against a live backend must not be logged as backend-down"

    def test_l2_stop_timeout_with_unsettled_status_records_timeout_cause(self, monkeypatch):
        now = [1000.0]
        self._patch_common(monkeypatch, now)

        def fake_trusted_post(path, timeout=10):
            if path == "/recorder/depth-hf/stop":
                return 200, {"status": "stopped", "session_snapshots": 3}
            return POST_TIMEOUT, None

        def fake_trusted_get(path, timeout=3):
            if path == "/recorder/depth-hf/status":
                return dict(SAFE_STOPPED_HF)
            return None  # status never answers before the deadline

        monkeypatch.setattr("scripts.supervisor._trusted_post", fake_trusted_post)
        monkeypatch.setattr("scripts.supervisor._trusted_get", fake_trusted_get)

        state = {"backend_pid": 12345}
        assert confirm_stop(state, max_wait_s=3.0) is False
        assert state.get("confirm_stop_last_abort") == "timeout"

    def test_l2_stop_unreachable_still_aborts_with_unreachable_cause(self, monkeypatch):
        now = [1000.0]
        self._patch_common(monkeypatch, now)

        def fake_trusted_post(path, timeout=10):
            if path == "/recorder/depth-hf/stop":
                return 200, {"status": "stopped", "session_snapshots": 3}
            return POST_UNREACHABLE, None

        def fake_trusted_get(path, timeout=3):
            return dict(SAFE_STOPPED_HF)

        monkeypatch.setattr("scripts.supervisor._trusted_post", fake_trusted_post)
        monkeypatch.setattr("scripts.supervisor._trusted_get", fake_trusted_get)

        state = {"backend_pid": 12345}
        assert confirm_stop(state, max_wait_s=3.0) is False
        assert state.get("confirm_stop_last_abort") == "unreachable"

    def test_success_clears_abort_cause(self, monkeypatch):
        now = [1000.0]
        self._patch_common(monkeypatch, now)

        def fake_trusted_post(path, timeout=10):
            if path == "/recorder/depth-hf/stop":
                return 200, {"status": "stopped", "session_snapshots": 3}
            return 200, {"status": "stopped", "session_diffs": 1, "session_checkpoints": 1}

        def fake_trusted_get(path, timeout=3):
            if path == "/recorder/depth-hf/status":
                return dict(SAFE_STOPPED_HF)
            return dict(SAFE_STOPPED_L2)

        monkeypatch.setattr("scripts.supervisor._trusted_post", fake_trusted_post)
        monkeypatch.setattr("scripts.supervisor._trusted_get", fake_trusted_get)

        state = {"backend_pid": 12345, "confirm_stop_last_abort": "timeout"}
        assert confirm_stop(state, max_wait_s=5.0) is True
        assert state.get("confirm_stop_last_abort") is None


class TestRestartAbortSettleBeforeEnsure:
    """F3c: after a timeout-flavoured abort, never re-POST /start while the
    server-side stop may still hold the writer_lock — poll /status first."""

    def _patch_restart_common(self, monkeypatch):
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._beat", lambda state=None: None)
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: True)
        # Hermetic: these scenarios need a reachable backend on 8000; never
        # depend on whether the developer machine has port 8000 bound.
        monkeypatch.setattr(
            "scripts.supervisor._get_backend_trust",
            lambda: BackendTrust("trusted", 12345, "ok"),
        )
        monkeypatch.setattr(
            "scripts.supervisor._start_uvicorn",
            lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not start uvicorn")),
        )

    def test_timeout_abort_skips_ensure_while_stop_unsettled(self, monkeypatch):
        self._patch_restart_common(monkeypatch)
        ensure_calls: list[str] = []
        now = [1000.0]

        def fake_confirm_stop(state, max_wait_s=15.0):
            state["confirm_stop_last_abort"] = "timeout"
            return False

        monkeypatch.setattr("scripts.supervisor.confirm_stop", fake_confirm_stop)
        monkeypatch.setattr(
            "scripts.supervisor._trusted_get_with_status",
            lambda path, timeout=3: (200, dict(STOP_IN_FLIGHT_L2)),  # never settles
        )
        monkeypatch.setattr("scripts.supervisor.time.time", lambda: now[0])
        monkeypatch.setattr(
            "scripts.supervisor.time.sleep", lambda s: now.__setitem__(0, now[0] + s)
        )
        monkeypatch.setattr(
            "scripts.supervisor._ensure_recorder",
            lambda state: ensure_calls.append("hf") or True,
        )
        monkeypatch.setattr(
            "scripts.supervisor._ensure_l2_raw_recorder",
            lambda state: ensure_calls.append("l2") or True,
        )

        state = {"backend_pid": 12345, "last_restart_reason": None, "confirm_stop_abort_streak": 0}
        assert _restart_backend(state, reason="rss") is False
        assert ensure_calls == [], "must not re-start recorders while server-side stop is in flight"

    def test_timeout_abort_ensures_after_stop_settles(self, monkeypatch):
        self._patch_restart_common(monkeypatch)
        ensure_calls: list[str] = []
        now = [1000.0]
        status_calls = {"n": 0}

        def fake_confirm_stop(state, max_wait_s=15.0):
            state["confirm_stop_last_abort"] = "timeout"
            return False

        def fake_trusted_get(path, timeout=3):
            status_calls["n"] += 1
            if status_calls["n"] <= 2:
                return 200, dict(STOP_IN_FLIGHT_L2)
            data = dict(SAFE_STOPPED_L2) if "l2" in path else dict(SAFE_STOPPED_HF)
            return 200, data

        monkeypatch.setattr("scripts.supervisor.confirm_stop", fake_confirm_stop)
        monkeypatch.setattr("scripts.supervisor._trusted_get_with_status", fake_trusted_get)
        monkeypatch.setattr("scripts.supervisor.time.time", lambda: now[0])
        monkeypatch.setattr(
            "scripts.supervisor.time.sleep", lambda s: now.__setitem__(0, now[0] + s)
        )
        monkeypatch.setattr(
            "scripts.supervisor._ensure_recorder",
            lambda state: ensure_calls.append("hf") or True,
        )
        monkeypatch.setattr(
            "scripts.supervisor._ensure_l2_raw_recorder",
            lambda state: ensure_calls.append("l2") or True,
        )

        state = {"backend_pid": 12345, "last_restart_reason": None, "confirm_stop_abort_streak": 0}
        assert _restart_backend(state, reason="rss") is False
        assert ensure_calls == ["hf", "l2"]

    def test_untrusted_abort_skips_settle_wait_and_reensures_immediately(self, monkeypatch):
        """F4 (JD r2): con el sabor 'untrusted' el settle-wait es puro
        desperdicio — _trusted_get_with_status short-circuitea a GET_NO_ANSWER
        en cada poll (quema los 20s sin información) y ningún stop() NUESTRO
        puede estar en vuelo detrás de un ocupante ajeno del puerto. Debe
        saltarse el settle-wait y re-asegurar los recorders de inmediato
        (los _ensure_* son idempotentes y trust-gated por sí mismos)."""
        self._patch_restart_common(monkeypatch)
        ensure_calls: list[str] = []
        settle_polls = {"n": 0}
        now = [1000.0]

        def fake_confirm_stop(state, max_wait_s=15.0):
            state["confirm_stop_last_abort"] = "untrusted"
            return False

        def fake_trusted_get(path, timeout=3):
            settle_polls["n"] += 1
            return 0, None  # GET_NO_ANSWER: el trust gate no envía el request

        monkeypatch.setattr("scripts.supervisor.confirm_stop", fake_confirm_stop)
        monkeypatch.setattr("scripts.supervisor._trusted_get_with_status", fake_trusted_get)
        monkeypatch.setattr("scripts.supervisor.time.time", lambda: now[0])
        monkeypatch.setattr(
            "scripts.supervisor.time.sleep", lambda s: now.__setitem__(0, now[0] + s)
        )
        monkeypatch.setattr(
            "scripts.supervisor._ensure_recorder",
            lambda state: ensure_calls.append("hf") or True,
        )
        monkeypatch.setattr(
            "scripts.supervisor._ensure_l2_raw_recorder",
            lambda state: ensure_calls.append("l2") or True,
        )

        state = {"backend_pid": 12345, "last_restart_reason": None, "confirm_stop_abort_streak": 0}
        assert _restart_backend(state, reason="rss") is False
        assert settle_polls["n"] == 0, (
            "con abort 'untrusted' el settle-wait no debe pollear (GET_NO_ANSWER garantizado)"
        )
        assert ensure_calls == ["hf", "l2"], (
            "los recorders deben re-asegurarse de inmediato, como antes del settle-wait"
        )

    def test_non_timeout_abort_also_settles_before_ensure(self, monkeypatch):
        """W7: el gate es por ESTADO, no por sabor del abort. Un stop POST que
        falla con connection-reset DESPUÉS de entregado mapea a 'unreachable',
        pero el stop() server-side puede seguir sosteniendo el writer_lock —
        el settle-wait debe correr también en aborts no-timeout."""
        self._patch_restart_common(monkeypatch)
        ensure_calls: list[str] = []
        settle_polls = {"n": 0}
        now = [1000.0]

        def fake_confirm_stop(state, max_wait_s=15.0):
            state["confirm_stop_last_abort"] = "unreachable"
            return False

        def fake_trusted_get(path, timeout=3):
            settle_polls["n"] += 1
            data = dict(SAFE_STOPPED_L2) if "l2" in path else dict(SAFE_STOPPED_HF)
            return 200, data

        monkeypatch.setattr("scripts.supervisor.confirm_stop", fake_confirm_stop)
        monkeypatch.setattr("scripts.supervisor._trusted_get_with_status", fake_trusted_get)
        monkeypatch.setattr("scripts.supervisor.time.time", lambda: now[0])
        monkeypatch.setattr(
            "scripts.supervisor.time.sleep", lambda s: now.__setitem__(0, now[0] + s)
        )
        monkeypatch.setattr(
            "scripts.supervisor._ensure_recorder",
            lambda state: ensure_calls.append("hf") or True,
        )
        monkeypatch.setattr(
            "scripts.supervisor._ensure_l2_raw_recorder",
            lambda state: ensure_calls.append("l2") or True,
        )

        state = {"backend_pid": 12345, "last_restart_reason": None, "confirm_stop_abort_streak": 0}
        assert _restart_backend(state, reason="degraded") is False
        assert settle_polls["n"] > 0, "todo abort debe settle-pollear antes del ensure (W7)"
        assert ensure_calls == ["hf", "l2"]


class TestSettleNotInitialized:
    """W6: un recorder nunca inicializado no tiene stop() en vuelo — debe
    contar como settled, no quemar los 20s del settle-wait."""

    def _patch(self, monkeypatch):
        now = [1000.0]
        monkeypatch.setattr("scripts.supervisor._beat", lambda state=None: None)
        monkeypatch.setattr("scripts.supervisor.time.time", lambda: now[0])
        monkeypatch.setattr(
            "scripts.supervisor.time.sleep", lambda s: now.__setitem__(0, now[0] + s)
        )
        return now

    def test_hf_503_not_initialized_counts_as_settled(self, monkeypatch):
        """El HFRecorder responde HTTPException(503) cuando nunca se instanció
        — antes eso se colapsaba con 'sin respuesta' y el settle jamás cerraba."""
        from scripts.supervisor import _wait_recorders_stop_settled

        self._patch(monkeypatch)
        polls = {"n": 0}

        def fake_get(path, timeout=3):
            polls["n"] += 1
            if "depth-hf" in path:
                return 503, {"detail": "DepthHFRecorder no inicializado"}
            return 200, dict(SAFE_STOPPED_L2)

        monkeypatch.setattr("scripts.supervisor._trusted_get_with_status", fake_get)
        assert _wait_recorders_stop_settled(max_wait_s=20.0) is True
        assert polls["n"] == 2, "debe asentar en el PRIMER poll, sin quemar el presupuesto"

    @pytest.mark.parametrize("code,body", [
        (503, None),
        (503, {"detail": "temporary overload"}),
        (500, {"status": "not_initialized", "running": False}),
        (200, {"status": "not_initialized", "running": True}),
        (200, {"status": "not_initialized", "running": False, "dirty_buffer": True}),
        (503, {"detail": "DepthHFRecorder no inicializado", "writer_lock": True}),
    ])
    def test_generic_or_contradictory_failure_does_not_settle(self, monkeypatch, code, body):
        from scripts.supervisor import _wait_recorders_stop_settled

        self._patch(monkeypatch)
        monkeypatch.setattr("scripts.supervisor._trusted_get_with_status",
                            lambda path, timeout=3: (code, body))
        assert _wait_recorders_stop_settled(max_wait_s=3.0) is False

    def test_l2_not_initialized_200_counts_as_settled(self, monkeypatch):
        """La convención del L2 (HTTP 200 + status=not_initialized) también asienta."""
        from scripts.supervisor import _wait_recorders_stop_settled

        self._patch(monkeypatch)

        def fake_get(path, timeout=3):
            if "depth-hf" in path:
                return 200, dict(SAFE_STOPPED_HF)
            return 200, {"status": "not_initialized", "running": False}

        monkeypatch.setattr("scripts.supervisor._trusted_get_with_status", fake_get)
        assert _wait_recorders_stop_settled(max_wait_s=20.0) is True

    def test_no_answer_still_not_settled(self, monkeypatch):
        """GET_NO_ANSWER (backend genuinamente sin respuesta) sigue sin asentar."""
        from scripts.supervisor import GET_NO_ANSWER, _wait_recorders_stop_settled

        self._patch(monkeypatch)
        monkeypatch.setattr(
            "scripts.supervisor._trusted_get_with_status",
            lambda path, timeout=3: (GET_NO_ANSWER, None),
        )
        assert _wait_recorders_stop_settled(max_wait_s=5.0) is False

    def test_settle_wait_refreshes_heartbeat(self, monkeypatch):
        """W13: el settle-wait corre con el loop principal bloqueado — debe
        latir el heartbeat en cada iteración para no reportarse loop-stale."""
        from scripts.supervisor import GET_NO_ANSWER, _wait_recorders_stop_settled

        now = [1000.0]
        beats = {"n": 0}
        monkeypatch.setattr(
            "scripts.supervisor._beat",
            lambda state=None: beats.__setitem__("n", beats["n"] + 1),
        )
        monkeypatch.setattr("scripts.supervisor.time.time", lambda: now[0])
        monkeypatch.setattr(
            "scripts.supervisor.time.sleep", lambda s: now.__setitem__(0, now[0] + s)
        )
        monkeypatch.setattr(
            "scripts.supervisor._trusted_get_with_status",
            lambda path, timeout=3: (GET_NO_ANSWER, None),
        )
        _wait_recorders_stop_settled(max_wait_s=6.0)
        assert beats["n"] >= 2


class TestRestartConfirmStopBudget:
    """W2: el path automatizado de restart debe otorgar el presupuesto completo
    del ceiling del stop POST — con 15s el ceiling de 30s jamás aplicaba."""

    def test_restart_grants_full_post_ceiling_budget(self, monkeypatch):
        from scripts.supervisor import (
            RECORDER_STOP_POST_TIMEOUT_CEILING_S,
            _restart_backend,
        )

        captured: dict = {}
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._beat", lambda state=None: None)
        monkeypatch.setattr("scripts.supervisor._pid_alive", lambda pid: True)
        monkeypatch.setattr("scripts.supervisor._is_pid_trusted_backend", lambda pid: True)
        # Hermetic: these scenarios need a reachable backend on 8000; never
        # depend on whether the developer machine has port 8000 bound.
        monkeypatch.setattr(
            "scripts.supervisor._get_backend_trust",
            lambda: BackendTrust("trusted", 12345, "ok"),
        )
        monkeypatch.setattr(
            "scripts.supervisor._wait_recorders_stop_settled",
            lambda max_wait_s=20.0: False,
        )
        monkeypatch.setattr(
            "scripts.supervisor._start_uvicorn",
            lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not start uvicorn")),
        )

        def fake_confirm_stop(state, max_wait_s):
            captured["max_wait_s"] = max_wait_s
            state["confirm_stop_last_abort"] = "unsafe"
            return False

        monkeypatch.setattr("scripts.supervisor.confirm_stop", fake_confirm_stop)

        state = {"backend_pid": 12345, "last_restart_reason": None, "confirm_stop_abort_streak": 0}
        assert _restart_backend(state, reason="rss") is False
        assert captured["max_wait_s"] == RECORDER_STOP_POST_TIMEOUT_CEILING_S == 30.0
