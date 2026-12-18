"""Probe the split launcher without starting Data or touching its storage."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pytest

from scripts import supervisor
from scripts import supervisor_watchdog as watchdog


LAUNCHER = Path(__file__).resolve().parents[2] / "scripts" / "start_data_split.cmd"
CAP = "DEPTH_L2_RAW_MAX_GB"


@pytest.mark.skipif(os.name != "nt", reason="requires real Windows cmd.exe")
@pytest.mark.parametrize("override, expected", [
    (None, "400"), ("500", "500"), ("120.25", "120.25"), ("0", "0"), ("bad", "bad"),
])
def test_split_l2_cap_reaches_backend(monkeypatch, override, expected):
    with TemporaryDirectory() as scratch:
        root = Path(scratch)
        scripts = root / "scripts"
        scripts.mkdir()
        launcher = scripts / LAUNCHER.name
        launcher.write_bytes(LAUNCHER.read_bytes())
        # The only runnable target in the copy is a probe, not the real supervisor.
        (scripts / "supervisor.py").write_text(
            'import os, sys\n'
            'print("ARGS=" + " ".join(sys.argv[1:]))\n'
            f'print("CAP=" + os.environ.get("{CAP}", "<unset>"))\n'
            'sys.exit(7)\n',
            encoding="ascii",
        )
        system_root = os.environ["SystemRoot"]
        env = {"SystemRoot": system_root, "PATH": str(Path(sys.executable).parent)}
        if override is not None:
            env[CAP] = override
        probe = subprocess.run(
            [str(Path(system_root) / "System32" / "cmd.exe"), "/d", "/c", str(launcher)],
            cwd=root, env=env, capture_output=True, text=True, timeout=15,
        )
        assert probe.returncode == 7
        assert probe.stderr == ""
        lines = probe.stdout.splitlines()
        assert lines[:3] == [
            f'Base de datos: "{root / "rtbflow.db"}"',
            "Indicadores: nodo Rust (127.0.0.1:8002)",
            "ARGS=start --split --daemon",
        ]
        assert lines[3:] == [f"CAP={expected}"]
        assert set(root.iterdir()) == {scripts}

        # Observe both real supervisor spawn boundaries with Popen stubbed out.
        calls = []
        monkeypatch.setenv(CAP, lines[3].removeprefix("CAP="))
        monkeypatch.setenv("RTB_DATA_RESEARCH_INPUTS", "1")
        monkeypatch.setenv("RTB_DATA_AI_INPUTS", "1")
        monkeypatch.setattr(supervisor, "LOGS_DIR", root)
        monkeypatch.setattr(supervisor, "BACKEND_LOG_PATH", root / "backend.log")
        monkeypatch.setattr(supervisor, "COOP_CONTROL_DIR", root)
        monkeypatch.setattr(supervisor, "_backend_log_handle", None)
        monkeypatch.setattr(supervisor, "_load_state", dict)
        monkeypatch.setattr(supervisor, "_save_state", lambda state: None)
        monkeypatch.setattr(supervisor, "_backend_python_executable", lambda env: "fake-python")
        monkeypatch.setattr(supervisor, "_remove_stale_coop_files", lambda *args: None)
        monkeypatch.setattr(supervisor.subprocess, "Popen", lambda args, **kw: (
            calls.append((args, kw["env"])) or SimpleNamespace(pid=43)
        ))
        supervisor.cmd_start(daemon=True, split=True, wait=False)
        (daemon_args, daemon_env), = calls
        assert daemon_args[2:] == ["start", "--split"]
        assert daemon_env[CAP] == expected

        monkeypatch.setenv(CAP, daemon_env[CAP])
        try:
            supervisor._start_uvicorn(state={"split_mode": True})
            _, backend_env = calls[1]
            assert backend_env["RTB_LAB_EXTERNAL"] == "1"
            assert backend_env[CAP] == ("400" if expected == "bad" else expected)
        finally:
            if supervisor._backend_log_handle is not None:
                supervisor._backend_log_handle.close()


@pytest.mark.parametrize("override, expected, legacy", [
    ("500", "500", False), ("0", "0", False), ("120.25", "120.25", False),
    ("not-a-cap", "400", False), ("NaN", "400", False), ("-1", "400", False),
    pytest.param(None, "400", False, id="direct-split-unset"),
    pytest.param(None, "400", True, id="pre-upgrade-state"),
])
def test_split_l2_cap_survives_watchdog_recovery(monkeypatch, override, expected, legacy):
    with TemporaryDirectory() as scratch:
        root = Path(scratch)
        state = {"supervisor_pid": None, "split_mode": True}
        calls = []

        def spawn(args, **kwargs):
            calls.append((args, kwargs["env"]))
            return SimpleNamespace(pid=43)

        monkeypatch.setattr(supervisor, "LOGS_DIR", root)
        monkeypatch.setattr(supervisor, "BACKEND_LOG_PATH", root / "backend.log")
        monkeypatch.setattr(supervisor, "COOP_CONTROL_DIR", root)
        monkeypatch.setattr(supervisor, "_backend_log_handle", None)
        monkeypatch.setattr(supervisor, "_load_state", state.copy)
        monkeypatch.setattr(supervisor, "_save_state", state.update)
        monkeypatch.setattr(supervisor, "_backend_python_executable", lambda env: "fake-python")
        monkeypatch.setattr(supervisor, "_remove_stale_coop_files", lambda *args: None)
        monkeypatch.setattr(supervisor.subprocess, "Popen", spawn)
        monkeypatch.setattr(watchdog, "LOGS_DIR", root)
        monkeypatch.setattr(watchdog, "_load_state", state.copy)
        monkeypatch.setattr(watchdog, "_pid_liveness_probe", lambda pid: (False, None))
        monkeypatch.setattr(watchdog, "_reset_indeterminate_streak", lambda: None)
        monkeypatch.setattr(watchdog, "_acquire_launch_lock", lambda: True)
        monkeypatch.setattr(watchdog, "_release_launch_lock", lambda: None)
        monkeypatch.setattr(watchdog.time, "sleep", lambda seconds: None)
        monkeypatch.setenv("RTB_DATA_RESEARCH_INPUTS", "1")
        monkeypatch.setenv("RTB_DATA_AI_INPUTS", "1")
        if override is None:
            monkeypatch.delenv(CAP, raising=False)
        else:
            monkeypatch.setenv(CAP, override)
        if legacy:
            # A real pre-upgrade split state had the input flags but no cap key.
            state.update(supervisor_pid=42, split_environment={
                "RTB_DATA_RESEARCH_INPUTS": "1", "RTB_DATA_AI_INPUTS": "1",
            })
        else:
            supervisor.cmd_start(daemon=True, split=True, wait=False)
            assert state["split_environment"].get(CAP) == expected

        monkeypatch.delenv(CAP, raising=False)
        before_recovery = state.copy()
        before_spawn = len(calls)
        assert watchdog.run_once() == watchdog.LAUNCH
        (recovery_args, recovery_env), = calls[before_spawn:]
        assert recovery_args[2:] == ["start", "--split"]
        assert recovery_env.get(CAP) == expected
        assert state == before_recovery
        assert not list(root.iterdir())

        monkeypatch.setenv(CAP, recovery_env[CAP])
        supervisor._record_split_environment(state, split=True)
        assert state["split_environment"][CAP] == expected
        try:
            supervisor._start_uvicorn(state=state)
            (_, backend_env), = calls[before_spawn + 1:]
            assert backend_env["RTB_LAB_EXTERNAL"] == "1"
            assert backend_env[CAP] == expected
        finally:
            if supervisor._backend_log_handle is not None:
                supervisor._backend_log_handle.close()


def test_generic_l2_recorder_keeps_90_gib_cap():
    from backend.recorder.depth_l2_raw_recorder import DepthL2RawRecorder

    with TemporaryDirectory() as scratch:
        recorder = DepthL2RawRecorder(data_dir=scratch, symbol="btcusdt")
        status = recorder.get_status()
        assert status["config"]["max_gb"] == 90.0
        assert status["status"] == "stopped"
        assert not list(Path(scratch).iterdir())
