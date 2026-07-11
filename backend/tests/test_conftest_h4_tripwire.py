"""Tests C1/W2 (JD round 1) — tripwire H4 compatible con un supervisor VIVO.

El tripwire original comparaba mtimes de los archivos REALES de producción por
test. Pero el loop del supervisor persiste su heartbeat en
``supervisor_state.json`` cada ~30 s: con un supervisor 24/7 corriendo en el
checkout, cualquier test cuyo runtime cruce un latido fallaba con una acusación
FALSA ("TRIPWIRE H4"). El fix: detectar UNA vez por sesión pytest si hay un
supervisor vivo (heartbeat fresco o PID vivo) y, si lo hay, desactivar el
tripwire para toda la sesión (el aislamiento por ``RTB_SUPERVISOR_LOGS_DIR``
sigue activo). Sin supervisor vivo, el tripwire sigue cazando escrituras de
tests a producción — ahora sobre (mtime_ns, size) y cubriendo también
``backend.log``/``frontend.log`` (W2).
"""

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import backend.tests.conftest as h4


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def _write_state(path: Path, heartbeat_at: str | None, pid: int | None) -> None:
    path.write_text(
        json.dumps(
            {
                "supervisor_pid": pid,
                "supervisor_heartbeat_pid": pid,
                "supervisor_heartbeat_at": heartbeat_at,
            }
        ),
        encoding="utf-8",
    )


def _dead_pid() -> int:
    """PID garantizado muerto: spawnear un proceso trivial y esperarlo."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait(timeout=30)
    return proc.pid


class TestLiveSupervisorDetection:
    def test_fresh_heartbeat_detects_live(self, tmp_path):
        # Latido fresco (< umbral) aunque el PID esté muerto → supervisor vivo.
        state = tmp_path / "supervisor_state.json"
        _write_state(state, _iso(datetime.now(timezone.utc)), _dead_pid())
        assert h4._live_supervisor_detected(state) is True

    def test_alive_pid_detects_live_even_with_stale_heartbeat(self, tmp_path):
        # Latido viejo pero PID vivo (este mismo proceso) → supervisor vivo.
        state = tmp_path / "supervisor_state.json"
        stale = datetime.now(timezone.utc) - timedelta(hours=1)
        _write_state(state, _iso(stale), os.getpid())
        assert h4._live_supervisor_detected(state) is True

    def test_stale_heartbeat_and_dead_pid_is_not_live(self, tmp_path):
        state = tmp_path / "supervisor_state.json"
        stale = datetime.now(timezone.utc) - timedelta(hours=1)
        _write_state(state, _iso(stale), _dead_pid())
        assert h4._live_supervisor_detected(state) is False

    def test_missing_state_file_is_not_live(self, tmp_path):
        assert h4._live_supervisor_detected(tmp_path / "nope.json") is False

    def test_corrupt_state_file_is_not_live(self, tmp_path):
        state = tmp_path / "supervisor_state.json"
        state.write_text("{not json", encoding="utf-8")
        assert h4._live_supervisor_detected(state) is False

    def test_nonpositive_pid_is_not_alive(self):
        assert h4._pid_alive(0) is False
        assert h4._pid_alive(-5) is False

    @pytest.mark.skipif(os.name != "nt", reason="ACCESS_DENIED es semántica de Windows")
    def test_access_denied_pid_is_alive_not_dead(self):
        # PID 4 = System: OpenProcess da ACCESS_DENIED (el proceso EXISTE).
        # Colapsar "no pude abrirlo" en "muerto" reactivaría el flake de C1.
        assert h4._pid_alive(4) is True

    def test_live_backend_pid_detects_live_even_if_supervisor_dead(self, tmp_path):
        # Un uvicorn huérfano (supervisor muerto) sigue escribiendo backend.log:
        # debe contar como "vivo" para no acusar falsamente al test (A2-002).
        state = tmp_path / "state.json"
        stale = datetime.now(timezone.utc) - timedelta(hours=1)
        state.write_text(
            json.dumps(
                {
                    "supervisor_pid": _dead_pid(),
                    "supervisor_heartbeat_pid": _dead_pid(),
                    "supervisor_heartbeat_at": _iso(stale),
                    "backend_pid": os.getpid(),
                }
            ),
            encoding="utf-8",
        )
        assert h4._live_supervisor_detected(state) is True


class TestTripwireGate:
    def test_tripwire_disabled_with_live_supervisor(self, tmp_path, monkeypatch, recwarn):
        # Simula un supervisor vivo: state con heartbeat fresco + PID vivo.
        state = tmp_path / "supervisor_state.json"
        _write_state(state, _iso(datetime.now(timezone.utc)), os.getpid())
        monkeypatch.setattr(h4, "_PROD_SUPERVISOR_STATE", state)

        assert h4._compute_tripwire_active() is False
        # Warning ruidoso, UNA sola vez, explicando que el aislamiento sigue.
        assert any(
            "tripwire H4 desactivado" in str(w.message)
            and "RTB_SUPERVISOR_LOGS_DIR" in str(w.message)
            for w in recwarn.list
        )

    def test_tripwire_active_without_live_supervisor(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            h4, "_PROD_SUPERVISOR_STATE", tmp_path / "supervisor_state.json"
        )
        assert h4._compute_tripwire_active() is True

    def test_heartbeat_straddling_write_does_not_trip_when_disabled(
        self, tmp_path, monkeypatch
    ):
        # Prueba anti-flake end-to-end: con supervisor vivo detectado, una
        # escritura EXTERNA (el heartbeat) durante el test no dispara nada,
        # porque el chequeo está gateado por el flag de sesión.
        state = tmp_path / "supervisor_state.json"
        _write_state(state, _iso(datetime.now(timezone.utc)), os.getpid())
        monkeypatch.setattr(h4, "_PROD_SUPERVISOR_STATE", state)
        active = h4._compute_tripwire_active()

        before = h4._prod_files_snapshot([state])
        time.sleep(0.01)
        _write_state(state, _iso(datetime.now(timezone.utc)), os.getpid())  # "latido"

        assert active is False
        if active:  # mismo gate que usa el fixture autouse
            h4._assert_prod_files_unchanged(before)  # no se ejecuta


class TestTripwireSnapshot:
    def test_real_write_still_trips(self, tmp_path):
        # Sin supervisor vivo, una escritura real a producción SIGUE fallando.
        f = tmp_path / "supervisor.log"
        f.write_text("linea de produccion\n", encoding="utf-8")
        before = h4._prod_files_snapshot([f])
        time.sleep(0.01)
        f.write_text("linea de produccion\nlinea sintetica de un test\n", encoding="utf-8")

        with pytest.raises(AssertionError, match="TRIPWIRE H4"):
            h4._assert_prod_files_unchanged(before)

    def test_remediation_message_does_not_suggest_exporting_env_var(self, tmp_path):
        # C2: el mensaje NO debe empujar al operador a exportar
        # RTB_SUPERVISOR_LOGS_DIR en el supervisor de producción (split-brain).
        f = tmp_path / "supervisor.log"
        f.write_text("a\n", encoding="utf-8")
        before = h4._prod_files_snapshot([f])
        time.sleep(0.01)
        f.write_text("b\n", encoding="utf-8")
        with pytest.raises(AssertionError) as excinfo:
            h4._assert_prod_files_unchanged(before)
        msg = str(excinfo.value)
        assert "exportá RTB_SUPERVISOR_LOGS_DIR en su entorno de proceso" not in msg
        assert "detené el supervisor" in msg

    def test_unchanged_files_pass(self, tmp_path):
        f = tmp_path / "supervisor.log"
        f.write_text("estable\n", encoding="utf-8")
        before = h4._prod_files_snapshot([f])
        h4._assert_prod_files_unchanged(before)  # no levanta

    def test_missing_file_that_stays_missing_passes(self, tmp_path):
        before = h4._prod_files_snapshot([tmp_path / "no-existe.log"])
        h4._assert_prod_files_unchanged(before)  # no levanta

    def test_file_created_during_test_trips(self, tmp_path):
        f = tmp_path / "backend.log"
        before = h4._prod_files_snapshot([f])
        f.write_text("creado por un test\n", encoding="utf-8")
        with pytest.raises(AssertionError, match="TRIPWIRE H4"):
            h4._assert_prod_files_unchanged(before)

    def test_watched_files_cover_all_four_prod_files(self):
        # W2: el tripwire vigila los 4 archivos de producción, no solo 2.
        names = {p.name for p in h4._PROD_WATCHED_FILES}
        assert names == {
            "supervisor.log",
            "supervisor_state.json",
            "backend.log",
            "frontend.log",
        }
