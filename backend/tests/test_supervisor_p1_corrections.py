"""Regresiones P1: solo IO simulado o un hijo efímero que termina solo."""
from __future__ import annotations

import copy
import json
import logging
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from scripts import supervisor as sup


def test_backend_launch_pid_matches_runtime_and_preserves_venv(monkeypatch, tmp_path):
    """Usa el launcher real, sustituyendo únicamente la app por un probe finito."""
    original_popen = subprocess.Popen
    monkeypatch.setattr(sup, "LOGS_DIR", tmp_path)
    monkeypatch.setattr(sup, "BACKEND_LOG_PATH", tmp_path / "backend.log")
    monkeypatch.setattr(sup, "COOP_CONTROL_DIR", tmp_path / "control")
    monkeypatch.setattr(sup, "_rotate_backend_log", lambda **kw: False)
    monkeypatch.setattr(sup, "_backend_log_handle", None)
    probe = "import os,sys,json,requests; print(json.dumps([os.getpid(),sys.prefix,sys.executable]))"

    def finite_probe(argv, **kwargs):
        return original_popen(
            [argv[0], "-B", "-c", probe], env=kwargs["env"], cwd=kwargs["cwd"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=kwargs["creationflags"],
        )

    monkeypatch.setattr(sup.subprocess, "Popen", finite_probe)
    child = sup._start_uvicorn(state={})
    try:
        stdout, stderr = child.communicate(timeout=10)
        assert child.returncode == 0
        assert stderr == b""
        runtime_pid, prefix, executable = json.loads(stdout)
        assert runtime_pid == child.pid
        assert os.path.normcase(prefix) == os.path.normcase(sys.prefix)
        assert os.path.normcase(executable) == os.path.normcase(sys.executable)
    finally:
        # Este probe no inicia servidores ni descendientes que sobrevivan al padre.
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)
        sup._backend_log_handle.close()
        sup._backend_log_handle = None


@pytest.mark.parametrize("refused_first", [False, True])
def test_loop_resumes_supervision_after_refused_shutdown(monkeypatch, caplog, refused_first):
    state = {"supervisor_pid": 202, "backend_pid": 101}
    attempts, restored, beats = [], [], []
    monkeypatch.setattr(sup, "_stop_flag", True)
    monkeypatch.setattr(sup.signal, "signal", lambda *a: None)
    monkeypatch.setattr(sup, "_load_state", lambda: state)
    monkeypatch.setattr(sup, "_save_state", lambda s: None)
    monkeypatch.setattr(sup, "_boot_detect_and_stamp", lambda *a: None)
    monkeypatch.setattr(sup, "_sweep_stale_depthhf_marker", lambda s: 0)
    monkeypatch.setattr(sup, "_probe_port", lambda p: SimpleNamespace(state="free", pid=None))
    monkeypatch.setattr(sup, "_find_rtb_backend_pids", lambda **k: [])
    monkeypatch.setattr(sup, "_get_hot_path_if_trusted", lambda: (SimpleNamespace(status="untrusted", pid=101), None))
    monkeypatch.setattr(sup, "_ensure_frontend", lambda s: None)
    monkeypatch.setattr(sup, "_ensure_recorder", lambda s: restored.append("hf"))
    monkeypatch.setattr(sup, "_ensure_l2_raw_recorder", lambda s: restored.append("l2"))
    monkeypatch.setattr(sup, "HEALTH_INTERVAL_S", 1)
    monkeypatch.setattr(sup.time, "sleep", lambda s: None)
    monkeypatch.setattr(sup, "_check_and_update_cooldown", lambda s: (True, 60))

    def teardown(s):
        attempts.append(copy.deepcopy(s))
        return not refused_first or len(attempts) == 2

    def beat(s, now):
        beats.append(now)
        sup._stop_flag = True  # Segundo pedido, DESPUÉS de un ciclo de supervisión.

    monkeypatch.setattr(sup, "_graceful_shutdown", teardown)
    monkeypatch.setattr(sup, "_beat_and_detect_loop_gap", beat)
    with caplog.at_level(logging.INFO, logger="supervisor"):
        sup._run_supervisor_loop()
    assert len(attempts) == (2 if refused_first else 1)
    assert len(beats) == (1 if refused_first else 0)
    assert restored == (["hf", "l2"] if refused_first else [])
    assert state == {"supervisor_pid": 202, "backend_pid": 101}
    assert caplog.text.count("Supervisor detenido.") == 1


@pytest.mark.parametrize("failure", ["timeout", "uncertain", "indeterminate", "occupied", "orphan", None])
def test_stop_cli_exit_and_state(monkeypatch, capsys, failure):
    state = {"backend_pid": 101, "frontend_pid": None, "supervisor_pid": None, "counter": 7}
    before = copy.deepcopy(state)
    saved, kills = [], []
    monkeypatch.setattr(sup, "_print_startup_clamp_warnings", lambda: None)
    monkeypatch.setattr(sup, "_load_state", lambda: copy.deepcopy(state))
    monkeypatch.setattr(sup, "_save_state", lambda s: saved.append(copy.deepcopy(s)))
    monkeypatch.setattr(sup, "_is_port_8000_trusted", lambda: (True, 101))
    monkeypatch.setattr(sup, "_trusted_post", lambda *a, **k: (404, None))
    outcome = "uncertain" if failure == "uncertain" else "proceed"
    monkeypatch.setattr(sup, "_resolve_tracked_backend_for_stop", lambda s: (outcome, 101))
    monkeypatch.setattr(sup, "_request_cooperative_backend_stop", lambda *a, **k: "timeout" if failure == "timeout" else "clean")
    monkeypatch.setattr(sup, "_find_rtb_backend_pids", lambda **k: [303] if failure == "orphan" else [])
    if failure == "orphan":
        monkeypatch.setattr(sup, "_request_cooperative_backend_stop", lambda s, pid, **k: "timeout" if pid == 303 else "clean")
    monkeypatch.setattr(sup, "_pid_liveness", lambda pid: True)
    probe = failure if failure in ("indeterminate", "occupied") else "free"
    monkeypatch.setattr(sup, "_probe_port", lambda p: SimpleNamespace(state=probe, pid=999 if probe == "occupied" else None))
    monkeypatch.setattr(sup, "_get_pid_from_port", lambda p: None)
    monkeypatch.setattr(sup, "_kill_pid", lambda *a, **k: kills.append(a))
    monkeypatch.setattr(sys, "argv", ["supervisor.py", "stop"])
    try:
        sup.main()
        exit_code = 0
    except SystemExit as exc:
        exit_code = exc.code
    out, err = capsys.readouterr()
    assert exit_code == (1 if failure else 0)
    assert err == ""
    assert kills == []
    assert state == before
    common = (
        "Deteniendo RTB-Flow...\n"
        "  Flusheando HFRecorder (puede tardar hasta 30s)...\n"
        "  HFRecorder no estaba activo.\n"
        "  Flusheando L2RawRecorder (puede tardar hasta 30s)...\n"
        "  L2RawRecorder no estaba activo/inicializado.\n"
    )
    if failure == "timeout":
        assert out == common + (
            "  ⚠️  Backend (PID 101) NO terminó por vía cooperativa (timeout).\n"
            "     Fail-closed: no se mata ningún proceso y NO se detiene frontend/supervisor.\n"
            "     Intervención del operador requerida (ver logs/supervisor.log).\n"
        )
    elif failure is None:
        assert out == common + (
            "  Backend (PID 101) detenido cooperativamente.\n"
            "  Frontend no encontrado (ya estaba detenido o no se usaba).\n"
            "Todo detenido.\n"
        )
        assert len(saved) == 1
        assert saved[0]["counter"] == 7
        assert saved[0]["backend_pid"] is None
        assert saved[0]["supervisor_intentionally_stopped"] is True
    elif failure == "uncertain":
        assert out == common + (
            "  ⚠️  No se pudo determinar la identidad del backend rastreado (PID 101)\n"
            "     y el PID posiblemente sigue vivo (sonda de identidad degradada).\n"
            "     Fail-closed: NO se detiene frontend/supervisor y NO se limpia el estado.\n"
            "     Reintentá 'stop' cuando la sonda se recupere (ver logs/supervisor.log).\n"
        )
    else:
        suffixes = {
            "indeterminate": (
                "  ⚠️  Puerto 8000: probe final INDETERMINADO tras las paradas cooperativas (sonda degradada).\n"
                "     Fail-closed: NO se detiene frontend/supervisor y NO se limpia el estado.\n"
                "     Reintentá 'stop' cuando la sonda del puerto se recupere (ver logs/supervisor.log).\n"
            ),
            "occupied": (
                "  ⚠️  Puerto 8000 sigue ocupado por PID 999 tras las paradas cooperativas.\n"
                "     Fail-closed: NO se detiene frontend/supervisor y NO se limpia el estado.\n"
                "     Intervención del operador requerida (identificar/liberar el ocupante del puerto 8000).\n"
            ),
            "orphan": (
                "  ⚠️  Backend huérfano (PID 303) NO detenido (timeout) — fail-closed: no se mata.\n"
                "     La parada forzada de backends está deshabilitada (protocolo cooperativo).\n"
                "  ⚠️  Backend(s) huérfano(s) 303 sin parada cooperativa confirmada.\n"
                "     Fail-closed: NO se detiene frontend/supervisor y NO se limpia el estado.\n"
                "     Intervención del operador requerida (ver logs/supervisor.log).\n"
            ),
        }
        assert out == common + "  Backend (PID 101) detenido cooperativamente.\n" + suffixes[failure]
    if failure:
        assert "Todo detenido." not in out
        assert saved == []


@pytest.mark.parametrize("args,handler,kwargs", [
    # Plain start keeps the all-in-one mode explicitly (split=False clears a saved split flag).
    (["start"], "cmd_start", {"daemon": False, "split": False}),
    (["start", "--daemon"], "cmd_start", {"daemon": True, "split": False}),
    (["start", "--split"], "cmd_start", {"daemon": False, "split": True}),
    (["status"], "cmd_status", {}),
    (["log", "--lines", "3"], "cmd_log", {"lines": 3}),
    (["clear-l2-marker", "--force"], "cmd_clear_l2_marker", {"force": True}),
    (["clear-hf-marker"], "cmd_clear_hf_marker", {"force": False}),
])
def test_existing_cli_dispatch_unchanged(monkeypatch, capsys, args, handler, kwargs):
    calls = []
    def command(**actual):
        calls.append(actual)
        print("existing-command")
    monkeypatch.setattr(sup, handler, command)
    monkeypatch.setattr(sys, "argv", ["supervisor.py", *args])
    assert sup.main() is None
    assert calls == [kwargs]
    assert capsys.readouterr() == ("existing-command\n", "")
