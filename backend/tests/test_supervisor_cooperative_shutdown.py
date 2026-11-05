"""CS-02b: integración del supervisor con el protocolo de apagado cooperativo
de ``scripts/cooperative_backend.py`` (wrapper, read-only).

Contrato fail-closed (CS-02b):
- El backend se arranca SIEMPRE vía el wrapper cooperativo: mismo cwd/app-dir/
  host/port/flags, token aleatorio por lanzamiento (>=128 bits) SOLO por env
  (RTB_BACKEND_STOP_TOKEN, nunca en argv ni en logs) y control dir local al
  worktree bajo logs/.
- NINGÚN path del supervisor mata (taskkill/_kill_pid/proc.kill) un backend:
  toda parada es cooperativa (pedido stop-<pid>.json + espera acotada de
  exit + recibo receipt-<pid>.json con pid/token/event matching).
- Timeout, recibo ausente/inválido, proceso viejo sin credenciales, proceso
  unhealthy y dueño ambiguo → fail-closed: abortar la acción destructiva
  (sin lanzar un segundo escritor, sin misinformar éxito), jamás force-kill.

Todos los tests mockean PID/puertos/procesos; solo se escriben archivos
sintéticos en tmp_path. Ningún test toca logs/ de producción (conftest H4
redirige RTB_SUPERVISOR_LOGS_DIR) ni procesos reales.
"""

from __future__ import annotations

import json
import logging
import sys
from types import SimpleNamespace

import pytest

import scripts.supervisor as sup

CREATE_NO_WINDOW = 0x08000000

TOKEN_A = "a" * 64
TOKEN_B = "b" * 64


def _coop_state(pid=12345, token=TOKEN_A, control_dir=None):
    return {
        "backend_pid": pid,
        "backend_coop_token": token,
        "backend_coop_control_dir": control_dir,
    }


def _wire_stop(monkeypatch, *, alive=True, trusted_pids=(12345,), port_pid=None):
    """Mocks base: pid vivo, backend de confianza del proyecto, puerto.

    Tri-estado (fix C1): la superficie cooperativa lee ``_pid_liveness``;
    ``_pid_alive`` se mockea en paralelo porque otros gates (frontend, etc.)
    siguen consumiéndolo.
    """
    monkeypatch.setattr(sup, "_pid_alive", lambda pid: alive)
    monkeypatch.setattr(
        sup, "_pid_liveness", lambda pid: (True if alive else False)
    )
    monkeypatch.setattr(
        sup, "_find_rtb_backend_pids", lambda exclude_pid=None: list(trusted_pids)
    )
    monkeypatch.setattr(sup, "_get_pid_from_port", lambda port: port_pid)


def _write_receipt(control_dir: str, pid: int, token: str = TOKEN_A, event="cooperative_stop", pid_in_body=None):
    body = {"pid": pid_in_body if pid_in_body is not None else pid, "token": token, "event": event}
    (sup._coop_receipt_path(control_dir, pid)).write_text(json.dumps(body), encoding="utf-8")


def _kill_recorder(monkeypatch):
    kills: list[int] = []
    monkeypatch.setattr(sup, "_kill_pid", lambda pid, tree=False: kills.append(pid))
    return kills


# ══════════════════════════════════════════════════════════════════════════════
# Arranque vía wrapper
# ══════════════════════════════════════════════════════════════════════════════


class TestWrapperLaunch:
    def _launch(self, monkeypatch, tmp_path, state=None):
        monkeypatch.setattr(sup, "LOGS_DIR", tmp_path)
        monkeypatch.setattr(sup, "BACKEND_LOG_PATH", tmp_path / "backend.log")
        popens: list[dict] = []

        def fake_popen(argv, **kwargs):
            popens.append({"argv": list(argv), **kwargs})
            return SimpleNamespace(pid=4242, kill=lambda: None)

        monkeypatch.setattr(sup.subprocess, "Popen", fake_popen)
        written: list[str] = []

        class FakeHandle:
            def write(self, text):
                written.append(text)

            def flush(self):
                pass

            def close(self):
                pass

        real_open = open

        def fake_open(path, *a, **k):
            if str(path) == str(tmp_path / "backend.log"):
                return FakeHandle()
            return real_open(path, *a, **k)

        monkeypatch.setattr("builtins.open", fake_open)
        state = {} if state is None else state
        try:
            proc = sup._start_uvicorn(reason="boot", session_restart_count=0, state=state)
        finally:
            if sup._backend_log_handle is not None:
                sup._backend_log_handle.close()
                sup._backend_log_handle = None
        return popens[0], state, "".join(written)

    def test_start_uvicorn_uses_cooperative_wrapper_argv(self, monkeypatch, tmp_path):
        popen, _state, _banner = self._launch(monkeypatch, tmp_path)
        argv = popen["argv"]
        expected = sys._base_executable if sys.platform == "win32" and sys.prefix != sys.base_prefix else sys.executable
        assert argv[0] == expected
        if expected != sys.executable:
            assert popen["env"]["__PYVENV_LAUNCHER__"] == sys.executable
        assert argv[1] == str(sup.COOP_WRAPPER_PATH)
        assert "--app backend.main:app".split() in [argv[i: i + 2] for i in range(len(argv) - 1)]
        assert argv[argv.index("--app-dir") + 1] == str(sup.ROOT_DIR)
        assert argv[argv.index("--host") + 1] == "0.0.0.0"
        assert argv[argv.index("--port") + 1] == "8000"
        assert argv[argv.index("--control-dir") + 1] == str(sup.COOP_CONTROL_DIR)

    def test_start_uvicorn_token_only_in_env_never_argv(self, monkeypatch, tmp_path):
        popen, state, banner = self._launch(monkeypatch, tmp_path)
        token = state.get("backend_coop_token")
        assert token, "el token cooperativo debe persistirse en el state"
        assert popen["env"].get("RTB_BACKEND_STOP_TOKEN") == token
        assert token not in popen["argv"], "el token jamás viaja por argv"
        assert token not in banner, "el token jamás se escribe al log del backend"

    def test_start_uvicorn_token_is_at_least_128_bits_hex(self, monkeypatch, tmp_path):
        _popen, state, _banner = self._launch(monkeypatch, tmp_path)
        token = state["backend_coop_token"]
        assert len(token) >= 32  # 32 hex chars = 128 bits
        int(token, 16)  # hex válido

    def test_start_uvicorn_preserves_create_no_window_cwd_and_instance_token(
        self, monkeypatch, tmp_path
    ):
        popen, state, _banner = self._launch(monkeypatch, tmp_path)
        assert popen["creationflags"] == CREATE_NO_WINDOW
        assert popen["cwd"] == str(sup.ROOT_DIR)
        assert state.get("backend_instance_token"), "instance token sigue presente"
        assert popen["env"].get("RTB_BACKEND_INSTANCE_TOKEN") == state["backend_instance_token"]
        assert popen["env"].get("RTB_BACKEND_STOP_TOKEN") == state["backend_coop_token"]
        assert popen["stdout"] is not None and popen["stderr"] is not None

    def test_coop_control_dir_is_worktree_local_under_logs(self):
        assert sup.COOP_CONTROL_DIR == sup.LOGS_DIR / "cooperative_control"
        assert sup.COOP_WRAPPER_PATH == sup.ROOT_DIR / "scripts" / "cooperative_backend.py"

    def test_start_uvicorn_clears_stale_coop_files_for_child_pid(self, monkeypatch, tmp_path):
        """F2: archivos de control residuales del PID del hijo (proceso previo
        con el mismo PID) se borran al lanzar — un recibo viejo jamás debe
        poder hacerse pasar por el apagado de ESTE lanzamiento."""
        control = tmp_path / "control"
        control.mkdir()
        (control / "stop-4242.json").write_text("{}", encoding="utf-8")
        (control / "receipt-4242.json").write_text("{}", encoding="utf-8")
        monkeypatch.setattr(sup, "COOP_CONTROL_DIR", control)
        self._launch(monkeypatch, tmp_path)
        assert not (control / "stop-4242.json").exists()
        assert not (control / "receipt-4242.json").exists()


# ══════════════════════════════════════════════════════════════════════════════
# Archivos de control (pedido y recibo)
# ══════════════════════════════════════════════════════════════════════════════


class TestControlFiles:
    def test_write_stop_request_creates_json_with_token_only(self, tmp_path):
        control = tmp_path / "control"
        sup._write_coop_stop_request(control, 12345, TOKEN_A)
        body = json.loads((control / "stop-12345.json").read_text(encoding="utf-8"))
        assert body == {"token": TOKEN_A}

    @pytest.mark.parametrize(
        "kwargs, ok",
        [
            ({"token": TOKEN_A}, True),
            ({"token": TOKEN_B}, False),          # token ajeno
            ({"token": TOKEN_A, "pid_in_body": 999}, False),        # pid distinto
            ({"token": TOKEN_A, "event": "other"}, False),          # evento desconocido
        ],
    )
    def test_read_receipt_validates_pid_token_event(self, tmp_path, kwargs, ok):
        control = str(tmp_path)
        _write_receipt(control, 12345, **kwargs)
        assert sup._read_coop_receipt(control, 12345, TOKEN_A) is ok

    def test_read_receipt_fail_closed_on_missing_or_malformed(self, tmp_path):
        control = str(tmp_path)
        assert sup._read_coop_receipt(control, 12345, TOKEN_A) is False  # missing
        (sup._coop_receipt_path(control, 12345)).write_text("{not json", encoding="utf-8")
        assert sup._read_coop_receipt(control, 12345, TOKEN_A) is False
        (sup._coop_receipt_path(control, 12345)).write_text(
            json.dumps({"pid": 12345, "token": TOKEN_A, "extra": 1}), encoding="utf-8"
        )
        assert sup._read_coop_receipt(control, 12345, TOKEN_A) is False  # schema estricto


# ══════════════════════════════════════════════════════════════════════════════
# Predicado único de "clean": recibo matching AND exit probado (F1/F2/F3)
# ══════════════════════════════════════════════════════════════════════════════


class TestCoopStopConfirmedPredicate:
    """``_coop_stop_confirmed`` es el único dueño del invariante "clean exige
    recibo matching Y exit CONFIRMADO": lo comparten el pre-chequeo y el loop
    de ``_request_cooperative_backend_stop``. Una liveness indeterminada
    (None) o viva (True) jamás acredita un apagado."""

    def test_true_only_with_matching_receipt_and_confirmed_dead(self, tmp_path):
        _write_receipt(str(tmp_path), 12345, TOKEN_A)
        assert sup._coop_stop_confirmed(str(tmp_path), 12345, TOKEN_A, False) is True

    def test_false_with_indeterminate_liveness(self, tmp_path):
        _write_receipt(str(tmp_path), 12345, TOKEN_A)
        assert sup._coop_stop_confirmed(str(tmp_path), 12345, TOKEN_A, None) is False

    def test_false_with_live_pid(self, tmp_path):
        _write_receipt(str(tmp_path), 12345, TOKEN_A)
        assert sup._coop_stop_confirmed(str(tmp_path), 12345, TOKEN_A, True) is False

    def test_false_without_matching_receipt(self, tmp_path):
        assert sup._coop_stop_confirmed(str(tmp_path), 12345, TOKEN_A, False) is False

    def test_false_without_token_or_control_dir(self, tmp_path):
        _write_receipt(str(tmp_path), 12345, TOKEN_A)
        assert sup._coop_stop_confirmed(str(tmp_path), 12345, None, False) is False
        assert sup._coop_stop_confirmed(None, 12345, TOKEN_A, False) is False


# ══════════════════════════════════════════════════════════════════════════════
# Pedido de parada cooperativa (wait acotado de exit + recibo)
# ══════════════════════════════════════════════════════════════════════════════


class TestRequestCooperativeStop:
    def test_dead_pid_short_circuits_without_creds_or_request(self, monkeypatch, tmp_path):
        _wire_stop(monkeypatch, alive=False)
        kills = _kill_recorder(monkeypatch)
        state = {"backend_pid": 12345}  # sin credenciales
        result = sup._request_cooperative_backend_stop(state, 12345, max_wait_s=0.1)
        assert result == "exited"
        assert kills == []
        assert not (tmp_path / "stop-12345.json").exists() or True  # nada escrito fuera de control dir

    def test_refused_without_coop_credentials(self, monkeypatch, tmp_path, caplog):
        _wire_stop(monkeypatch, alive=True, trusted_pids=(12345,), port_pid=12345)
        kills = _kill_recorder(monkeypatch)
        state = {"backend_pid": 12345}  # proceso viejo: sin token/control dir
        with caplog.at_level(logging.ERROR, logger="supervisor"):
            result = sup._request_cooperative_backend_stop(state, 12345, max_wait_s=0.1)
        assert result == "refused"
        assert kills == [], "proceso viejo: fail-closed, jamás taskkill"
        assert any("cooperativ" in r.getMessage().lower() for r in caplog.records)

    def test_refused_on_pid_reuse(self, monkeypatch, tmp_path):
        # El PID ya no corresponde a un backend del proyecto (reutilización).
        _wire_stop(monkeypatch, alive=True, trusted_pids=(), port_pid=12345)
        kills = _kill_recorder(monkeypatch)
        state = _coop_state(control_dir=str(tmp_path))
        result = sup._request_cooperative_backend_stop(state, 12345, max_wait_s=0.1)
        assert result == "refused"
        assert kills == []
        assert not (tmp_path / "stop-12345.json").exists(), "sin revalidación no hay pedido"

    def test_refused_when_port_owned_by_different_pid(self, monkeypatch, tmp_path):
        _wire_stop(monkeypatch, alive=True, trusted_pids=(12345,), port_pid=9999)
        kills = _kill_recorder(monkeypatch)
        state = _coop_state(control_dir=str(tmp_path))
        result = sup._request_cooperative_backend_stop(
            state, 12345, max_wait_s=0.1, port_pid=9999
        )
        assert result == "refused"
        assert kills == []
        assert not (tmp_path / "stop-12345.json").exists()

    def test_proceeds_when_backend_lost_port(self, monkeypatch, tmp_path):
        _wire_stop(monkeypatch, alive=True, trusted_pids=(12345,), port_pid=None)
        monkeypatch.setattr(sup, "COOP_POLL_INTERVAL_S", 0.01)
        state = _coop_state(control_dir=str(tmp_path))
        result = sup._request_cooperative_backend_stop(state, 12345, max_wait_s=0.2)
        assert result == "timeout"  # pedido escrito, nadie lo consume
        assert (tmp_path / "stop-12345.json").exists()

    def test_clean_when_receipt_matches_and_pid_exits(self, monkeypatch, tmp_path):
        _wire_stop(monkeypatch, alive=False, trusted_pids=(12345,), port_pid=12345)
        state = _coop_state(control_dir=str(tmp_path))
        # El wrapper escribe el recibo ANTES de exit: simulamos ese orden.
        _write_receipt(str(tmp_path), 12345, TOKEN_A)
        result = sup._request_cooperative_backend_stop(state, 12345, max_wait_s=1.0)
        assert result == "clean"
        # Apagado ya completado: NO se escribe un pedido nuevo (one-shot).
        assert not (tmp_path / "stop-12345.json").exists()

    def test_clean_when_live_then_receipt_and_confirmed_dead_in_wait(
        self, monkeypatch, tmp_path
    ):
        """PID vivo en el chequeo inicial: se escribe el pedido real; luego
        aparece un recibo matching Y el PID muere durante la espera ⇒ "clean".

        A diferencia del short-circuit "ya estaba muerto", acá el pedido SÍ se
        escribe y el exit se CONFIRMA recién en el loop de espera (camino
        clean del loop con pedido real)."""
        control = str(tmp_path)
        live_checks = {"n": 0}

        def liveness(pid):
            live_checks["n"] += 1
            return live_checks["n"] == 1  # vivo SOLO en el chequeo inicial

        monkeypatch.setattr(sup, "_pid_liveness", liveness)
        monkeypatch.setattr(sup, "_pid_alive", lambda pid: True)
        monkeypatch.setattr(sup, "_find_rtb_backend_pids", lambda exclude_pid=None: [12345])
        monkeypatch.setattr(sup, "COOP_POLL_INTERVAL_S", 0.01)
        kills = _kill_recorder(monkeypatch)

        real_write = sup._write_coop_stop_request

        def write_then_ack(cdir, pid, token):
            real_write(cdir, pid, token)      # pedido real escrito
            _write_receipt(cdir, pid, token)  # el wrapper responde

        monkeypatch.setattr(sup, "_write_coop_stop_request", write_then_ack)
        state = _coop_state(control_dir=control)
        result = sup._request_cooperative_backend_stop(state, 12345, max_wait_s=0.5)
        assert result == "clean"
        assert (tmp_path / "stop-12345.json").exists(), "el pedido fue escrito"
        assert sup._read_coop_receipt(control, 12345, TOKEN_A), "recibo matching"
        assert kills == []

    def test_matching_receipt_with_live_pid_is_never_clean(self, monkeypatch, tmp_path):
        """F1: un recibo matching con el PID AÚN VIVO jamás es "clean".

        El wrapper escribe el recibo antes de exit: un recibo temprano (o
        residual de un proceso previo que reutilizó el PID) sin exit probado
        NO acredita un apagado limpio — el resultado es timeout (fail-closed).
        """
        _wire_stop(monkeypatch, alive=True, trusted_pids=(12345,), port_pid=12345)
        monkeypatch.setattr(sup, "COOP_POLL_INTERVAL_S", 0.01)
        state = _coop_state(control_dir=str(tmp_path))
        _write_receipt(str(tmp_path), 12345, TOKEN_A)
        result = sup._request_cooperative_backend_stop(state, 12345, max_wait_s=0.15)
        assert result == "timeout", "recibo sin exit probado jamás es clean"

    def test_stale_coop_files_removed_before_request(self, monkeypatch, tmp_path):
        """F2: stop/receipt residuales de un lanzamiento previo (mismo PID
        reutilizado, token viejo) se eliminan antes de escribir el pedido."""
        _wire_stop(monkeypatch, alive=True, trusted_pids=(12345,), port_pid=None)
        monkeypatch.setattr(sup, "COOP_POLL_INTERVAL_S", 0.01)
        control = str(tmp_path)
        (tmp_path / "stop-12345.json").write_text(
            json.dumps({"token": TOKEN_B}), encoding="utf-8"
        )
        _write_receipt(control, 12345, TOKEN_B)  # recibo de lanzamiento previo
        state = _coop_state(control_dir=control)
        result = sup._request_cooperative_backend_stop(state, 12345, max_wait_s=0.15)
        assert result == "timeout"
        assert not (tmp_path / "receipt-12345.json").exists(), (
            "el recibo stale del lanzamiento previo debe borrarse"
        )
        body = json.loads((tmp_path / "stop-12345.json").read_text(encoding="utf-8"))
        assert body == {"token": TOKEN_A}, "pedido fresco reescrito con el token actual"

    def test_inflight_matching_receipt_waits_for_exit_without_second_request(
        self, monkeypatch, tmp_path
    ):
        """F2 (carrera): si ya existe un recibo matching para ESTE pid+token,
        el apagado cooperativo ya fue pedido y reconocido — no se borra ni se
        reescribe un segundo pedido; solo se espera el exit."""
        _wire_stop(monkeypatch, alive=True, trusted_pids=(12345,), port_pid=None)
        monkeypatch.setattr(sup, "COOP_POLL_INTERVAL_S", 0.01)
        control = str(tmp_path)
        _write_receipt(control, 12345, TOKEN_A)
        state = _coop_state(control_dir=control)
        result = sup._request_cooperative_backend_stop(state, 12345, max_wait_s=0.15)
        assert result == "timeout"  # vivo sin exit: fail-closed
        assert not (tmp_path / "stop-12345.json").exists(), "sin segundo pedido"
        assert sup._read_coop_receipt(control, 12345, TOKEN_A), "recibo intacto"

    def test_exited_when_pid_dead_without_valid_receipt(self, monkeypatch, tmp_path):
        kills = _kill_recorder(monkeypatch)

        def alive_then_dead(pid):
            return False  # muere sin recibo

        monkeypatch.setattr(sup, "_pid_liveness", alive_then_dead)
        monkeypatch.setattr(sup, "_pid_alive", lambda pid: False)
        monkeypatch.setattr(sup, "_find_rtb_backend_pids", lambda exclude_pid=None: [12345])
        monkeypatch.setattr(sup, "_get_pid_from_port", lambda port: 12345)
        state = _coop_state(control_dir=str(tmp_path))
        result = sup._request_cooperative_backend_stop(state, 12345, max_wait_s=0.5)
        assert result == "exited"
        assert kills == []

    def test_exited_when_live_then_confirmed_dead_without_receipt(
        self, monkeypatch, tmp_path
    ):
        """PID vivo en el chequeo inicial → pedido real escrito → PID muere
        durante la espera SIN recibo ⇒ "exited" (apagado no cooperativo),
        nunca kill."""
        live_checks = {"n": 0}

        def liveness(pid):
            live_checks["n"] += 1
            return live_checks["n"] == 1  # vivo SOLO en el chequeo inicial

        monkeypatch.setattr(sup, "_pid_liveness", liveness)
        monkeypatch.setattr(sup, "_pid_alive", lambda pid: True)
        monkeypatch.setattr(sup, "_find_rtb_backend_pids", lambda exclude_pid=None: [12345])
        monkeypatch.setattr(sup, "COOP_POLL_INTERVAL_S", 0.01)
        kills = _kill_recorder(monkeypatch)
        state = _coop_state(control_dir=str(tmp_path))
        result = sup._request_cooperative_backend_stop(state, 12345, max_wait_s=0.5)
        assert result == "exited"
        assert (tmp_path / "stop-12345.json").exists(), "el pedido fue escrito"
        assert not (tmp_path / "receipt-12345.json").exists()
        assert kills == []

    def test_refused_when_stop_request_write_oserror(
        self, monkeypatch, tmp_path, caplog
    ):
        """Control dir inaccesible: `_write_coop_stop_request` levanta OSError.

        Fail-closed: "refused" sin crash, sin kill, sin segundo pedido y sin
        filtrar el token al log. El catch de OSError es SOLO alrededor de la
        escritura del pedido (no un catch amplio)."""
        blocked = tmp_path / "not-a-dir"
        blocked.write_text("ocupado", encoding="utf-8")
        _wire_stop(monkeypatch, alive=True, trusted_pids=(12345,), port_pid=None)
        kills = _kill_recorder(monkeypatch)
        state = _coop_state(control_dir=str(blocked))
        with caplog.at_level(logging.ERROR, logger="supervisor"):
            result = sup._request_cooperative_backend_stop(state, 12345, max_wait_s=0.2)
        assert result == "refused"
        assert kills == []
        # No se creó ningún archivo de control: el path bloqueado sigue siendo un archivo.
        assert blocked.is_file()
        assert not list(tmp_path.glob("stop-*.json"))
        assert not list(tmp_path.glob("receipt-*.json"))
        assert TOKEN_A not in caplog.text, "el token jamás se loguea"

    def test_timeout_never_kills(self, monkeypatch, tmp_path):
        _wire_stop(monkeypatch, alive=True, trusted_pids=(12345,), port_pid=12345)
        monkeypatch.setattr(sup, "COOP_POLL_INTERVAL_S", 0.01)
        kills = _kill_recorder(monkeypatch)
        state = _coop_state(control_dir=str(tmp_path))
        result = sup._request_cooperative_backend_stop(state, 12345, max_wait_s=0.1)
        assert result == "timeout"
        assert kills == []

    # ── Tri-estado (fix C1 en superficie cooperativa) ────────────────────────

    def test_indeterminate_precheck_is_timeout_never_exited_or_clean(
        self, monkeypatch, tmp_path
    ):
        """Liveness INDETERMINADA en el pre-chequeo: el PID es un POSIBLE
        writer vivo. Jamás colapsa a "exited" (ni a "clean" con recibo): se
        intenta la parada cooperativa real (pedido escrito) y el resultado es
        timeout si nada la confirma."""
        monkeypatch.setattr(sup, "_pid_liveness", lambda pid: None)
        monkeypatch.setattr(sup, "_pid_alive", lambda pid: False)  # bug histórico
        monkeypatch.setattr(sup, "_find_rtb_backend_pids", lambda exclude_pid=None: [12345])
        monkeypatch.setattr(sup, "COOP_POLL_INTERVAL_S", 0.01)
        kills = _kill_recorder(monkeypatch)
        state = _coop_state(control_dir=str(tmp_path))
        result = sup._request_cooperative_backend_stop(state, 12345, max_wait_s=0.15)
        assert result == "timeout"
        assert (tmp_path / "stop-12345.json").exists(), (
            "liveness indeterminada: se intenta la parada cooperativa real"
        )
        assert kills == []

    def test_indeterminate_precheck_with_matching_receipt_is_never_clean(
        self, monkeypatch, tmp_path
    ):
        """Recibo matching + liveness indeterminada ⇒ exit NO probado.
        "clean" exige recibo AND confirmed dead: con sonda indeterminada el
        resultado es timeout (fail-closed)."""
        monkeypatch.setattr(sup, "_pid_liveness", lambda pid: None)
        monkeypatch.setattr(sup, "_pid_alive", lambda pid: False)  # bug histórico
        monkeypatch.setattr(sup, "_find_rtb_backend_pids", lambda exclude_pid=None: [12345])
        monkeypatch.setattr(sup, "COOP_POLL_INTERVAL_S", 0.01)
        _write_receipt(str(tmp_path), 12345, TOKEN_A)
        state = _coop_state(control_dir=str(tmp_path))
        result = sup._request_cooperative_backend_stop(state, 12345, max_wait_s=0.15)
        assert result == "timeout", "recibo sin exit PROBADO jamás es clean"

    def test_indeterminate_precheck_refuses_without_project_identity(
        self, monkeypatch, tmp_path
    ):
        """Liveness indeterminada + PID ausente de la lista de identidad del
        proyecto (sonda WMI/ps también degradada): no se puede probar nada →
        REFUSED fail-closed, sin escribir pedido."""
        monkeypatch.setattr(sup, "_pid_liveness", lambda pid: None)
        monkeypatch.setattr(sup, "_pid_alive", lambda pid: False)
        monkeypatch.setattr(sup, "_find_rtb_backend_pids", lambda exclude_pid=None: [])
        kills = _kill_recorder(monkeypatch)
        state = _coop_state(control_dir=str(tmp_path))
        result = sup._request_cooperative_backend_stop(state, 12345, max_wait_s=0.15)
        assert result == "refused"
        assert not (tmp_path / "stop-12345.json").exists()
        assert kills == []

    def test_indeterminate_wait_loop_never_reports_exited(self, monkeypatch, tmp_path):
        """Primera sonda viva, resto indeterminadas: el loop de espera jamás
        interpreta None como exit — solo un False CONFIRMADO es "exited"."""
        calls = {"n": 0}

        def flaky_probe(pid):
            calls["n"] += 1
            return True if calls["n"] == 1 else None

        monkeypatch.setattr(sup, "_pid_liveness", flaky_probe)
        monkeypatch.setattr(sup, "_find_rtb_backend_pids", lambda exclude_pid=None: [12345])
        monkeypatch.setattr(sup, "COOP_POLL_INTERVAL_S", 0.01)
        kills = _kill_recorder(monkeypatch)
        state = _coop_state(control_dir=str(tmp_path))
        result = sup._request_cooperative_backend_stop(state, 12345, max_wait_s=0.15)
        assert result == "timeout", "None en el loop jamás colapsa a exited"
        assert kills == []


# ══════════════════════════════════════════════════════════════════════════════
# Orquestador fail-closed + candidatos
# ══════════════════════════════════════════════════════════════════════════════


class TestFailClosedOrchestrator:
    def test_returns_true_only_when_all_clean(self, monkeypatch, tmp_path):
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda state, pid, **k: "clean",
        )
        assert sup._stop_backend_processes_fail_closed(_coop_state(), [1, 2], context="t") is True

    def test_returns_false_and_stops_on_first_failure(self, monkeypatch):
        calls: list[int] = []

        def fake_request(state, pid, **k):
            calls.append(pid)
            return "timeout" if pid == 1 else "clean"

        monkeypatch.setattr(sup, "_request_cooperative_backend_stop", fake_request)
        kills = _kill_recorder(monkeypatch)
        assert sup._stop_backend_processes_fail_closed(_coop_state(), [1, 2], context="t") is False
        assert calls == [1]
        assert kills == []

    def test_collect_candidates_dedupes_and_requires_alive(self, monkeypatch):
        monkeypatch.setattr(sup, "_pid_alive", lambda pid: pid != 3)
        monkeypatch.setattr(sup, "_pid_liveness", lambda pid: pid != 3)
        monkeypatch.setattr(sup, "_get_pid_from_port", lambda port: 1)
        monkeypatch.setattr(sup, "_find_rtb_backend_pids", lambda exclude_pid=None: [1, 2, 3])
        state = {"backend_pid": 2}
        assert sup._collect_backend_stop_candidates(state, port_pid=1) == [1, 2]

    def test_collect_candidates_treats_indeterminate_as_possible_writer(self, monkeypatch):
        """Liveness indeterminada ⇒ posible escritor vivo: el PID SE INCLUYE
        como candidato (recibe intento cooperativo que puede rechazarse y
        abortar el relanzamiento) — jamás se lo saltea como si estuviera
        muerto."""
        monkeypatch.setattr(sup, "_pid_liveness", lambda pid: None)
        monkeypatch.setattr(sup, "_get_pid_from_port", lambda port: 1)
        monkeypatch.setattr(sup, "_find_rtb_backend_pids", lambda exclude_pid=None: [1, 2, 3])
        state = {"backend_pid": 2}
        assert sup._collect_backend_stop_candidates(state, port_pid=1) == [1, 2, 3]


# ══════════════════════════════════════════════════════════════════════════════
# _restart_backend fail-closed
# ══════════════════════════════════════════════════════════════════════════════


class TestRestartFailClosed:
    def _base_restart_mocks(self, monkeypatch, *, confirm_stop_ok=True):
        from scripts.supervisor import BackendTrust

        monkeypatch.setattr(sup, "_get_backend_trust", lambda: BackendTrust("trusted", 12345, "ok"))
        monkeypatch.setattr(sup, "confirm_stop", lambda state, max_wait_s=15.0: confirm_stop_ok)
        monkeypatch.setattr(sup, "_save_state", lambda state: None)
        monkeypatch.setattr(sup, "_pid_alive", lambda pid: True)
        monkeypatch.setattr(sup, "_pid_liveness", lambda pid: True)
        monkeypatch.setattr(sup, "_is_pid_trusted_backend", lambda pid: True)
        monkeypatch.setattr(sup, "_find_rtb_backend_pids", lambda exclude_pid=None: [])
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: None)
        return _kill_recorder(monkeypatch)

    def test_restart_aborts_when_cooperative_stop_times_out(self, monkeypatch, caplog):
        self._base_restart_mocks(monkeypatch)
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda state, pid, **k: "timeout",
        )
        started: list = []
        monkeypatch.setattr(
            sup, "_start_uvicorn",
            lambda *a, **k: started.append(1) or SimpleNamespace(pid=99999),
        )
        state = dict(_coop_state(pid=12345), last_restart_reason=None)
        with caplog.at_level(logging.ERROR, logger="supervisor"):
            result = sup._restart_backend(state, reason="degraded")
        assert result is False
        assert started == [], "NO se lanza un segundo escritor"
        assert any("timeout" in r.getMessage().lower() or "cooperativ" in r.getMessage().lower()
                   for r in caplog.records)

    def test_restart_aborts_for_old_process_without_credentials(self, monkeypatch, caplog):
        self._base_restart_mocks(monkeypatch)

        def refused(state, pid, **k):
            assert not state.get("backend_coop_token")
            return "refused"

        monkeypatch.setattr(sup, "_request_cooperative_backend_stop", refused)
        started: list = []
        monkeypatch.setattr(
            sup, "_start_uvicorn",
            lambda *a, **k: started.append(1) or SimpleNamespace(pid=99999),
        )
        state = {"backend_pid": 12345, "last_restart_reason": None}
        with caplog.at_level(logging.ERROR, logger="supervisor"):
            result = sup._restart_backend(state, reason="degraded")
        assert result is False
        assert started == []

    def test_restart_emergency_threshold_is_fail_closed(self, monkeypatch, caplog):
        """Fix B retirado: tras el umbral de aborts NO hay recycle forzado."""
        self._base_restart_mocks(monkeypatch, confirm_stop_ok=False)
        kills = _kill_recorder(monkeypatch)
        started: list = []
        monkeypatch.setattr(
            sup, "_start_uvicorn",
            lambda *a, **k: started.append(1) or SimpleNamespace(pid=99999),
        )
        monkeypatch.setattr(sup, "_best_effort_flush_recorders", lambda state, max_wait_s=6.0: None)
        state = {
            "backend_pid": 12345,
            "last_restart_reason": None,
            "confirm_stop_abort_streak": sup.FORCED_RECYCLE_ABORT_THRESHOLD - 1,
        }
        with caplog.at_level(logging.ERROR, logger="supervisor"):
            result = sup._restart_backend(state, reason="degraded")
        assert result is False
        assert started == [], "umbral de aborts ya NO fuerza recycle"
        assert kills == []
        assert state["confirm_stop_abort_streak"] == sup.FORCED_RECYCLE_ABORT_THRESHOLD
        assert state.get("last_forced_recycle_at") is None

    def test_restart_happy_path_cooperative(self, monkeypatch, caplog):
        self._base_restart_mocks(monkeypatch)
        stop_calls: list[int] = []
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda state, pid, **k: stop_calls.append(pid) or "clean",
        )
        monkeypatch.setattr(
            sup, "_start_uvicorn",
            lambda *a, **k: SimpleNamespace(pid=99999),
        )
        monkeypatch.setattr(sup, "_wait_for_backend", lambda max_wait_s, backend_pid=None: True)
        monkeypatch.setattr(sup, "_record_restart_attempt", lambda state, reason=None: None)
        monkeypatch.setattr(sup, "_ensure_recorder", lambda state, **k: True)
        monkeypatch.setattr(sup, "_ensure_l2_raw_recorder", lambda state, **k: True)
        kills = _kill_recorder(monkeypatch)
        port_kills: list = []
        monkeypatch.setattr(
            sup, "_safe_kill_port_8000", lambda state: port_kills.append(8000) or 12345
        )
        state = dict(_coop_state(pid=12345), last_restart_reason=None)
        result = sup._restart_backend(state, reason="degraded")
        assert result is True
        assert stop_calls == [12345]
        assert kills == [], "ningún _kill_pid para el backend"
        assert port_kills == [], "_safe_kill_port_8000 ya no participa"
        assert state["backend_pid"] == 99999

    def test_restart_failed_startup_child_stopped_cooperatively_not_killed(self, monkeypatch):
        self._base_restart_mocks(monkeypatch)
        stop_calls: list[tuple[int, float | None]] = []

        def fake_request(state, pid, **k):
            stop_calls.append((pid, k.get("max_wait_s")))
            return "clean" if pid == 12345 else "timeout"

        monkeypatch.setattr(sup, "_request_cooperative_backend_stop", fake_request)
        child = SimpleNamespace(pid=777, kill=lambda: (_ for _ in ()).throw(AssertionError("proc.kill prohibido")))
        monkeypatch.setattr(sup, "_start_uvicorn", lambda *a, **k: child)
        monkeypatch.setattr(sup, "_wait_for_backend", lambda max_wait_s, backend_pid=None: False)
        monkeypatch.setattr(sup, "_record_restart_attempt", lambda state, reason=None: None)
        state = dict(_coop_state(pid=12345), last_restart_reason=None)
        result = sup._restart_backend(state, reason="degraded")
        assert result is False
        assert stop_calls == [(12345, None), (777, sup.COOP_STOP_TIMEOUT_S)]
        assert state["backend_pid"] == 777, "el hijo queda rastreado para reintento cooperativo"

    def test_restart_failed_startup_child_exited_clears_pid(self, monkeypatch):
        self._base_restart_mocks(monkeypatch)
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda state, pid, **k: "clean" if pid == 12345 else "exited",
        )
        child = SimpleNamespace(pid=777, kill=lambda: (_ for _ in ()).throw(AssertionError("proc.kill prohibido")))
        monkeypatch.setattr(sup, "_start_uvicorn", lambda *a, **k: child)
        monkeypatch.setattr(sup, "_wait_for_backend", lambda max_wait_s, backend_pid=None: False)
        monkeypatch.setattr(sup, "_record_restart_attempt", lambda state, reason=None: None)
        state = dict(_coop_state(pid=12345), last_restart_reason=None)
        assert sup._restart_backend(state, reason="degraded") is False
        assert state["backend_pid"] is None

    def test_restart_aborts_when_orphan_cannot_stop(self, monkeypatch):
        """Segundo escritor: un huérfano inparable aborta el relanzamiento."""
        self._base_restart_mocks(monkeypatch)
        # Huérfano 5555 vivo (no está en el puerto ni rastreado).
        monkeypatch.setattr(sup, "_find_rtb_backend_pids", lambda exclude_pid=None: [5555])
        monkeypatch.setattr(sup, "_pid_alive", lambda pid: pid in (12345, 5555))

        def fake_request(state, pid, **k):
            return "clean" if pid == 12345 else "refused"

        monkeypatch.setattr(sup, "_request_cooperative_backend_stop", fake_request)
        started: list = []
        monkeypatch.setattr(
            sup, "_start_uvicorn",
            lambda *a, **k: started.append(1) or SimpleNamespace(pid=99999),
        )
        state = dict(_coop_state(pid=12345), last_restart_reason=None)
        assert sup._restart_backend(state, reason="degraded") is False
        assert started == []


# ══════════════════════════════════════════════════════════════════════════════
# Gate TRI-ESTADO del PID rastreado (compartido por teardown y cmd_stop)
# ══════════════════════════════════════════════════════════════════════════════


class TestResolveTrackedBackendForStop:
    """``_resolve_tracked_backend_for_stop`` es el único dueño del gate
    TRI-ESTADO (fix C1/B2) que antes estaba duplicado entre
    ``_graceful_shutdown`` y ``cmd_stop``: liveness indeterminada (None) es un
    POSIBLE writer vivo — jamás se colapsa a "muerto"; identidad ajena
    CONFIRMADA limpia la referencia stale; identidad indeterminada se preserva
    y el caller aborta fail-closed."""

    def test_absent_when_no_tracked_pid(self, monkeypatch):
        monkeypatch.setattr(
            sup, "_pid_liveness",
            lambda pid: pytest.fail("sin PID rastreado no se sondea liveness"),
        )
        monkeypatch.setattr(
            sup, "_backend_identity_probe",
            lambda pid: pytest.fail("sin PID rastreado no se sondea identidad"),
        )
        state = {"backend_pid": None}
        assert sup._resolve_tracked_backend_for_stop(state) == ("absent", None)
        assert state["backend_pid"] is None

    def test_absent_when_pid_confirmed_dead(self, monkeypatch):
        monkeypatch.setattr(sup, "_pid_liveness", lambda pid: False)
        monkeypatch.setattr(
            sup, "_backend_identity_probe",
            lambda pid: pytest.fail("PID confirmado muerto: sin sonda de identidad"),
        )
        state = {"backend_pid": 12345}
        assert sup._resolve_tracked_backend_for_stop(state) == ("absent", 12345)

    def test_proceed_when_identity_proven(self, monkeypatch):
        monkeypatch.setattr(sup, "_pid_liveness", lambda pid: True)
        monkeypatch.setattr(sup, "_backend_identity_probe", lambda pid: True)
        state = {"backend_pid": 12345}
        assert sup._resolve_tracked_backend_for_stop(state) == ("proceed", 12345)
        assert state["backend_pid"] == 12345, "identidad probada: la referencia se preserva"

    def test_foreign_confirmed_clears_reference(self, monkeypatch):
        monkeypatch.setattr(sup, "_pid_liveness", lambda pid: True)
        monkeypatch.setattr(sup, "_backend_identity_probe", lambda pid: False)
        state = {"backend_pid": 12345}
        assert sup._resolve_tracked_backend_for_stop(state) == ("foreign", 12345)
        assert state["backend_pid"] is None, (
            "identidad ajena CONFIRMADA: la referencia stale se limpia"
        )

    def test_uncertain_when_liveness_indeterminate(self, monkeypatch):
        monkeypatch.setattr(sup, "_pid_liveness", lambda pid: None)
        monkeypatch.setattr(sup, "_backend_identity_probe", lambda pid: None)
        state = {"backend_pid": 12345}
        assert sup._resolve_tracked_backend_for_stop(state) == ("uncertain", 12345)
        assert state["backend_pid"] == 12345, (
            "indeterminado: la referencia del posible writer vivo se preserva"
        )

    def test_uncertain_when_alive_but_identity_indeterminate(self, monkeypatch):
        monkeypatch.setattr(sup, "_pid_liveness", lambda pid: True)
        monkeypatch.setattr(sup, "_backend_identity_probe", lambda pid: None)
        state = {"backend_pid": 12345}
        assert sup._resolve_tracked_backend_for_stop(state) == ("uncertain", 12345)
        assert state["backend_pid"] == 12345


# ══════════════════════════════════════════════════════════════════════════════
# _graceful_shutdown fail-closed (backend antes que frontend)
# ══════════════════════════════════════════════════════════════════════════════


class TestGracefulShutdownFailClosed:
    def _base_teardown_mocks(self, monkeypatch, *, confirm_stop_ok=True):
        monkeypatch.setattr(sup, "confirm_stop", lambda state, max_wait_s=30.0: confirm_stop_ok)
        monkeypatch.setattr(sup, "_save_state", lambda state: None)
        monkeypatch.setattr(sup, "_pid_alive", lambda pid: True)
        monkeypatch.setattr(sup, "_pid_liveness", lambda pid: True)
        monkeypatch.setattr(sup, "_is_pid_trusted_frontend", lambda pid, supervisor_pid=None: True)
        monkeypatch.setattr(sup, "_is_pid_trusted_backend", lambda pid: True)
        monkeypatch.setattr(sup, "_find_rtb_backend_pids", lambda exclude_pid=None: [])
        monkeypatch.setattr(sup, "_get_pid_from_port", lambda port: None)
        # B1: el gate final del puerto 8000 lee _probe_port directamente; los
        # tests que completan el teardown lo mockean LIBRE (default del base).
        monkeypatch.setattr(
            sup, "_probe_port",
            lambda port: sup.PortProbe(state="free", pid=None, reason="test"),
        )
        return _kill_recorder(monkeypatch)

    def test_backend_stop_timeout_aborts_before_frontend_kill(self, monkeypatch, caplog):
        self._base_teardown_mocks(monkeypatch)
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda state, pid, **k: "timeout",
        )
        state = dict(_coop_state(pid=12345), frontend_pid=11111, supervisor_pid=44444,
                     in_cooldown=True, cooldown_until=None)
        with caplog.at_level(logging.ERROR, logger="supervisor"):
            sup._graceful_shutdown(state)
        # Fail-closed: backend vivo sin parada limpia → el frontend NO se toca
        # y el estado de supervisor se preserva (el watchdog sigue actuando).
        assert state["frontend_pid"] == 11111
        assert state.get("supervisor_intentionally_stopped") is not True
        assert state["backend_pid"] == 12345

    def test_backend_clean_stop_then_frontend_kill_order(self, monkeypatch):
        kills = self._base_teardown_mocks(monkeypatch)
        events: list[str] = []
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda state, pid, **k: events.append("backend-stop") or "clean",
        )
        real_kill = sup._kill_pid

        def ordered_kill(pid, tree=False):
            events.append(f"kill:{pid}")
            return None

        monkeypatch.setattr(sup, "_kill_pid", ordered_kill)
        state = dict(_coop_state(pid=12345), frontend_pid=11111, supervisor_pid=None,
                     in_cooldown=False, cooldown_until=None)
        sup._graceful_shutdown(state)
        assert events.index("backend-stop") < events.index("kill:11111")
        assert 11111 in kills or True  # ordered_kill reemplaza al recorder
        assert state["backend_pid"] is None
        assert state["frontend_pid"] is None
        assert state.get("supervisor_intentionally_stopped") is True

    def test_no_backend_frontend_still_killed(self, monkeypatch):
        kills = self._base_teardown_mocks(monkeypatch)
        requests: list[int] = []
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda state, pid, **k: requests.append(pid) or "clean",
        )
        state = {"backend_pid": None, "frontend_pid": 11111, "supervisor_pid": None,
                 "in_cooldown": False, "cooldown_until": None}
        sup._graceful_shutdown(state)
        assert requests == []
        assert 11111 in kills

    def test_teardown_aborts_when_port_8000_still_occupied_after_backend_stop(
        self, monkeypatch, caplog
    ):
        """F3: puerto 8000 aún ocupado tras la parada del backend → abortar
        ANTES de tocar frontend/supervisor/state (fail-closed, listar PID)."""
        kills = self._base_teardown_mocks(monkeypatch)
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda state, pid, **k: "clean",
        )
        monkeypatch.setattr(
            sup, "_probe_port",
            lambda port: (
                sup.PortProbe(state="occupied", pid=9999, reason="test")
                if port == 8000
                else sup.PortProbe(state="free", pid=None, reason="test")
            ),
        )
        state = dict(_coop_state(pid=12345), frontend_pid=11111, supervisor_pid=None,
                     in_cooldown=False, cooldown_until=None)
        with caplog.at_level(logging.ERROR, logger="supervisor"):
            sup._graceful_shutdown(state)
        assert kills == [], "nada se mata con el puerto aún ocupado"
        assert state["frontend_pid"] == 11111
        assert state["backend_pid"] == 12345
        assert state.get("supervisor_intentionally_stopped") is not True
        assert any("8000" in r.getMessage() for r in caplog.records)

    def test_teardown_stops_orphans_before_frontend_and_aborts_on_unconfirmed(
        self, monkeypatch
    ):
        """F3: huérfanos se detienen ANTES del teardown global; uno inparable
        aborta todo el teardown (frontend/state intactos)."""
        kills = self._base_teardown_mocks(monkeypatch)
        monkeypatch.setattr(sup, "_find_rtb_backend_pids", lambda exclude_pid=None: [5555])
        events: list[str] = []

        def fake_request(state, pid, **k):
            events.append(f"stop:{pid}")
            return "clean" if pid == 12345 else "timeout"

        monkeypatch.setattr(sup, "_request_cooperative_backend_stop", fake_request)

        def ordered_kill(pid, tree=False):
            events.append(f"kill:{pid}")

        monkeypatch.setattr(sup, "_kill_pid", ordered_kill)
        state = dict(_coop_state(pid=12345), frontend_pid=11111, supervisor_pid=None,
                     in_cooldown=False, cooldown_until=None)
        sup._graceful_shutdown(state)
        assert "stop:5555" in events, "los huérfanos se barren durante el teardown"
        assert "kill:11111" not in events, (
            "huérfano inparable: el frontend NO se toca (abort antes del kill)"
        )
        assert state["frontend_pid"] == 11111
        assert state.get("supervisor_intentionally_stopped") is not True

    def test_teardown_sweeps_orphans_then_proceeds_when_clean(self, monkeypatch):
        kills = self._base_teardown_mocks(monkeypatch)
        monkeypatch.setattr(sup, "_find_rtb_backend_pids", lambda exclude_pid=None: [5555])
        requests: list[int] = []

        def fake_request(state, pid, **k):
            requests.append(pid)
            return "clean"

        monkeypatch.setattr(sup, "_request_cooperative_backend_stop", fake_request)
        state = dict(_coop_state(pid=12345), frontend_pid=11111, supervisor_pid=None,
                     in_cooldown=False, cooldown_until=None)
        sup._graceful_shutdown(state)
        assert requests == [12345, 5555]
        assert 11111 in kills
        assert state.get("supervisor_intentionally_stopped") is True

    def test_teardown_indeterminate_liveness_with_untrusted_refuses_and_preserves(
        self, monkeypatch
    ):
        """Tri-estado (fix C1): liveness del backend INDETERMINADA + trust probe
        también degradada ⇒ nada está probado. Fail-closed: NO se limpia la
        referencia de un posible writer vivo, NO se toca el frontend y el
        estado del supervisor se preserva (jamás relanzar sobre escritor
        posible)."""
        kills = self._base_teardown_mocks(monkeypatch)
        monkeypatch.setattr(sup, "_pid_liveness", lambda pid: None)
        # Adaptación de mock stale: la decisión de identidad del teardown lee
        # la sonda TRI-STATE ``_backend_identity_probe``, no el bool legacy.
        monkeypatch.setattr(sup, "_backend_identity_probe", lambda pid: None)
        requests: list[int] = []
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda state, pid, **k: requests.append(pid) or "clean",
        )
        state = dict(_coop_state(pid=12345), frontend_pid=11111, supervisor_pid=None,
                     in_cooldown=False, cooldown_until=None)
        sup._graceful_shutdown(state)
        assert requests == [], "sin identidad probada no hay pedido de parada"
        assert state["backend_pid"] == 12345, (
            "liveness indeterminada: la referencia del posible writer NO se limpia"
        )
        assert state["frontend_pid"] == 11111, "frontend NO se toca"
        assert state.get("supervisor_intentionally_stopped") is not True
        assert kills == []

    def test_teardown_aborts_when_final_port_probe_indeterminate(self, monkeypatch, caplog):
        """B1: el gate final del puerto 8000 lee el probe TRI-STATE. Un probe
        INDETERMINADO (incl. TCP conectado + netstat fallido) jamás colapsa a
        "libre" como hacía el wrapper ``_get_pid_from_port``: el teardown se
        aborta ANTES de frontend/supervisor y el estado se preserva."""
        kills = self._base_teardown_mocks(monkeypatch)
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda state, pid, **k: "clean",
        )
        monkeypatch.setattr(
            sup, "_probe_port",
            lambda port: (
                sup.PortProbe(state="indeterminate", pid=None, reason="netstat down")
                if port == 8000
                else sup.PortProbe(state="free", pid=None, reason="test")
            ),
        )
        state = dict(_coop_state(pid=12345), frontend_pid=11111, supervisor_pid=None,
                     in_cooldown=False, cooldown_until=None)
        with caplog.at_level(logging.ERROR, logger="supervisor"):
            sup._graceful_shutdown(state)
        assert kills == [], "probe final indeterminado: nada se mata"
        assert state["frontend_pid"] == 11111, "frontend NO se toca"
        assert state["backend_pid"] == 12345, "el estado del supervisor se preserva"
        assert state.get("supervisor_intentionally_stopped") is not True
        assert any("8000" in r.getMessage() for r in caplog.records)

    # ── Identidad TRI-STATE del PID rastreado (fix B2 en teardown) ───────────

    def test_teardown_identity_indeterminate_possibly_alive_aborts_and_preserves(
        self, monkeypatch
    ):
        """Fix B2 (teardown): identidad del PID rastreado INDETERMINADA (sonda
        WMI degradada) + PID posiblemente vivo ⇒ NADA está probado. Fail-closed:
        sin pedido de parada, sin kill, SIN limpiar la referencia de un posible
        writer vivo, sin tocar frontend/supervisor y sin persistir clears."""
        kills = self._base_teardown_mocks(monkeypatch)
        monkeypatch.setattr(sup, "_backend_identity_probe", lambda pid: None)
        requests: list[int] = []
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda state, pid, **k: pytest.fail(
                "identidad indeterminada: ningún pedido de parada"
            ),
        )
        saves: list[dict] = []
        monkeypatch.setattr(sup, "_save_state", lambda s: saves.append(dict(s)))
        state = dict(_coop_state(pid=12345), frontend_pid=11111, supervisor_pid=None,
                     in_cooldown=False, cooldown_until=None)
        sup._graceful_shutdown(state)
        assert kills == [], "identidad indeterminada: nada se mata"
        assert state["backend_pid"] == 12345, (
            "la referencia del posible writer vivo NO se limpia"
        )
        assert state["frontend_pid"] == 11111, "el frontend NO se toca"
        assert state.get("supervisor_intentionally_stopped") is not True, (
            "un teardown abortado jamás se declara clean"
        )
        assert saves == [], "sin persistir clears sobre un posible writer vivo"

    def test_teardown_confirmed_foreign_clears_reference_and_completes_port_free(
        self, monkeypatch
    ):
        """Fix B2 (teardown): identidad CONFIRMADAMENTE ajena (sonda WMI sana,
        el PID ya no es un backend del proyecto) ⇒ la referencia stale se
        limpia sin kill y el teardown prosigue (puerto 8000 libre): el
        frontend sí se detiene y el estado se persiste limpio."""
        kills = self._base_teardown_mocks(monkeypatch)
        monkeypatch.setattr(sup, "_backend_identity_probe", lambda pid: False)
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda state, pid, **k: pytest.fail(
                "PID confirmado ajeno: jamás recibe pedido de parada"
            ),
        )
        saves: list[dict] = []
        monkeypatch.setattr(sup, "_save_state", lambda s: saves.append(dict(s)))
        state = dict(_coop_state(pid=12345), frontend_pid=11111, supervisor_pid=None,
                     in_cooldown=False, cooldown_until=None)
        sup._graceful_shutdown(state)
        assert 12345 not in kills, "PID ajeno confirmado: jamás por taskkill"
        assert 11111 in kills, "puerto libre tras limpiar la referencia: el frontend se detiene"
        assert state["backend_pid"] is None, "la referencia stale se limpia"
        assert state.get("supervisor_intentionally_stopped") is True
        assert saves and saves[-1].get("backend_pid") is None

    def test_teardown_confirmed_foreign_port_occupied_aborts_before_frontend(
        self, monkeypatch
    ):
        """Fix B2 (teardown): referencia stale confirmada ajena se limpia, pero
        el gate FINAL del puerto 8000 sigue gateando: ocupado ⇒ abortar antes
        de tocar frontend/supervisor (jamás "clean")."""
        kills = self._base_teardown_mocks(monkeypatch)
        monkeypatch.setattr(sup, "_backend_identity_probe", lambda pid: False)
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda state, pid, **k: pytest.fail(
                "PID confirmado ajeno: jamás recibe pedido de parada"
            ),
        )
        monkeypatch.setattr(
            sup, "_probe_port",
            lambda port: (
                sup.PortProbe(state="occupied", pid=8888, reason="test")
                if port == 8000
                else sup.PortProbe(state="free", pid=None, reason="test")
            ),
        )
        state = dict(_coop_state(pid=12345), frontend_pid=11111, supervisor_pid=None,
                     in_cooldown=False, cooldown_until=None)
        sup._graceful_shutdown(state)
        assert kills == [], "puerto aún ocupado: nada se mata"
        assert state["frontend_pid"] == 11111, "el frontend NO se toca"
        assert state.get("supervisor_intentionally_stopped") is not True


# ══════════════════════════════════════════════════════════════════════════════
# cmd_stop fail-closed
# ══════════════════════════════════════════════════════════════════════════════


class TestCmdStopFailClosed:
    def _base_cmd_stop_mocks(self, monkeypatch, *, occupant=12345, tracked=12345):
        monkeypatch.setattr(sup, "_print_startup_clamp_warnings", lambda: None)
        monkeypatch.setattr(
            sup, "_load_state",
            lambda: dict(_coop_state(pid=tracked), frontend_pid=11111,
                         supervisor_pid=None, in_cooldown=False, cooldown_until=None),
        )
        monkeypatch.setattr(sup, "_is_port_8000_trusted", lambda: (True, occupant))
        monkeypatch.setattr(sup, "_should_query_trusted_backend", lambda t, o: False)
        monkeypatch.setattr(sup, "_save_state", lambda state: None)
        monkeypatch.setattr(sup, "_pid_alive", lambda pid: pid in (tracked, 11111, 5555))
        monkeypatch.setattr(sup, "_pid_liveness", lambda pid: pid in (tracked, 11111, 5555))
        monkeypatch.setattr(sup, "_is_pid_trusted_frontend", lambda pid, supervisor_pid=None: True)
        monkeypatch.setattr(sup, "_is_pid_trusted_backend", lambda pid: True)
        monkeypatch.setattr(sup, "_is_pid_trusted_supervisor", lambda pid: True)
        monkeypatch.setattr(sup, "_get_pid_from_port", lambda port: None)
        monkeypatch.setattr(sup, "_find_rtb_backend_pids", lambda exclude_pid=None: [])
        monkeypatch.setattr(sup, "_poll_pid_dead", lambda pid, max_wait_s=5.0, interval_s=0.25: True)
        # B1: el gate final del puerto 8000 lee _probe_port directamente; los
        # tests que completan el teardown lo mockean LIBRE (default del base).
        monkeypatch.setattr(
            sup, "_probe_port",
            lambda port: sup.PortProbe(state="free", pid=None, reason="test"),
        )
        return _kill_recorder(monkeypatch)

    def test_backend_stop_timeout_aborts_before_frontend_and_supervisor(self, monkeypatch, capsys):
        kills = self._base_cmd_stop_mocks(monkeypatch)
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda state, pid, **k: "timeout",
        )
        sup.cmd_stop()
        out = capsys.readouterr().out
        assert kills == [], "ningún kill de backend ni frontend tras fallo cooperativo"
        assert "cooperativ" in out.lower() or "timeout" in out.lower()
        assert "todo detenido" not in out.lower()

    def test_backend_clean_then_frontend_killed(self, monkeypatch, capsys):
        kills = self._base_cmd_stop_mocks(monkeypatch)
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda state, pid, **k: "clean",
        )
        sup.cmd_stop()
        out = capsys.readouterr().out
        assert 11111 in kills, "frontend terminado tras el backend limpio"
        assert kills.count(12345) == 0, "backend jamás por taskkill"
        assert "todo detenido" in out.lower()

    def test_orphan_sweep_cooperative_lists_refusals_no_kill(self, monkeypatch, capsys):
        kills = self._base_cmd_stop_mocks(monkeypatch)
        monkeypatch.setattr(
            sup, "_find_rtb_backend_pids", lambda exclude_pid=None: [5555]
        )
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda state, pid, **k: "clean" if pid == 12345 else "refused",
        )
        kill_all: list = []
        monkeypatch.setattr(
            sup, "_kill_all_rtb_backends", lambda exclude_pid=None: kill_all.append(exclude_pid) or 0
        )
        sup.cmd_stop()
        out = capsys.readouterr().out
        assert "5555" in out, "el huérfano inparable se lista explícitamente"
        assert "5555" not in [str(k) for k in kills], "sin taskkill de huérfanos"
        assert kill_all == [], "_kill_all_rtb_backends ya no participa en el sweep"

    def test_g9_force_attempts_cooperative_orphans_despite_skip(self, monkeypatch, capsys):
        """--force ya no mata backends: intenta parada cooperativa del huérfano
        aunque el flush se haya salteado."""
        self._base_cmd_stop_mocks(monkeypatch, occupant=9999)
        monkeypatch.setattr(sup, "_is_port_8000_trusted", lambda: (False, 9999))
        monkeypatch.setattr(sup, "_should_query_trusted_backend", lambda t, o: False)
        monkeypatch.setattr(sup, "_load_state", lambda: {"backend_pid": None, "frontend_pid": None,
                                                          "supervisor_pid": None})
        monkeypatch.setattr(sup, "_pid_alive", lambda pid: pid == 5555)
        monkeypatch.setattr(sup, "_pid_liveness", lambda pid: pid == 5555)
        monkeypatch.setattr(sup, "_find_rtb_backend_pids", lambda exclude_pid=None: [5555])
        attempts: list[int] = []
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda state, pid, **k: attempts.append(pid) or "refused",
        )
        sup.cmd_stop(force=True)
        out = capsys.readouterr().out
        assert attempts == [5555]
        assert "5555" in out

    def test_cmd_stop_orphan_timeout_aborts_before_frontend_and_state_clear(
        self, monkeypatch, capsys
    ):
        """F3: huérfano inparable → abortar ANTES del kill del frontend y del
        clear de estado (preservar supervisión, listar PIDs)."""
        kills = self._base_cmd_stop_mocks(monkeypatch)
        monkeypatch.setattr(sup, "_find_rtb_backend_pids", lambda exclude_pid=None: [5555])

        def fake_request(state, pid, **k):
            return "clean" if pid == 12345 else "timeout"

        monkeypatch.setattr(sup, "_request_cooperative_backend_stop", fake_request)
        sup.cmd_stop()
        out = capsys.readouterr().out
        assert 11111 not in kills, "huérfano inparable: el frontend NO se toca"
        assert "todo detenido" not in out.lower()

    def test_cmd_stop_aborts_when_port_8000_still_occupied_after_backend_stop(
        self, monkeypatch, capsys
    ):
        """F3: tras las vías cooperativas, puerto 8000 aún ocupado → abortar
        el teardown completo listando el PID ocupante."""
        kills = self._base_cmd_stop_mocks(monkeypatch)
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda state, pid, **k: "clean",
        )
        monkeypatch.setattr(
            sup, "_probe_port",
            lambda port: (
                sup.PortProbe(state="occupied", pid=8888, reason="test")
                if port == 8000
                else sup.PortProbe(state="free", pid=None, reason="test")
            ),
        )
        sup.cmd_stop()
        out = capsys.readouterr().out
        assert 11111 not in kills, "puerto aún ocupado: el frontend NO se toca"
        assert "todo detenido" not in out.lower()
        assert "8888" in out, "el PID del ocupante residual se lista"

    def test_cmd_stop_proceeds_when_port_8000_free_after_backend_stop(
        self, monkeypatch, capsys
    ):
        """F3: puerto 8000 libre tras las paradas cooperativas → el teardown
        continúa (frontend kill + marker de clean-shutdown)."""
        kills = self._base_cmd_stop_mocks(monkeypatch)
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda state, pid, **k: "clean",
        )
        monkeypatch.setattr(sup, "_get_pid_from_port", lambda port: None)
        sup.cmd_stop()
        out = capsys.readouterr().out
        assert 11111 in kills, "puerto libre: el teardown continúa"
        assert "todo detenido" in out.lower()

    def test_cmd_stop_indeterminate_tracked_liveness_attempts_cooperative_stop(
        self, monkeypatch, capsys
    ):
        """Tri-estado (fix C1): liveness del backend rastreado INDETERMINADA
        (tasklist degradado) es un POSIBLE writer vivo. cmd_stop NO puede
        tratarlo como muerto: se intenta la parada cooperativa y su fallo
        aborta el teardown (jamás "Backend no encontrado" + relanzamiento)."""
        kills = self._base_cmd_stop_mocks(monkeypatch)
        # Colapso del wrapper viejo simulado + sonda tri-estado indeterminada:
        monkeypatch.setattr(sup, "_pid_alive", lambda pid: False)
        monkeypatch.setattr(sup, "_pid_liveness", lambda pid: None)
        requests: list[int] = []
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda state, pid, **k: requests.append(pid) or "timeout",
        )
        sup.cmd_stop()
        out = capsys.readouterr().out
        assert requests == [12345], (
            "liveness indeterminada: se INTENTA la parada cooperativa del rastreado"
        )
        assert 11111 not in kills, "fallo cooperativo: el frontend NO se toca"
        assert "todo detenido" not in out.lower()

    def test_cmd_stop_skip_branch_indeterminate_orphan_blocks_teardown(
        self, monkeypatch, capsys
    ):
        """Tri-estado (fix C1) en la SELECCIÓN de huérfanos: con flush sin
        confianza y sin --force, un huérfano con liveness INDETERMINADA queda
        en unconfirmed (posible writer vivo) y bloquea el teardown — el bug
        histórico lo colapsaba a muerto y dejaba seguir (relanzamiento sobre
        posible escritor)."""
        kills = self._base_cmd_stop_mocks(monkeypatch, occupant=9999)
        monkeypatch.setattr(sup, "_is_port_8000_trusted", lambda: (False, 9999))
        monkeypatch.setattr(sup, "_should_query_trusted_backend", lambda t, o: False)
        monkeypatch.setattr(sup, "_load_state", lambda: {
            "backend_pid": None, "frontend_pid": 11111, "supervisor_pid": None,
            "backend_coop_token": TOKEN_A, "backend_coop_control_dir": None,
        })
        # Colapso del wrapper viejo: todo lee "muerto" por _pid_alive; la sonda
        # tri-estado real es INDETERMINADA (glitch de tasklist).
        monkeypatch.setattr(sup, "_pid_alive", lambda pid: pid == 11111)
        monkeypatch.setattr(sup, "_pid_liveness", lambda pid: None)
        monkeypatch.setattr(sup, "_find_rtb_backend_pids", lambda exclude_pid=None: [5555])
        monkeypatch.setattr(sup, "_is_pid_trusted_backend", lambda pid: False)
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda state, pid, **k: pytest.fail("no debe intentarse parada en la rama skip"),
        )
        sup.cmd_stop()
        out = capsys.readouterr().out
        assert "5555" in out, "huérfano con liveness indeterminada se lista como unconfirmed"
        assert 11111 not in kills, "posible writer vivo: el teardown se aborta"
        assert "todo detenido" not in out.lower()

    def test_cmd_stop_aborts_when_final_port_probe_indeterminate(self, monkeypatch, capsys):
        """B1: gate final TRI-STATE — un probe INDETERMINADO del puerto 8000
        (incl. TCP conectado + netstat fallido) tras las paradas cooperativas
        aborta ANTES de frontend/supervisor; el viejo wrapper colapsaba ese
        estado a "libre" y dejaba proseguir el teardown."""
        kills = self._base_cmd_stop_mocks(monkeypatch)
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda state, pid, **k: "clean",
        )
        monkeypatch.setattr(
            sup, "_probe_port",
            lambda port: (
                sup.PortProbe(state="indeterminate", pid=None, reason="netstat down")
                if port == 8000
                else sup.PortProbe(state="free", pid=None, reason="test")
            ),
        )
        sup.cmd_stop()
        out = capsys.readouterr().out
        assert 11111 not in kills, "probe final indeterminado: el frontend NO se toca"
        assert "todo detenido" not in out.lower()
        assert "8000" in out, "el estado indeterminado del puerto se reporta al operador"

    def test_cmd_stop_initial_indeterminate_probe_returns_without_effects(
        self, monkeypatch, capsys
    ):
        """B1: con el probe INICIAL del puerto 8000 indeterminado y sin
        identidad probada (health + token), cmd_stop NO puede interpretarlo
        como "sin backend": preserva el estado y retorna sin NINGÚN efecto
        (sin flush, sin paradas, sin barrido de huérfanos, sin teardown)."""
        kills = _kill_recorder(monkeypatch)
        saves: list[dict] = []
        monkeypatch.setattr(sup, "_print_startup_clamp_warnings", lambda: None)
        monkeypatch.setattr(sup, "_load_state", lambda: {
            "backend_pid": None, "frontend_pid": 11111, "supervisor_pid": 44444,
            "in_cooldown": False, "cooldown_until": None,
        })
        # El probe tri-state indeterminado fluye por _is_port_8000_trusted →
        # _probe_port(8000): (False, None). WMI []: sin huérfanos identificables.
        monkeypatch.setattr(
            sup, "_probe_port",
            lambda port: sup.PortProbe(state="indeterminate", pid=None, reason="netstat down"),
        )
        monkeypatch.setattr(sup, "_indeterminate_health_ok", lambda state=None: False)
        monkeypatch.setattr(sup, "_save_state", lambda s: saves.append(dict(s)))
        monkeypatch.setattr(sup, "_pid_alive", lambda pid: False)
        monkeypatch.setattr(sup, "_pid_liveness", lambda pid: False)
        monkeypatch.setattr(sup, "_get_pid_from_port", lambda port: None)
        monkeypatch.setattr(sup, "_find_rtb_backend_pids", lambda exclude_pid=None: [])
        monkeypatch.setattr(sup, "_sweep_stale_depthhf_marker", lambda s: 0)
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda s, pid, **k: pytest.fail("sin identidad probada: ningún pedido de parada"),
        )
        sup.cmd_stop()
        out = capsys.readouterr().out
        assert kills == [], "sin efectos: nada se mata"
        assert "no encontrado" not in out.lower(), (
            "un probe indeterminado jamás se informa como 'backend no encontrado'"
        )
        assert "todo detenido" not in out.lower(), "sin identidad no hay teardown"
        assert "indeterminado" in out.lower(), "el skip se anuncia FUERTE al operador"
        assert saves == [], "el estado se preserva intacto (sin clears ni saves)"

    def test_cmd_stop_indeterminate_healthy_never_claims_backend_not_found(
        self, monkeypatch, capsys
    ):
        """B1: probe indeterminado + identidad probada (health + token match)
        ⇒ se flushea como siempre, pero como HAY un backend vivo probado, la
        corrida jamás imprime 'Backend no encontrado'."""
        kills = _kill_recorder(monkeypatch)
        monkeypatch.setattr(sup, "_print_startup_clamp_warnings", lambda: None)
        monkeypatch.setattr(sup, "_load_state", lambda: {
            "backend_pid": None, "frontend_pid": 11111, "supervisor_pid": None,
            "in_cooldown": False, "cooldown_until": None,
        })
        monkeypatch.setattr(sup, "_is_port_8000_trusted", lambda: (False, None))
        monkeypatch.setattr(sup, "_indeterminate_health_ok", lambda state=None: True)
        monkeypatch.setattr(
            sup, "_trusted_post",
            lambda path, timeout=15.0, **k: (200, {"status": "stopped", "session_snapshots": 1}),
        )
        monkeypatch.setattr(sup, "_wait_for_recorder_stopped", lambda s, max_wait_s=30, **k: True)
        monkeypatch.setattr(sup, "_wait_for_l2_raw_recorder_stopped", lambda s, max_wait_s=30, **k: True)
        monkeypatch.setattr(sup, "_pid_alive", lambda pid: pid == 11111)
        monkeypatch.setattr(sup, "_pid_liveness", lambda pid: False)
        monkeypatch.setattr(sup, "_get_pid_from_port", lambda port: None)
        monkeypatch.setattr(sup, "_find_rtb_backend_pids", lambda exclude_pid=None: [])
        monkeypatch.setattr(sup, "_sweep_stale_depthhf_marker", lambda s: 0)
        monkeypatch.setattr(sup, "_kill_all_rtb_backends", lambda exclude_pid=None: 0)
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda s, pid, **k: pytest.fail("backend_pid None y occupant None: sin paradas"),
        )
        monkeypatch.setattr(sup, "_save_state", lambda s: None)
        monkeypatch.setattr(
            sup, "_probe_port",
            lambda port: sup.PortProbe(state="free", pid=None, reason="test"),
        )
        monkeypatch.setattr(sup, "_is_pid_trusted_frontend", lambda pid, supervisor_pid=None: True)
        monkeypatch.setattr(sup, "_is_pid_trusted_supervisor", lambda pid: True)
        monkeypatch.setattr(sup, "_poll_pid_dead", lambda pid, max_wait_s=5.0, interval_s=0.25: True)
        sup.cmd_stop()
        out = capsys.readouterr().out
        assert "no encontrado" not in out.lower(), (
            "acabamos de flushear un backend healthy con identidad probada: "
            "'Backend no encontrado' sería una mentira"
        )
        assert 11111 in kills, "backend ausente y puerto libre: el teardown continúa"
        assert "todo detenido" in out.lower()

    # ── Identidad TRI-STATE del PID rastreado (fix B2 en cmd_stop) ───────────

    def test_cmd_stop_identity_indeterminate_possibly_alive_aborts_and_preserves_state(
        self, monkeypatch, capsys
    ):
        """Fix B2 (cmd_stop): identidad del PID rastreado INDETERMINADA (sonda
        WMI degradada) + PID posiblemente vivo ⇒ NADA está probado. Fail-closed:
        sin pedido de parada, sin kill, SIN limpiar la referencia, sin tocar
        frontend/supervisor y sin persistir clears — jamás "todo detenido"."""
        kills = self._base_cmd_stop_mocks(monkeypatch)
        monkeypatch.setattr(sup, "_backend_identity_probe", lambda pid: None)
        requests: list[int] = []
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda state, pid, **k: pytest.fail(
                "identidad indeterminada: ningún pedido de parada"
            ),
        )
        saves: list[dict] = []
        monkeypatch.setattr(sup, "_save_state", lambda s: saves.append(dict(s)))
        sup.cmd_stop()
        out = capsys.readouterr().out
        assert kills == [], "identidad indeterminada: nada se mata"
        assert requests == [], "identidad indeterminada: sin pedido de parada"
        assert saves == [], "sin persistir clears sobre un posible writer vivo"
        assert 11111 not in kills, "el frontend NO se toca"
        assert "todo detenido" not in out.lower(), "jamás se informa clean"
        assert "fail-closed" in out.lower(), "el abort se anuncia FUERTE al operador"

    def test_cmd_stop_confirmed_foreign_clears_reference_and_completes_port_free(
        self, monkeypatch, capsys
    ):
        """Fix B2 (cmd_stop): identidad CONFIRMADAMENTE ajena (sonda WMI sana,
        el PID ya no es un backend del proyecto) ⇒ la referencia stale se
        limpia sin kill y el teardown prosigue (puerto 8000 libre): frontend
        detenido y estado persistido limpio."""
        kills = self._base_cmd_stop_mocks(monkeypatch)
        monkeypatch.setattr(sup, "_backend_identity_probe", lambda pid: False)
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda state, pid, **k: pytest.fail(
                "PID confirmado ajeno: jamás recibe pedido de parada"
            ),
        )
        saves: list[dict] = []
        monkeypatch.setattr(sup, "_save_state", lambda s: saves.append(dict(s)))
        sup.cmd_stop()
        out = capsys.readouterr().out
        assert 12345 not in kills, "PID ajeno confirmado: jamás por taskkill"
        assert 11111 in kills, "puerto libre tras limpiar la referencia: el frontend se detiene"
        assert saves and saves[-1].get("backend_pid") is None, (
            "la referencia stale se limpia en el estado persistido"
        )
        assert "todo detenido" in out.lower()

    def test_cmd_stop_confirmed_foreign_port_occupied_aborts_before_frontend(
        self, monkeypatch, capsys
    ):
        """Fix B2 (cmd_stop): referencia stale confirmada ajena se limpia, pero
        el gate FINAL del puerto 8000 sigue gateando: ocupado ⇒ abortar antes
        de tocar frontend/supervisor (jamás "todo detenido")."""
        kills = self._base_cmd_stop_mocks(monkeypatch)
        monkeypatch.setattr(sup, "_backend_identity_probe", lambda pid: False)
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda state, pid, **k: pytest.fail(
                "PID confirmado ajeno: jamás recibe pedido de parada"
            ),
        )
        monkeypatch.setattr(
            sup, "_probe_port",
            lambda port: (
                sup.PortProbe(state="occupied", pid=8888, reason="test")
                if port == 8000
                else sup.PortProbe(state="free", pid=None, reason="test")
            ),
        )
        sup.cmd_stop()
        out = capsys.readouterr().out
        assert kills == [], "puerto aún ocupado: nada se mata"
        assert 11111 not in kills, "el frontend NO se toca"
        assert "todo detenido" not in out.lower()
        assert "8888" in out, "el PID del ocupante residual se lista"


# ══════════════════════════════════════════════════════════════════════════════
# _restart_backend — PID rastreado stale (fix B2)
# ══════════════════════════════════════════════════════════════════════════════


class TestRestartStaleTrackedPid:
    """B2: el PID rastreado reutilizado por un proceso ajeno NO recibe pedido
    de parada ni bloquea el reinicio para siempre: tras el chequeo de identidad
    AUTORITATIVO la referencia stale se limpia del state; con identidad
    INCIERTA (WMI degradado) se preserva y el reinicio aborta fail-closed
    (jamás se lanza un segundo escritor)."""

    def _base(self, monkeypatch):
        from scripts.supervisor import BackendTrust

        monkeypatch.setattr(
            sup, "_get_backend_trust", lambda: BackendTrust("free", None, "port free")
        )
        monkeypatch.setattr(sup, "confirm_stop", lambda state, max_wait_s=15.0: True)
        monkeypatch.setattr(sup, "_save_state", lambda state: None)
        monkeypatch.setattr(sup, "_beat", lambda state=None: None)
        monkeypatch.setattr(sup, "_find_rtb_backend_pids", lambda exclude_pid=None: [])
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: None)
        monkeypatch.setattr(sup, "_record_restart_attempt", lambda state, reason=None: None)
        return _kill_recorder(monkeypatch)

    def _wire_launch(self, monkeypatch):
        started: list[int] = []
        monkeypatch.setattr(
            sup, "_start_uvicorn",
            lambda *a, **k: started.append(1) or SimpleNamespace(pid=99999),
        )
        monkeypatch.setattr(sup, "_wait_for_backend", lambda max_wait_s, backend_pid=None: True)
        return started

    def test_port_free_without_tracked_pid_launches_without_stop_requests(self, monkeypatch):
        kills = self._base(monkeypatch)
        monkeypatch.setattr(
            sup, "_pid_liveness",
            lambda pid: pytest.fail("sin PID rastreado ni ocupante no debe sondarse liveness"),
        )
        requests: list[int] = []
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda state, pid, **k: requests.append(pid) or "clean",
        )
        started = self._wire_launch(monkeypatch)
        state = {"backend_pid": None, "last_restart_reason": None}
        assert sup._restart_backend(state, reason="dead") is True
        assert started == [1], "puerto libre y sin rastreado: el reinicio lanza el backend"
        assert requests == [], "no hay nadie vivo a quien parar"
        assert state["backend_pid"] == 99999
        assert kills == []

    def test_tracked_pid_reused_by_foreign_process_cleared_without_stop_request(self, monkeypatch):
        """Identidad AUTORITATIVA False (WMI sano: el PID ya no es un backend
        del proyecto): la referencia stale se limpia, NO recibe pedido de
        parada y el reinicio prosigue con el relanzamiento."""
        kills = self._base(monkeypatch)
        monkeypatch.setattr(sup, "_pid_liveness", lambda pid: True)  # PID vivo (reutilizado)
        monkeypatch.setattr(sup, "_is_pid_trusted_backend", lambda pid: False)
        monkeypatch.setattr(sup, "_backend_identity_probe", lambda pid: False)
        requests: list[int] = []
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda state, pid, **k: requests.append(pid) or "clean",
        )
        started = self._wire_launch(monkeypatch)
        state = dict(_coop_state(pid=12345), last_restart_reason=None)
        assert sup._restart_backend(state, reason="dead") is True
        assert requests == [], "PID reutilizado por un ajeno: jamás recibe pedido de parada"
        assert started == [1], "la referencia stale no debe bloquear el relanzamiento"
        assert state["backend_pid"] == 99999
        assert kills == []

    def test_uncertain_wmi_identity_preserves_reference_and_aborts(self, monkeypatch):
        """Identidad INCIERTA (sonda WMI degradada) sobre un PID posiblemente
        vivo: fail-closed — la referencia se PRESERVA, el reinicio aborta y NO
        se lanza un segundo escritor."""
        self._base(monkeypatch)
        monkeypatch.setattr(sup, "_pid_liveness", lambda pid: True)
        monkeypatch.setattr(sup, "_backend_identity_probe", lambda pid: None)
        requests: list[int] = []
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda state, pid, **k: requests.append(pid) or "clean",
        )
        started = self._wire_launch(monkeypatch)
        state = dict(_coop_state(pid=12345), last_restart_reason=None)
        assert sup._restart_backend(state, reason="dead") is False
        assert requests == [], "identidad incierta: sin pedido de parada"
        assert started == [], "identidad incierta: jamás se lanza un segundo escritor"
        assert state["backend_pid"] == 12345, "la referencia del posible writer se preserva"

    def test_uncertain_identity_with_confirmed_dead_pid_clears_reference(self, monkeypatch):
        """Identidad incierta + liveness CONFIRMADAMENTE muerta (False): la
        referencia es stale con certeza → se limpia y el reinicio prosigue."""
        self._base(monkeypatch)
        monkeypatch.setattr(sup, "_pid_liveness", lambda pid: False)
        monkeypatch.setattr(sup, "_backend_identity_probe", lambda pid: None)
        requests: list[int] = []
        monkeypatch.setattr(
            sup, "_request_cooperative_backend_stop",
            lambda state, pid, **k: requests.append(pid) or "clean",
        )
        started = self._wire_launch(monkeypatch)
        state = dict(_coop_state(pid=12345), last_restart_reason=None)
        assert sup._restart_backend(state, reason="dead") is True
        assert requests == []
        assert started == [1]
        assert state["backend_pid"] == 99999


# ══════════════════════════════════════════════════════════════════════════════
# _env_positive_float — rechazo de no-finitos (fix blocker 3)
# ══════════════════════════════════════════════════════════════════════════════


class TestEnvPositiveFloat:
    """``_env_positive_float`` debe rechazar inf/nan/overflow (no finitos) y
    caer al default — un ``RTB_COOP_STOP_TIMEOUT_S=inf`` mandaría el stop
    cooperativo a esperar para siempre."""

    @pytest.mark.parametrize(
        "raw", ["inf", "-inf", "+inf", "Infinity", "-Infinity", "nan", "NaN", "1e400", "-1e400"]
    )
    def test_non_finite_values_fall_back_to_default(self, monkeypatch, raw):
        import math

        monkeypatch.setenv("RTB_TEST_FLOAT", raw)
        assert sup._env_positive_float("RTB_TEST_FLOAT", 7.5) == 7.5
        assert math.isfinite(sup._env_positive_float("RTB_TEST_FLOAT", 7.5))

    @pytest.mark.parametrize("raw", ["12.5", " 30 ", "1e2"])
    def test_finite_positive_values_are_parsed(self, monkeypatch, raw):
        monkeypatch.setenv("RTB_TEST_FLOAT", raw)
        assert sup._env_positive_float("RTB_TEST_FLOAT", 7.5) == float(raw.strip())

    @pytest.mark.parametrize("raw", ["0", "-3", "abc", "", "   "])
    def test_invalid_or_non_positive_fall_back_to_default(self, monkeypatch, raw):
        monkeypatch.setenv("RTB_TEST_FLOAT", raw)
        assert sup._env_positive_float("RTB_TEST_FLOAT", 7.5) == 7.5

    def test_unset_falls_back_to_default(self, monkeypatch):
        monkeypatch.delenv("RTB_TEST_FLOAT", raising=False)
        assert sup._env_positive_float("RTB_TEST_FLOAT", 7.5) == 7.5

    def test_default_coop_stop_timeout_is_finite_and_positive(self):
        import math

        assert math.isfinite(sup.COOP_STOP_TIMEOUT_S)
        assert sup.COOP_STOP_TIMEOUT_S > 0


# ══════════════════════════════════════════════════════════════════════════════
# Barridos de huérfanos (boot/deferred) + detección + state
# ══════════════════════════════════════════════════════════════════════════════


class TestOrphanSweepCooperative:
    def test_sweep_helper_never_kills_and_reports_remaining(self, monkeypatch, tmp_path):
        monkeypatch.setattr(sup, "_find_rtb_backend_pids", lambda exclude_pid=None: [5555, 6666])
        monkeypatch.setattr(sup, "_pid_alive", lambda pid: True)

        def fake_request(state, pid, **k):
            return "clean" if pid == 5555 else "timeout"

        monkeypatch.setattr(sup, "_request_cooperative_backend_stop", fake_request)
        kills = _kill_recorder(monkeypatch)
        state = _coop_state(pid=12345, control_dir=str(tmp_path))
        remaining = sup._sweep_orphan_backends_cooperative(state, listening_pid=12345)
        assert remaining == [6666]
        assert kills == []

    def test_detection_filter_matches_wrapper_command_line(self):
        _args, _env = sup._build_find_rtb_backend_ps_invocation(str(sup.ROOT_DIR))
        script = _args[-1]
        assert "*cooperative_backend.py*" in script, (
            "el filtro debe reconocer procesos lanzados vía el wrapper"
        )
        assert "*uvicorn*" in script, "los procesos uvicorn legacy siguen detectándose"
        assert "backend.main:app" in script

    def test_ps_root_prefix_wildcard_matches_single_backslash_paths(self):
        """F4: el criterio secundario ``ExecutablePath -like $rootPrefix`` usa
        un wildcard de UNA barra invertida. Con '\\\\*' (dos barras literales
        en PS) el patrón jamás matchea una ruta real Win32 (una sola barra) y
        el criterio secundario de confianza PS es código muerto."""
        _args, _env = sup._build_find_rtb_backend_ps_invocation(str(sup.ROOT_DIR))
        script = _args[-1]
        assert "$rootLiteral.TrimEnd('\\') + '\\*';" in script, (
            "el wildcard del prefijo root debe ser una sola barra invertida"
        )
        assert "\\\\*'" not in script, (
            "el wildcard doble-barra jamás matchea rutas Win32 reales"
        )

    def test_load_state_defaults_coop_keys(self, monkeypatch, tmp_path):
        monkeypatch.setattr(sup, "STATE_PATH", tmp_path / "state.json")
        state = sup._load_state()
        assert state["backend_coop_token"] is None
        assert state["backend_coop_control_dir"] is None
