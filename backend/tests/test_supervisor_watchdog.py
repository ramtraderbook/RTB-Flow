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


class TestDecideMatrix:
    def test_no_state_returns_launch_no_state(self):
        assert wd.decide(None, datetime.now(timezone.utc), _always(True)) == wd.LAUNCH_NO_STATE

    def test_empty_state_returns_launch_no_state(self):
        assert wd.decide({}, datetime.now(timezone.utc), _always(True)) == wd.LAUNCH_NO_STATE

    def test_pid_alive_returns_healthy(self):
        state = {"supervisor_pid": 4242}
        assert wd.decide(state, datetime.now(timezone.utc), _always(True)) == wd.HEALTHY

    def test_pid_alive_returns_healthy_even_with_1h_old_beat(self):
        now = datetime.now(timezone.utc)
        old_beat = now - timedelta(hours=1)
        state = {
            "supervisor_pid": 4242,
            "supervisor_heartbeat_pid": 4242,
            "supervisor_heartbeat_at": old_beat.isoformat(timespec="seconds"),
        }
        # Un loop vivo-pero-wedged NO es cosa del watchdog matarlo.
        assert wd.decide(state, now, _always(True)) == wd.HEALTHY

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
        state = {"supervisor_pid": True}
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
        state_path.write_text(json.dumps({"supervisor_pid": 4242}), encoding="utf-8")
        monkeypatch.setattr(wd, "LOGS_DIR", tmp_path)
        monkeypatch.setattr(wd, "STATE_PATH", state_path)
        monkeypatch.setattr(wd, "LAUNCH_LOCK_PATH", tmp_path / "watchdog_launch.lock")
        monkeypatch.setattr(wd, "_pid_liveness", _always(True))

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
        monkeypatch.setattr(wd, "_pid_liveness", _always(None))

        popen_calls = []
        monkeypatch.setattr(
            wd.subprocess, "Popen",
            lambda *a, **k: popen_calls.append((a, k)) or None,
        )
        wd._setup_logging()

        decision = wd.run_once(dry_run=False)

        assert decision == wd.REFUSE_INDETERMINATE
        assert popen_calls == []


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
