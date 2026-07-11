"""Tests H2 — contador de reinicios por SESIÓN del supervisor.

El ``restart_count`` persistido es histórico de por vida: cada boot del
supervisor lo hereda, así que status/logs mentían sobre la salud ACTUAL
(la auditoría vio "Reinicios: 19" en una sesión sana). ``session_restart_count``
se resetea a 0 exactamente en el arranque de un proceso supervisor nuevo
(``_stamp_session_boot``) y se incrementa junto al histórico en
``_record_restart_attempt`` — nunca divergen en cadencia.
"""

import json
import os
import time

import scripts.supervisor as sup


class TestStampSessionBoot:
    def test_resets_session_count_but_not_lifetime(self, monkeypatch, tmp_path):
        # LA prueba: el boot de un supervisor nuevo resetea el contador de
        # sesión aunque el archivo persistido traiga 19 históricos y 7 de la
        # sesión anterior. El histórico queda intacto.
        monkeypatch.setattr(sup, "STATE_PATH", tmp_path / "state.json")
        state = {"restart_count": 19, "session_restart_count": 7}

        sup._stamp_session_boot(state)

        assert state["session_restart_count"] == 0
        assert state["restart_count"] == 19  # lifetime NO se toca
        assert state["confirm_stop_abort_streak"] == 0
        assert state["supervisor_pid"] == os.getpid()
        assert state["supervisor_heartbeat_pid"] == os.getpid()
        assert state["started_at"] is not None
        # Y quedó persistido (cmd_status corre en otro proceso: lee el FILE).
        saved = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
        assert saved["session_restart_count"] == 0
        assert saved["restart_count"] == 19

    def test_load_state_alone_never_resets_session_count(self, monkeypatch, tmp_path):
        # Cargar el estado NO es un boundary de sesión: solo _stamp_session_boot
        # resetea. Un _load_state intermedio (beat, status) preserva el valor.
        p = tmp_path / "state.json"
        p.write_text(
            json.dumps({"restart_count": 19, "session_restart_count": 7}),
            encoding="utf-8",
        )
        monkeypatch.setattr(sup, "STATE_PATH", p)
        state = sup._load_state()
        assert state["session_restart_count"] == 7


class TestRecordRestartAttempt:
    def test_bumps_both_counters_and_appends_timestamp(self, monkeypatch):
        saved = []
        monkeypatch.setattr(sup, "_save_state", lambda s: saved.append(dict(s)))
        state = {
            "restart_count": 19,
            "session_restart_count": 2,
            "restart_timestamps": [],
        }

        sup._record_restart_attempt(state, reason="dead")

        assert state["restart_count"] == 20
        assert state["session_restart_count"] == 3
        assert len(state["restart_timestamps"]) == 1
        assert state["last_restart_reason"] == "dead"
        assert saved, "el intento de reinicio debe persistirse"

    def test_missing_session_key_starts_from_zero(self, monkeypatch):
        # Estado legacy sin la key: .get(..., 0) + 1 → 1, sin KeyError.
        monkeypatch.setattr(sup, "_save_state", lambda s: None)
        state = {"restart_count": 19, "restart_timestamps": []}
        sup._record_restart_attempt(state)
        assert state["session_restart_count"] == 1
        assert state["restart_count"] == 20


class TestLoadStateDefaults:
    def test_legacy_state_file_defaults_session_count_to_zero(self, monkeypatch, tmp_path):
        p = tmp_path / "state.json"
        p.write_text(json.dumps({"restart_count": 19}), encoding="utf-8")
        monkeypatch.setattr(sup, "STATE_PATH", p)
        state = sup._load_state()
        assert state["session_restart_count"] == 0
        assert state["restart_count"] == 19

    def test_fresh_state_has_session_count(self, monkeypatch, tmp_path):
        monkeypatch.setattr(sup, "STATE_PATH", tmp_path / "no-existe.json")
        state = sup._load_state()
        assert state["session_restart_count"] == 0


class TestCooldownIndependence:
    def test_cooldown_trips_on_timestamps_even_with_zero_session_count(self, monkeypatch):
        # El cooldown usa la ventana deslizante de restart_timestamps, NO el
        # contador de sesión: 3 timestamps recientes disparan cooldown aunque
        # session_restart_count sea 0 (independencia verificada).
        monkeypatch.setattr(sup, "_save_state", lambda s: None)
        now = time.time()
        state = {
            "restart_timestamps": [now - 30, now - 20, now - 10],
            "session_restart_count": 0,
        }
        in_cooldown, remaining = sup._check_and_update_cooldown(state)
        assert in_cooldown is True
        assert remaining > 0
        assert state["in_cooldown"] is True


class TestCmdStatusReadsSessionCount:
    def test_status_shows_session_prominent_and_lifetime_context(self, monkeypatch, capsys):
        state = {
            "supervisor_pid": None,
            "backend_pid": None,
            "frontend_pid": None,
            "restart_count": 19,
            "session_restart_count": 2,
            "last_restart": "2026-07-11T10:00:00+00:00",
        }
        monkeypatch.setattr(sup, "_load_state", lambda: state)
        monkeypatch.setattr(sup, "_pid_alive", lambda pid: False)
        monkeypatch.setattr(sup, "_is_port_8000_trusted", lambda: (False, None))
        monkeypatch.setattr(sup, "_get_pid_from_port", lambda port: None)

        sup.cmd_status()
        out = capsys.readouterr().out

        assert "2 en esta sesión" in out
        assert "histórico: 19" in out
