"""Tests H1 — watchdog externo del supervisor (``scripts/supervisor_watchdog.py``).

Cubre la función pura ``decide()`` (matriz de decisión), el launch lock
anti-split-brain, y el spawn desacoplado (mismo recipe que ``cmd_start
--daemon``: DETACHED_PROCESS|CREATE_NEW_PROCESS_GROUP, cwd=ROOT_DIR, y —
crítico — NO escribe ``supervisor_pid`` en el state file, dejando que el
propio hijo lo selle en su ``_stamp_session_boot()`` para evitar el race F6).

Ningún test invoca ``tasklist`` real — ``pid_liveness`` siempre se inyecta
como stub, igual que en ``test_supervisor_pid_liveness.py``.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone

import pytest

import scripts.supervisor_watchdog as wd


def _always(value):
    def fn(pid):
        return value
    return fn


def _fresh_beat(pid: int, age_s: int = 30) -> dict:
    """Keys de heartbeat frescas para ``pid`` — desde A2-006 un PID python vivo
    SIN latido parseable ya no es HEALTHY (es SUSPECT_STALE), así que los tests
    de caminos sanos deben proveer un latido plausible."""
    beat = datetime.now(timezone.utc) - timedelta(seconds=age_s)
    return {
        "supervisor_heartbeat_pid": pid,
        "supervisor_heartbeat_at": beat.isoformat(timespec="seconds"),
    }


class TestDecideMatrix:
    def test_no_state_returns_launch_no_state(self):
        assert wd.decide(None, datetime.now(timezone.utc), _always(True)) == wd.LAUNCH_NO_STATE

    def test_empty_state_returns_launch_no_state(self):
        assert wd.decide({}, datetime.now(timezone.utc), _always(True)) == wd.LAUNCH_NO_STATE

    def test_pid_alive_returns_healthy(self):
        state = {"supervisor_pid": 4242, **_fresh_beat(4242)}
        assert wd.decide(state, datetime.now(timezone.utc), _always(True)) == wd.HEALTHY

    def test_pid_alive_with_1h_old_beat_escalates_suspect_stale(self):
        # C2: antes esto era HEALTHY para siempre (falso sano bajo PID reuse).
        # Un latido de 1h (> margen de disown) con PID "vivo" ahora escala a
        # SUSPECT_STALE — sigue sin lanzarse ni matarse nada (eso no cambia).
        now = datetime.now(timezone.utc)
        old_beat = now - timedelta(hours=1)
        state = {
            "supervisor_pid": 4242,
            "supervisor_heartbeat_pid": 4242,
            "supervisor_heartbeat_at": old_beat.isoformat(timespec="seconds"),
        }
        assert wd.decide(state, now, _always(True)) == wd.SUSPECT_STALE

    def test_pid_dead_returns_launch(self):
        state = {"supervisor_pid": 4242}
        assert wd.decide(state, datetime.now(timezone.utc), _always(False)) == wd.LAUNCH

    def test_liveness_none_returns_refuse_indeterminate(self):
        state = {"supervisor_pid": 4242}
        assert wd.decide(state, datetime.now(timezone.utc), _always(None)) == wd.REFUSE_INDETERMINATE

    @pytest.mark.parametrize("bad_pid", ["abc", -1, 0, None])
    def test_corrupt_pid_returns_launch_no_state(self, bad_pid):
        # Coerción idéntica a _coerce_positive_int del supervisor (C12): un PID
        # no-int/no-positivo cuenta como AUSENTE, nunca se pasa a la sonda.
        state = {"supervisor_pid": bad_pid}
        assert wd.decide(state, datetime.now(timezone.utc), _always(True)) == wd.LAUNCH_NO_STATE

    def test_bool_pid_true_coerces_to_1_per_supervisor_parity(self):
        # supervisor.py::_coerce_positive_int NO tiene guard especial para bool
        # (int(True) == 1, positivo) — el watchdog mantiene la MISMA semántica
        # a propósito (mirror exacto, no una regla más estricta inventada acá).
        state = {"supervisor_pid": True, **_fresh_beat(1)}  # int(True) == 1
        assert wd.decide(state, datetime.now(timezone.utc), _always(True)) == wd.HEALTHY


class TestCoercePositiveInt:
    def test_mirrors_supervisor_semantics(self):
        assert wd._coerce_positive_int(42) == 42
        assert wd._coerce_positive_int("42") == 42
        assert wd._coerce_positive_int(-1) is None
        assert wd._coerce_positive_int(0) is None
        assert wd._coerce_positive_int(True) == 1  # int(True) == 1, mismo que supervisor.py
        assert wd._coerce_positive_int("abc") is None
        assert wd._coerce_positive_int(None) is None


class TestPidLivenessTriState:
    def test_pid_listed_returns_true(self, monkeypatch):
        from types import SimpleNamespace

        def run(*args, **kwargs):
            return SimpleNamespace(returncode=0, stdout='"python.exe","4242","Console","1","1 K"\r\n', stderr="")
        monkeypatch.setattr(wd.subprocess, "run", run)
        assert wd._pid_liveness(4242) is True

    def test_no_match_returns_false(self, monkeypatch):
        from types import SimpleNamespace

        def run(*args, **kwargs):
            return SimpleNamespace(returncode=0, stdout="INFO: No tasks are running which match the specified criteria.\r\n", stderr="")
        monkeypatch.setattr(wd.subprocess, "run", run)
        assert wd._pid_liveness(4242) is False

    def test_rc0_empty_stdout_is_none(self, monkeypatch):
        from types import SimpleNamespace

        def run(*args, **kwargs):
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        monkeypatch.setattr(wd.subprocess, "run", run)
        assert wd._pid_liveness(4242) is None

    def test_nonzero_rc_is_none(self, monkeypatch):
        from types import SimpleNamespace

        def run(*args, **kwargs):
            return SimpleNamespace(returncode=1, stdout="", stderr="boom")
        monkeypatch.setattr(wd.subprocess, "run", run)
        assert wd._pid_liveness(4242) is None

    def test_subprocess_exception_is_none(self, monkeypatch):
        def run(*args, **kwargs):
            raise OSError("no tasklist")
        monkeypatch.setattr(wd.subprocess, "run", run)
        assert wd._pid_liveness(4242) is None

    def test_invalid_pid_is_none(self):
        assert wd._pid_liveness(-1) is None
        assert wd._pid_liveness(0) is None


class TestLaunchLock:
    def test_fresh_lock_blocks_second_acquire(self, monkeypatch, tmp_path):
        monkeypatch.setattr(wd, "LOGS_DIR", tmp_path)
        monkeypatch.setattr(wd, "LAUNCH_LOCK_PATH", tmp_path / "watchdog_launch.lock")

        assert wd._acquire_launch_lock() is True
        assert wd._acquire_launch_lock() is False  # segunda invocación se rehúsa

        wd._release_launch_lock()
        assert wd._acquire_launch_lock() is True  # liberado, vuelve a poder

    def test_stale_lock_is_broken_and_reacquired(self, monkeypatch, tmp_path):
        lock_path = tmp_path / "watchdog_launch.lock"
        monkeypatch.setattr(wd, "LOGS_DIR", tmp_path)
        monkeypatch.setattr(wd, "LAUNCH_LOCK_PATH", lock_path)

        # Simular un lock viejo (más viejo que LOCK_STALE_S) dejado por un
        # watchdog anterior que murió sin liberar.
        stale_ts = time.time() - (wd.LOCK_STALE_S + 60)
        lock_path.write_text(f"9999 {stale_ts}", encoding="utf-8")

        assert wd._acquire_launch_lock() is True  # rompe el stale y re-adquiere
        wd._release_launch_lock()

    def test_recent_lock_is_not_broken(self, monkeypatch, tmp_path):
        lock_path = tmp_path / "watchdog_launch.lock"
        monkeypatch.setattr(wd, "LOGS_DIR", tmp_path)
        monkeypatch.setattr(wd, "LAUNCH_LOCK_PATH", lock_path)

        recent_ts = time.time() - 5
        lock_path.write_text(f"9999 {recent_ts}", encoding="utf-8")

        assert wd._acquire_launch_lock() is False


def test_split_relaunch_reinjects_only_allowlisted_state(monkeypatch, tmp_path):
    state = {'supervisor_pid': 42, 'split_mode': True, 'split_environment': {
        'RTB_DB_PATH': '/fixture/db', 'RTB_DATA_RESEARCH_INPUTS': '1',
        'RTB_DATA_AI_INPUTS': '1', 'RTB_DATA_ALLOWED_NETWORKS': '127.0.0.1/32', 'RTB_SECRET_TOKEN': 'not-allowed'}}
    calls = []
    monkeypatch.setattr(wd, 'LOGS_DIR', tmp_path)
    monkeypatch.setattr(wd, '_load_state', lambda: state)
    monkeypatch.setattr(wd, '_pid_liveness_probe', lambda pid: (False, None))
    monkeypatch.setattr(wd, '_reset_indeterminate_streak', lambda: None)
    monkeypatch.setattr(wd, '_acquire_launch_lock', lambda: True)
    monkeypatch.setattr(wd, '_release_launch_lock', lambda: None)
    monkeypatch.setattr(wd.time, 'sleep', lambda seconds: None)
    monkeypatch.setattr(wd.subprocess, 'Popen', lambda args, **kwargs: calls.append(kwargs) or type('Proc', (), {'pid': 43})())
    assert wd.run_once() == wd.LAUNCH
    env = calls[0]['env']
    assert env['RTB_DB_PATH'] == '/fixture/db'
    assert env['RTB_DATA_RESEARCH_INPUTS'] == '1'
    assert env['RTB_DATA_AI_INPUTS'] == '1'
    assert env['RTB_DATA_ALLOWED_NETWORKS'] == '127.0.0.1/32'
    assert env.get('RTB_SECRET_TOKEN') != 'not-allowed'


class TestSpawnSupervisor:
    def test_spawn_uses_detached_flags_and_root_cwd_and_start_arg(self, monkeypatch, tmp_path):
        monkeypatch.setattr(wd, "LOGS_DIR", tmp_path)
        captured = {}

        class _FakeProc:
            pid = 55555

        def fake_popen(args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = kwargs
            return _FakeProc()

        monkeypatch.setattr(wd.subprocess, "Popen", fake_popen)

        proc = wd._spawn_supervisor()

        assert proc.pid == 55555
        assert captured["args"][-1] == "start"
        assert str(wd.SUPERVISOR_PY) in captured["args"]
        assert captured["kwargs"]["creationflags"] == wd.DETACHED_PROCESS | wd.CREATE_NEW_PROCESS_GROUP
        assert captured["kwargs"]["cwd"] == str(wd.ROOT_DIR)
        assert captured["kwargs"]["stdout"] == wd.subprocess.DEVNULL
        assert captured["kwargs"]["stderr"] == wd.subprocess.DEVNULL

    def test_run_once_launch_does_not_write_supervisor_pid(self, monkeypatch, tmp_path):
        """Crítico (evita el race F6): el watchdog jamás escribe supervisor_pid
        — deja que el hijo lo selle en su propio _stamp_session_boot()."""
        state_path = tmp_path / "supervisor_state.json"
        lock_path = tmp_path / "watchdog_launch.lock"
        monkeypatch.setattr(wd, "LOGS_DIR", tmp_path)
        monkeypatch.setattr(wd, "STATE_PATH", state_path)
        monkeypatch.setattr(wd, "LAUNCH_LOCK_PATH", lock_path)
        # Sin estado previo → LAUNCH_NO_STATE.

        class _FakeProc:
            pid = 4242

        popen_calls = []

        def fake_popen(args, **kwargs):
            popen_calls.append((args, kwargs))
            return _FakeProc()

        monkeypatch.setattr(wd.subprocess, "Popen", fake_popen)
        monkeypatch.setattr(wd.time, "sleep", lambda s: None)  # no esperar 10s reales
        wd._setup_logging()

        decision = wd.run_once(dry_run=False)

        assert decision == wd.LAUNCH_NO_STATE
        assert len(popen_calls) == 1
        # El watchdog NO debe haber creado/tocado el state file.
        assert not state_path.exists()

    def test_dry_run_never_spawns(self, monkeypatch, tmp_path):
        monkeypatch.setattr(wd, "LOGS_DIR", tmp_path)
        monkeypatch.setattr(wd, "STATE_PATH", tmp_path / "supervisor_state.json")
        monkeypatch.setattr(wd, "LAUNCH_LOCK_PATH", tmp_path / "watchdog_launch.lock")

        popen_calls = []
        monkeypatch.setattr(
            wd.subprocess, "Popen",
            lambda *a, **k: popen_calls.append((a, k)) or None,
        )
        wd._setup_logging()

        decision = wd.run_once(dry_run=True)

        assert decision == wd.LAUNCH_NO_STATE
        assert popen_calls == []

    def test_healthy_never_spawns(self, monkeypatch, tmp_path):
        state_path = tmp_path / "supervisor_state.json"
        state_path.write_text(
            json.dumps({"supervisor_pid": 4242, **_fresh_beat(4242)}), encoding="utf-8",
        )
        monkeypatch.setattr(wd, "LOGS_DIR", tmp_path)
        monkeypatch.setattr(wd, "STATE_PATH", state_path)
        monkeypatch.setattr(wd, "LAUNCH_LOCK_PATH", tmp_path / "watchdog_launch.lock")
        monkeypatch.setattr(wd, "INDETERMINATE_COUNT_PATH", tmp_path / "watchdog_indeterminate.count")
        monkeypatch.setattr(wd, "_pid_liveness_probe", _always((True, "python.exe")))

        popen_calls = []
        monkeypatch.setattr(
            wd.subprocess, "Popen",
            lambda *a, **k: popen_calls.append((a, k)) or None,
        )
        wd._setup_logging()

        decision = wd.run_once(dry_run=False)

        assert decision == wd.HEALTHY
        assert popen_calls == []

    def test_indeterminate_never_spawns(self, monkeypatch, tmp_path):
        state_path = tmp_path / "supervisor_state.json"
        state_path.write_text(json.dumps({"supervisor_pid": 4242}), encoding="utf-8")
        monkeypatch.setattr(wd, "LOGS_DIR", tmp_path)
        monkeypatch.setattr(wd, "STATE_PATH", state_path)
        monkeypatch.setattr(wd, "LAUNCH_LOCK_PATH", tmp_path / "watchdog_launch.lock")
        monkeypatch.setattr(wd, "INDETERMINATE_COUNT_PATH", tmp_path / "watchdog_indeterminate.count")
        monkeypatch.setattr(wd, "_pid_liveness_probe", _always((None, None)))

        popen_calls = []
        monkeypatch.setattr(
            wd.subprocess, "Popen",
            lambda *a, **k: popen_calls.append((a, k)) or None,
        )
        wd._setup_logging()

        decision = wd.run_once(dry_run=False)

        assert decision == wd.REFUSE_INDETERMINATE
        assert popen_calls == []


class TestIntentionalStopMarker:
    """C1 — un `stop` deliberado del operador NO debe ser auto-revertido por el
    watchdog: el marker ``supervisor_intentionally_stopped`` lo mantiene abajo."""

    def test_marker_with_no_pid_returns_stopped_intentionally(self):
        state = {
            "supervisor_pid": None,
            "supervisor_intentionally_stopped": True,
            "stopped_at": "2026-07-12T10:00:00+00:00",
        }
        assert wd.decide(state, datetime.now(timezone.utc), _always(True)) == wd.STOPPED_INTENTIONALLY

    def test_marker_with_dead_pid_returns_stopped_intentionally(self):
        state = {"supervisor_pid": 4242, "supervisor_intentionally_stopped": True}
        assert wd.decide(state, datetime.now(timezone.utc), _always(False)) == wd.STOPPED_INTENTIONALLY

    def test_marker_with_alive_pid_is_still_healthy(self):
        # Un supervisor VIVO manda sobre el marker (el marker solo evita relanzar).
        state = {
            "supervisor_pid": 4242,
            "supervisor_intentionally_stopped": True,
            **_fresh_beat(4242),
        }
        assert wd.decide(state, datetime.now(timezone.utc), _always(True)) == wd.HEALTHY

    def test_dead_pid_without_marker_still_launches(self):
        state = {"supervisor_pid": 4242, "supervisor_intentionally_stopped": False}
        assert wd.decide(state, datetime.now(timezone.utc), _always(False)) == wd.LAUNCH

    def test_missing_pid_without_marker_still_launch_no_state(self):
        state = {"supervisor_pid": None}
        assert wd.decide(state, datetime.now(timezone.utc), _always(True)) == wd.LAUNCH_NO_STATE

    def test_run_once_stopped_intentionally_never_spawns(self, monkeypatch, tmp_path):
        state_path = tmp_path / "supervisor_state.json"
        state_path.write_text(
            json.dumps({"supervisor_pid": None, "supervisor_intentionally_stopped": True}),
            encoding="utf-8",
        )
        monkeypatch.setattr(wd, "LOGS_DIR", tmp_path)
        monkeypatch.setattr(wd, "STATE_PATH", state_path)
        monkeypatch.setattr(wd, "LAUNCH_LOCK_PATH", tmp_path / "watchdog_launch.lock")
        monkeypatch.setattr(wd, "INDETERMINATE_COUNT_PATH", tmp_path / "watchdog_indeterminate.count")

        popen_calls = []
        monkeypatch.setattr(
            wd.subprocess, "Popen",
            lambda *a, **k: popen_calls.append((a, k)) or None,
        )
        wd._setup_logging()

        decision = wd.run_once(dry_run=False)

        assert decision == wd.STOPPED_INTENTIONALLY
        assert popen_calls == []


class TestPidIdentity:
    """C2 — la liveness del watchdog debe confirmar que el PID es un supervisor
    plausible (imagen python + heartbeat no-fósil), no solo "existe un proceso"."""

    def test_alive_python_image_fresh_beat_is_healthy(self):
        now = datetime.now(timezone.utc)
        state = {
            "supervisor_pid": 4242,
            "supervisor_heartbeat_pid": 4242,
            "supervisor_heartbeat_at": (now - timedelta(seconds=30)).isoformat(timespec="seconds"),
        }
        probe = _always((True, "python.exe"))
        assert wd.decide(state, now, probe) == wd.HEALTHY

    def test_alive_pythonw_image_is_also_python(self):
        state = {"supervisor_pid": 4242, **_fresh_beat(4242)}
        assert wd.decide(state, datetime.now(timezone.utc), _always((True, "pythonw.exe"))) == wd.HEALTHY

    def test_alive_non_python_image_is_foreign_and_launches(self):
        # PID reusado por chrome.exe tras un reboot → probadamente NO es el
        # supervisor → relanzar (nunca se mata nada; solo se deja de esperar).
        state = {"supervisor_pid": 4242}
        assert (
            wd.decide(state, datetime.now(timezone.utc), _always((True, "chrome.exe")))
            == wd.LAUNCH_FOREIGN_PID
        )

    def test_alive_python_but_beat_stale_beyond_disown_is_suspect(self):
        # PID "vivo" con imagen python pero latido fósil (más viejo que la
        # ventana de disown del supervisor): puede ser un python ajeno con el
        # PID reciclado o un loop colgado — se escala fuerte, NUNCA se lanza
        # a ciegas sobre un proceso python vivo no identificable.
        now = datetime.now(timezone.utc)
        stale = now - timedelta(seconds=wd.HEARTBEAT_DISOWN_STALE_S + 60)
        state = {
            "supervisor_pid": 4242,
            "supervisor_heartbeat_pid": 4242,
            "supervisor_heartbeat_at": stale.isoformat(timespec="seconds"),
        }
        assert wd.decide(state, now, _always((True, "python.exe"))) == wd.SUSPECT_STALE

    def test_alive_python_beat_stale_but_within_disown_is_healthy(self):
        now = datetime.now(timezone.utc)
        oldish = now - timedelta(seconds=wd.HEARTBEAT_STALE_HINT_S + 30)
        state = {
            "supervisor_pid": 4242,
            "supervisor_heartbeat_pid": 4242,
            "supervisor_heartbeat_at": oldish.isoformat(timespec="seconds"),
        }
        # Viejo pero dentro del margen de disown → wedged/churn, no reuso probado.
        assert wd.decide(state, now, _always((True, "python.exe"))) == wd.HEALTHY

    def test_bare_bool_probe_stays_backward_compatible(self):
        # Sonda legacy que retorna bool pelado (sin imagen) → sin evidencia de
        # identidad, no se declara foreign.
        state = {"supervisor_pid": 4242, **_fresh_beat(4242)}
        assert wd.decide(state, datetime.now(timezone.utc), _always(True)) == wd.HEALTHY

    def test_alive_python_with_no_beat_is_suspect_stale(self):
        # A2-006: vivo + imagen python pero SIN heartbeat rastreable — no se
        # puede probar que es nuestro (un supervisor vivo SIEMPRE stampea su
        # latido en _stamp_session_boot) ni que es ajeno → SUSPECT_STALE, jamás
        # HEALTHY para siempre (el falso-sano original de C2 sobrevivía acá).
        state = {"supervisor_pid": 4242}
        assert (
            wd.decide(state, datetime.now(timezone.utc), _always((True, "python.exe")))
            == wd.SUSPECT_STALE
        )

    def test_alive_python_with_corrupt_beat_is_suspect_stale(self):
        # A2-006: un timestamp no parseable es justamente un artefacto
        # post-outage — debe escalar, no leerse como sano.
        state = {
            "supervisor_pid": 4242,
            "supervisor_heartbeat_pid": 4242,
            "supervisor_heartbeat_at": "garbage-not-a-timestamp",
        }
        assert (
            wd.decide(state, datetime.now(timezone.utc), _always((True, "python.exe")))
            == wd.SUSPECT_STALE
        )

    def test_alive_python_with_mismatched_beat_pid_is_suspect_stale(self):
        # A2-006: heartbeat de OTRO pid — no hay latido atribuible al rastreado.
        state = {
            "supervisor_pid": 4242,
            "supervisor_heartbeat_pid": 9999,
            "supervisor_heartbeat_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        assert (
            wd.decide(state, datetime.now(timezone.utc), _always((True, "python.exe")))
            == wd.SUSPECT_STALE
        )

    def test_suspect_stale_never_spawns(self, monkeypatch, tmp_path):
        now = datetime.now(timezone.utc)
        stale = now - timedelta(seconds=wd.HEARTBEAT_DISOWN_STALE_S + 60)
        state_path = tmp_path / "supervisor_state.json"
        state_path.write_text(json.dumps({
            "supervisor_pid": 4242,
            "supervisor_heartbeat_pid": 4242,
            "supervisor_heartbeat_at": stale.isoformat(timespec="seconds"),
        }), encoding="utf-8")
        monkeypatch.setattr(wd, "LOGS_DIR", tmp_path)
        monkeypatch.setattr(wd, "STATE_PATH", state_path)
        monkeypatch.setattr(wd, "LAUNCH_LOCK_PATH", tmp_path / "watchdog_launch.lock")
        monkeypatch.setattr(wd, "INDETERMINATE_COUNT_PATH", tmp_path / "watchdog_indeterminate.count")
        monkeypatch.setattr(wd, "_pid_liveness_probe", _always((True, "python.exe")))

        popen_calls = []
        monkeypatch.setattr(
            wd.subprocess, "Popen",
            lambda *a, **k: popen_calls.append((a, k)) or None,
        )
        wd._setup_logging()

        decision = wd.run_once(dry_run=False)

        assert decision == wd.SUSPECT_STALE
        assert popen_calls == []


class TestForeignPidLaunchClearsStaleRef:
    """C2a end-to-end: en LAUNCH_FOREIGN_PID el watchdog debe LIMPIAR la
    referencia stale (supervisor_pid ajeno probado) ANTES de spawnear — si no,
    el gate F1 del hijo (`cmd_start`) vería ese PID "vivo" y rehusaría
    arrancar: el relanzamiento sería un no-op eterno."""

    def test_foreign_pid_ref_cleared_then_spawns(self, monkeypatch, tmp_path):
        state_path = tmp_path / "supervisor_state.json"
        state_path.write_text(json.dumps({
            "supervisor_pid": 4242,
            "supervisor_heartbeat_pid": 4242,
            "supervisor_heartbeat_at": "2026-01-01T00:00:00+00:00",
        }), encoding="utf-8")
        monkeypatch.setattr(wd, "LOGS_DIR", tmp_path)
        monkeypatch.setattr(wd, "STATE_PATH", state_path)
        monkeypatch.setattr(wd, "LAUNCH_LOCK_PATH", tmp_path / "watchdog_launch.lock")
        monkeypatch.setattr(wd, "INDETERMINATE_COUNT_PATH", tmp_path / "watchdog_indeterminate.count")
        monkeypatch.setattr(wd, "_pid_liveness_probe", _always((True, "chrome.exe")))

        state_at_spawn = {}

        class _FakeProc:
            pid = 55555

        def fake_popen(args, **kwargs):
            # Capturar el estado que el HIJO va a leer en su gate F1.
            state_at_spawn.update(json.loads(state_path.read_text(encoding="utf-8")))
            return _FakeProc()

        monkeypatch.setattr(wd.subprocess, "Popen", fake_popen)
        monkeypatch.setattr(wd.time, "sleep", lambda s: None)
        wd._setup_logging()

        decision = wd.run_once(dry_run=False)

        assert decision == wd.LAUNCH_FOREIGN_PID
        # El hijo NO debe ver el pid ajeno stale (su F1 gate rehusaría).
        assert state_at_spawn.get("supervisor_pid") is None
        assert state_at_spawn.get("supervisor_heartbeat_pid") is None
        # A2-002: el latido FÓSIL debe PRESERVARSE — es la evidencia que el
        # _boot_detect_and_stamp del hijo usa para detectar/loguear el gap
        # (POSIBLE SUSPENSIÓN + last_detected_gap). El gate F1 del hijo solo
        # lee supervisor_pid, así que borrarlo no aporta nada y ciega a H1.
        assert state_at_spawn.get("supervisor_heartbeat_at") == "2026-01-01T00:00:00+00:00"

    def test_clear_aborts_and_no_spawn_when_pid_changed_between_probe_and_clear(
        self, monkeypatch, tmp_path,
    ):
        """A2-001 (TOCTOU): el ocupante ajeno muere justo tras la sonda y un
        `start` humano stampea un pid NUEVO vivo — el clear debe abortarse
        (no es nuestro pid para limpiar) y la pasada NO debe spawnear un
        segundo supervisor (split-brain sobre el puerto 8000)."""
        now = datetime.now(timezone.utc)
        state_path = tmp_path / "supervisor_state.json"
        state_path.write_text(json.dumps({
            "supervisor_pid": 4242,  # el pid que la sonda va a ver como ajeno
            "supervisor_heartbeat_pid": 4242,
            "supervisor_heartbeat_at": "2026-01-01T00:00:00+00:00",
        }), encoding="utf-8")
        monkeypatch.setattr(wd, "LOGS_DIR", tmp_path)
        monkeypatch.setattr(wd, "STATE_PATH", state_path)
        monkeypatch.setattr(wd, "LAUNCH_LOCK_PATH", tmp_path / "watchdog_launch.lock")
        monkeypatch.setattr(wd, "INDETERMINATE_COUNT_PATH", tmp_path / "watchdog_indeterminate.count")
        monkeypatch.setattr(wd, "_pid_liveness_probe", _always((True, "chrome.exe")))

        # Simular el race: entre decide() y el clear, un `supervisor.py start`
        # humano pasa su gate F1 y stampea un pid FRESCO (77777). El punto de
        # inyección es _acquire_launch_lock, que corre justo antes del clear.
        human_state = {
            "supervisor_pid": 77777,
            "supervisor_heartbeat_pid": 77777,
            "supervisor_heartbeat_at": now.isoformat(timespec="seconds"),
        }
        real_acquire = wd._acquire_launch_lock

        def acquire_and_race():
            state_path.write_text(json.dumps(human_state), encoding="utf-8")
            return real_acquire()

        monkeypatch.setattr(wd, "_acquire_launch_lock", acquire_and_race)

        popen_calls = []
        monkeypatch.setattr(
            wd.subprocess, "Popen",
            lambda *a, **k: popen_calls.append((a, k)) or None,
        )
        monkeypatch.setattr(wd.time, "sleep", lambda s: None)
        wd._setup_logging()

        decision = wd.run_once(dry_run=False)

        assert decision == wd.LAUNCH_FOREIGN_PID
        # NO se spawneó un segundo supervisor y el pid del humano quedó intacto.
        assert popen_calls == []
        assert json.loads(state_path.read_text(encoding="utf-8")) == human_state
        # El lock quedó liberado (la pasada terminó limpia).
        assert not (tmp_path / "watchdog_launch.lock").exists()

    def test_normal_launch_never_touches_state(self, monkeypatch, tmp_path):
        # El clear es EXCLUSIVO del caso foreign-probado: un LAUNCH normal
        # (pid confirmado muerto) sigue sin escribir el state file (race F6).
        state_path = tmp_path / "supervisor_state.json"
        original = {"supervisor_pid": 4242}
        state_path.write_text(json.dumps(original), encoding="utf-8")
        monkeypatch.setattr(wd, "LOGS_DIR", tmp_path)
        monkeypatch.setattr(wd, "STATE_PATH", state_path)
        monkeypatch.setattr(wd, "LAUNCH_LOCK_PATH", tmp_path / "watchdog_launch.lock")
        monkeypatch.setattr(wd, "INDETERMINATE_COUNT_PATH", tmp_path / "watchdog_indeterminate.count")
        monkeypatch.setattr(wd, "_pid_liveness_probe", _always((False, None)))

        class _FakeProc:
            pid = 55555

        monkeypatch.setattr(wd.subprocess, "Popen", lambda *a, **k: _FakeProc())
        monkeypatch.setattr(wd.time, "sleep", lambda s: None)
        wd._setup_logging()

        decision = wd.run_once(dry_run=False)

        assert decision == wd.LAUNCH
        assert json.loads(state_path.read_text(encoding="utf-8")) == original


class TestPidLivenessProbeImage:
    """C2 — `_pid_liveness_probe` parsea también la imagen del proceso desde la
    MISMA fila CSV de tasklist (antes se descartaba)."""

    def test_probe_returns_image_name(self, monkeypatch):
        from types import SimpleNamespace

        def run(*args, **kwargs):
            return SimpleNamespace(
                returncode=0,
                stdout='"chrome.exe","4242","Console","1","1 K"\r\n',
                stderr="",
            )
        monkeypatch.setattr(wd.subprocess, "run", run)
        assert wd._pid_liveness_probe(4242) == (True, "chrome.exe")

    def test_probe_dead_pid_has_no_image(self, monkeypatch):
        from types import SimpleNamespace

        def run(*args, **kwargs):
            return SimpleNamespace(
                returncode=0,
                stdout="INFO: No tasks are running which match the specified criteria.\r\n",
                stderr="",
            )
        monkeypatch.setattr(wd.subprocess, "run", run)
        assert wd._pid_liveness_probe(4242) == (False, None)

    def test_probe_indeterminate_has_no_image(self, monkeypatch):
        def run(*args, **kwargs):
            raise OSError("no tasklist")
        monkeypatch.setattr(wd.subprocess, "run", run)
        assert wd._pid_liveness_probe(4242) == (None, None)


class TestPostSpawnReprobe:
    """W2 — la re-sonda post-spawn debe exigir un supervisor_pid NUEVO y vivo,
    no re-validar el pid VIEJO muerto que quedó en el estado."""

    def _setup(self, monkeypatch, tmp_path, initial_state: dict, post_spawn_state, probe):
        state_path = tmp_path / "supervisor_state.json"
        state_path.write_text(json.dumps(initial_state), encoding="utf-8")
        monkeypatch.setattr(wd, "LOGS_DIR", tmp_path)
        monkeypatch.setattr(wd, "STATE_PATH", state_path)
        monkeypatch.setattr(wd, "LAUNCH_LOCK_PATH", tmp_path / "watchdog_launch.lock")
        monkeypatch.setattr(wd, "INDETERMINATE_COUNT_PATH", tmp_path / "watchdog_indeterminate.count")
        monkeypatch.setattr(wd, "_pid_liveness_probe", probe)

        class _FakeProc:
            pid = 55555

        def fake_popen(args, **kwargs):
            # Simula lo que el hijo escribe (o no) en el estado tras el spawn.
            if post_spawn_state is not None:
                state_path.write_text(json.dumps(post_spawn_state), encoding="utf-8")
            return _FakeProc()

        monkeypatch.setattr(wd.subprocess, "Popen", fake_popen)
        monkeypatch.setattr(wd.time, "sleep", lambda s: None)
        wd._setup_logging()

    def test_state_unchanged_after_spawn_logs_uncertain(self, monkeypatch, tmp_path, caplog):
        import logging

        # PID viejo 4242 muerto → LAUNCH; el hijo crashea y NO stampea nada:
        # el estado sigue mostrando el pid VIEJO → NO puede loguearse éxito.
        dead_probe = _always((False, None))
        self._setup(
            monkeypatch, tmp_path,
            initial_state={"supervisor_pid": 4242},
            post_spawn_state=None,
            probe=dead_probe,
        )
        with caplog.at_level(logging.DEBUG, logger="rtb-watchdog"):
            decision = wd.run_once(dry_run=False)

        assert decision == wd.LAUNCH
        assert not any("lanzamiento OK" in r.message for r in caplog.records)
        assert any("incierto" in r.message or "fallido" in r.message for r in caplog.records)

    def test_new_live_pid_logs_success(self, monkeypatch, tmp_path, caplog):
        import logging

        def probe(pid):
            # 4242 (viejo) muerto; 77777 (nuevo, del hijo) vivo como python.
            if pid == 77777:
                return (True, "python.exe")
            return (False, None)

        self._setup(
            monkeypatch, tmp_path,
            initial_state={"supervisor_pid": 4242},
            post_spawn_state={"supervisor_pid": 77777},
            probe=probe,
        )
        with caplog.at_level(logging.DEBUG, logger="rtb-watchdog"):
            decision = wd.run_once(dry_run=False)

        assert decision == wd.LAUNCH
        assert any("lanzamiento OK" in r.message for r in caplog.records)


class TestIndeterminateEscalation:
    """W4 — REFUSE_INDETERMINATE persistente debe escalar a ERROR tras N pasadas
    consecutivas (no quedarse en WARNING enterrado para siempre)."""

    def _setup(self, monkeypatch, tmp_path):
        state_path = tmp_path / "supervisor_state.json"
        state_path.write_text(json.dumps({"supervisor_pid": 4242}), encoding="utf-8")
        monkeypatch.setattr(wd, "LOGS_DIR", tmp_path)
        monkeypatch.setattr(wd, "STATE_PATH", state_path)
        monkeypatch.setattr(wd, "LAUNCH_LOCK_PATH", tmp_path / "watchdog_launch.lock")
        monkeypatch.setattr(wd, "INDETERMINATE_COUNT_PATH", tmp_path / "watchdog_indeterminate.count")
        monkeypatch.setattr(wd, "_pid_liveness_probe", _always((None, None)))
        wd._setup_logging()

    def test_escalates_to_error_after_threshold(self, monkeypatch, tmp_path, caplog):
        import logging

        self._setup(monkeypatch, tmp_path)
        with caplog.at_level(logging.DEBUG, logger="rtb-watchdog"):
            for _ in range(wd.INDETERMINATE_ESCALATE_AFTER):
                assert wd.run_once(dry_run=False) == wd.REFUSE_INDETERMINATE

        errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
        assert any("no puede determinar" in r.message for r in errors)

    def test_below_threshold_no_error(self, monkeypatch, tmp_path, caplog):
        import logging

        self._setup(monkeypatch, tmp_path)
        with caplog.at_level(logging.DEBUG, logger="rtb-watchdog"):
            for _ in range(wd.INDETERMINATE_ESCALATE_AFTER - 1):
                wd.run_once(dry_run=False)

        errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
        assert not any("no puede determinar" in r.message for r in errors)

    def test_streak_resets_on_determinate_pass(self, monkeypatch, tmp_path, caplog):
        import logging

        self._setup(monkeypatch, tmp_path)
        with caplog.at_level(logging.DEBUG, logger="rtb-watchdog"):
            for _ in range(wd.INDETERMINATE_ESCALATE_AFTER - 1):
                wd.run_once(dry_run=False)
            # Una pasada determinada (HEALTHY) corta la racha. Desde A2-006 un
            # HEALTHY exige latido fresco parseable → escribirlo en el estado.
            state_path = wd.STATE_PATH
            state_path.write_text(
                json.dumps({"supervisor_pid": 4242, **_fresh_beat(4242)}),
                encoding="utf-8",
            )
            monkeypatch.setattr(wd, "_pid_liveness_probe", _always((True, "python.exe")))
            assert wd.run_once(dry_run=False) == wd.HEALTHY
            monkeypatch.setattr(wd, "_pid_liveness_probe", _always((None, None)))
            for _ in range(wd.INDETERMINATE_ESCALATE_AFTER - 1):
                wd.run_once(dry_run=False)

        errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
        assert not any("no puede determinar" in r.message for r in errors)


class TestUnreadableState:
    """W5 — archivo de estado AUSENTE ≠ ILEGIBLE: el primero es un primer
    arranque genuino (LAUNCH_NO_STATE), el segundo es indeterminación
    (REFUSE_INDETERMINATE — nunca lanzar a ciegas sobre un supervisor
    posiblemente vivo)."""

    def test_missing_file_is_launch_no_state(self, monkeypatch, tmp_path):
        monkeypatch.setattr(wd, "STATE_PATH", tmp_path / "does_not_exist.json")
        assert wd._load_state() is None
        assert wd.decide(None, datetime.now(timezone.utc), _always(True)) == wd.LAUNCH_NO_STATE

    def test_unreadable_file_is_refuse_indeterminate(self, monkeypatch, tmp_path):
        state_path = tmp_path / "supervisor_state.json"
        state_path.write_text("{}", encoding="utf-8")
        monkeypatch.setattr(wd, "STATE_PATH", state_path)

        real_read_text = type(state_path).read_text

        def boom(self, *a, **k):
            if self == state_path:
                raise PermissionError("transient lock")
            return real_read_text(self, *a, **k)

        monkeypatch.setattr(type(state_path), "read_text", boom)
        loaded = wd._load_state()
        assert loaded is wd.STATE_UNREADABLE
        assert wd.decide(loaded, datetime.now(timezone.utc), _always(True)) == wd.REFUSE_INDETERMINATE

    def test_corrupt_json_is_refuse_indeterminate(self, monkeypatch, tmp_path):
        # Fail-closed también para contenido no parseable: un supervisor vivo
        # pudo haber escrito este archivo — lanzar a ciegas arriesga split-brain.
        state_path = tmp_path / "supervisor_state.json"
        state_path.write_text("{not json", encoding="utf-8")
        monkeypatch.setattr(wd, "STATE_PATH", state_path)
        loaded = wd._load_state()
        assert loaded is wd.STATE_UNREADABLE
        assert wd.decide(loaded, datetime.now(timezone.utc), _always(True)) == wd.REFUSE_INDETERMINATE

    def test_unreadable_never_spawns(self, monkeypatch, tmp_path):
        state_path = tmp_path / "supervisor_state.json"
        state_path.write_text("{not json", encoding="utf-8")
        monkeypatch.setattr(wd, "LOGS_DIR", tmp_path)
        monkeypatch.setattr(wd, "STATE_PATH", state_path)
        monkeypatch.setattr(wd, "LAUNCH_LOCK_PATH", tmp_path / "watchdog_launch.lock")
        monkeypatch.setattr(wd, "INDETERMINATE_COUNT_PATH", tmp_path / "watchdog_indeterminate.count")

        popen_calls = []
        monkeypatch.setattr(
            wd.subprocess, "Popen",
            lambda *a, **k: popen_calls.append((a, k)) or None,
        )
        wd._setup_logging()

        assert wd.run_once(dry_run=False) == wd.REFUSE_INDETERMINATE
        assert popen_calls == []


class TestEnvDerivedDisownThreshold:
    """R4b-003 — el umbral de disown del watchdog debe derivarse del MISMO
    override de env de proceso (BACKEND_COLD_START_WAIT_S) que ensancha la
    ventana churn-safe del supervisor — un 760 hardcodeado clasificaba
    SUSPECT_STALE (ERROR cry-wolf cada ~3 min) a un supervisor legítimamente
    reiniciándose en un host lento con presupuesto ensanchado."""

    def _clear_env(self, monkeypatch):
        monkeypatch.delenv("BACKEND_STARTUP_WAIT_S", raising=False)
        monkeypatch.delenv("BACKEND_COLD_START_WAIT_S", raising=False)

    def test_default_matches_supervisor_190(self, monkeypatch):
        self._clear_env(monkeypatch)
        # max(30*3, 120 + 10 + 60) = 190 — mismo valor que el supervisor.
        assert wd._compute_heartbeat_stale_hint_s() == 190

    def test_cold_start_override_widens_threshold(self, monkeypatch):
        self._clear_env(monkeypatch)
        monkeypatch.setenv("BACKEND_COLD_START_WAIT_S", "600")
        # max(90, 600 + 10 + 60) = 670 → disown 2680 (vs 760 hardcodeado).
        assert wd._compute_heartbeat_stale_hint_s() == 670

    def test_cold_clamped_up_to_steady_like_supervisor_c9(self, monkeypatch):
        self._clear_env(monkeypatch)
        monkeypatch.setenv("BACKEND_STARTUP_WAIT_S", "800")
        monkeypatch.setenv("BACKEND_COLD_START_WAIT_S", "120")
        # C9 del supervisor: cold nunca menor que steady → 800 + 70 = 870.
        assert wd._compute_heartbeat_stale_hint_s() == 870

    def test_malformed_and_negative_fall_back_to_default(self, monkeypatch):
        self._clear_env(monkeypatch)
        monkeypatch.setenv("BACKEND_COLD_START_WAIT_S", "not-a-number")
        assert wd._compute_heartbeat_stale_hint_s() == 190
        monkeypatch.setenv("BACKEND_COLD_START_WAIT_S", "-5")
        assert wd._compute_heartbeat_stale_hint_s() == 190

    def test_tiny_override_hits_startup_floor(self, monkeypatch):
        self._clear_env(monkeypatch)
        monkeypatch.setenv("BACKEND_STARTUP_WAIT_S", "0")
        monkeypatch.setenv("BACKEND_COLD_START_WAIT_S", "0")
        # Piso de 10s en ambos → max(90, 10 + 70) = 90 (mismo clamp que el supervisor).
        assert wd._compute_heartbeat_stale_hint_s() == 90

    def test_module_constants_derive_from_formula(self):
        # Los constantes de import-time salen de la MISMA función (no otro hardcode).
        assert wd.HEARTBEAT_STALE_HINT_S == wd._compute_heartbeat_stale_hint_s()
        assert wd.HEARTBEAT_DISOWN_STALE_S == wd.HEARTBEAT_STALE_HINT_S * 4


class TestLogIsolation:
    def test_watchdog_log_respects_rtb_supervisor_logs_dir(self):
        # El conftest exporta RTB_SUPERVISOR_LOGS_DIR a import-time — el mismo
        # convenio que scripts/supervisor.py (H4). El watchdog nunca debe
        # escribir bajo logs/ de producción durante los tests.
        import os as _os

        assert _os.environ.get("RTB_SUPERVISOR_LOGS_DIR"), (
            "el conftest debe exportar RTB_SUPERVISOR_LOGS_DIR a import-time"
        )
        from pathlib import Path

        repo_logs = Path(__file__).resolve().parent.parent.parent / "logs"
        assert wd.LOGS_DIR.resolve() != repo_logs.resolve()
        assert wd.WATCHDOG_LOG_PATH.parent == wd.LOGS_DIR
