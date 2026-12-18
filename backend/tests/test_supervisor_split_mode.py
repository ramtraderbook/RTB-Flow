"""Watchdog relaunch contracts, without spawning real processes."""
from types import SimpleNamespace

import pytest

from scripts import supervisor_watchdog as watchdog
from scripts import supervisor


@pytest.mark.parametrize("split, expected", [(True, ["start", "--split"]), (False, ["start"])])
def test_watchdog_relaunch_preserves_mode(monkeypatch, split, expected):
    state = {"supervisor_pid": 42, "split_mode": split}
    calls = []
    monkeypatch.setattr(watchdog, "_load_state", lambda: state)
    monkeypatch.setattr(watchdog, "_pid_liveness_probe", lambda pid: (False, None))
    monkeypatch.setattr(watchdog, "_reset_indeterminate_streak", lambda: None)
    monkeypatch.setattr(watchdog, "_acquire_launch_lock", lambda: True)
    monkeypatch.setattr(watchdog, "_release_launch_lock", lambda: None)
    monkeypatch.setattr(watchdog.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(watchdog.subprocess, "Popen", lambda args, **kwargs: calls.append(args) or SimpleNamespace(pid=43))
    monkeypatch.setattr(watchdog, "LOGS_DIR", watchdog.ROOT_DIR)

    assert watchdog.run_once() == watchdog.LAUNCH
    assert calls[0][2:] == expected


@pytest.mark.parametrize("split", [True, False])
def test_start_daemon_persists_requested_mode(monkeypatch, tmp_path, split):
    state = {"supervisor_pid": None, "split_mode": not split}
    calls = []
    monkeypatch.setattr(supervisor, "LOGS_DIR", tmp_path)
    monkeypatch.setattr(supervisor, "_load_state", lambda: state.copy())
    monkeypatch.setattr(supervisor, "_save_state", lambda value: state.update(value))
    monkeypatch.setattr(supervisor.subprocess, "Popen", lambda args, **kwargs: calls.append(args) or SimpleNamespace(pid=43))
    supervisor.cmd_start(daemon=True, split=split)
    assert state["split_mode"] is split
    assert calls[0][2:] == (["start", "--split"] if split else ["start"])


def test_split_persists_allowlisted_env_and_reinjects_backend(monkeypatch, tmp_path):
    values = {'RTB_DB_PATH': '/fixture/db', 'RTB_DATA_RESEARCH_INPUTS': '1', 'RTB_DATA_AI_INPUTS': '1', 'RTB_DATA_ALLOWED_NETWORKS': '127.0.0.1/32'}
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv('RTB_SECRET_TOKEN', 'do-not-persist')
    monkeypatch.delenv('DEPTH_L2_RAW_MAX_GB', raising=False)
    expected_env = {**values, 'DEPTH_L2_RAW_MAX_GB': '400'}
    disk = {'supervisor_pid': None}
    monkeypatch.setattr(supervisor, '_load_state', disk.copy)
    monkeypatch.setattr(supervisor, '_save_state', lambda state: disk.update(state))
    monkeypatch.setattr(supervisor, '_setup_logging', lambda: None)
    monkeypatch.setattr(supervisor.signal, 'signal', lambda *args: None)
    monkeypatch.setattr(supervisor, '_get_process_info', lambda pid: None)
    class BootReached(Exception): pass
    monkeypatch.setattr(supervisor, '_sweep_stale_depthhf_marker', lambda state: (_ for _ in ()).throw(BootReached()))
    with pytest.raises(BootReached):
        supervisor.cmd_start(daemon=False, split=True)
    assert disk['split_environment'] == expected_env
    assert 'do-not-persist' not in str(disk)
    for key in values:
        monkeypatch.delenv(key)
    calls = []
    monkeypatch.setattr(supervisor, 'LOGS_DIR', tmp_path)
    monkeypatch.setattr(supervisor, 'BACKEND_LOG_PATH', tmp_path / 'backend.log')
    monkeypatch.setattr(supervisor, '_rotate_backend_log', lambda **kwargs: False)
    monkeypatch.setattr(supervisor, '_remove_stale_coop_files', lambda *args: None)
    monkeypatch.setattr(supervisor, '_backend_python_executable', lambda env: 'python-test')
    monkeypatch.setattr(supervisor.subprocess, 'Popen', lambda args, **kwargs: calls.append(kwargs) or SimpleNamespace(pid=44))
    supervisor._start_uvicorn(state=disk)
    assert {key: calls[0]['env'][key] for key in expected_env} == expected_env


@pytest.mark.parametrize('split,port', [(True, 5174), (False, 5173)])
def test_frontend_launch_respects_profile_and_port(monkeypatch, tmp_path, split, port):
    calls = []
    probes = []
    monkeypatch.setattr(supervisor, 'FRONTEND_DIR', tmp_path)
    monkeypatch.setattr(supervisor, 'LOGS_DIR', tmp_path)
    monkeypatch.setattr(supervisor, 'FRONTEND_LOG_PATH', tmp_path / 'frontend.log')
    monkeypatch.setattr(supervisor, '_get_pid_from_port', lambda value: probes.append(value))
    monkeypatch.setattr(supervisor.subprocess, 'Popen', lambda args, **kwargs: calls.append((args, kwargs)) or SimpleNamespace(pid=44))
    state = {'split_mode': split}
    supervisor._ensure_frontend(state)
    assert probes == [port]
    args, kwargs = calls[0]
    if split:
        assert args == ['npm', 'run', 'dev', '--', '--port', '5174', '--strictPort']
        assert kwargs['env']['VITE_APP_PROFILE'] == 'data'
    else:
        assert args == ['npm', 'run', 'dev']
        assert 'env' not in kwargs
    assert state['frontend_pid'] == 44


@pytest.mark.parametrize('split,port', [(True, 5174), (False, 5173)])
@pytest.mark.parametrize('tracked', [True, False])
def test_status_frontend_port(monkeypatch, capsys, split, port, tracked):
    state = {'split_mode': split, 'frontend_pid': 44 if tracked else None}
    probes = []
    monkeypatch.setattr(supervisor, '_load_state', lambda: state)
    monkeypatch.setattr(supervisor, '_pid_alive', lambda pid: True)
    monkeypatch.setattr(supervisor, '_is_port_8000_trusted', lambda: (False, None))
    monkeypatch.setattr(supervisor, '_get_pid_from_port', lambda p: probes.append(p) or 44)
    supervisor.cmd_status()
    assert f'http://localhost:{port}' in capsys.readouterr().out
    assert probes == ([] if tracked else [port])


@pytest.mark.parametrize("split", [True, False])
def test_backend_launch_mode(monkeypatch, tmp_path, split):
    calls = []
    monkeypatch.delenv("RTB_LAB_EXTERNAL", raising=False)
    monkeypatch.delenv("DEPTH_L2_RAW_MAX_GB", raising=False)
    monkeypatch.setattr(supervisor, "LOGS_DIR", tmp_path)
    monkeypatch.setattr(supervisor, "BACKEND_LOG_PATH", tmp_path / "backend.log")
    monkeypatch.setattr(supervisor, "_rotate_backend_log", lambda **kwargs: False)
    monkeypatch.setattr(supervisor, "_remove_stale_coop_files", lambda *args: None)
    monkeypatch.setattr(supervisor, "_backend_python_executable", lambda env: "python-test")
    monkeypatch.setattr(supervisor.secrets, "token_hex", lambda n: f"token-{n}")
    monkeypatch.setattr(supervisor.subprocess, "Popen", lambda args, **kwargs: calls.append((args, kwargs)) or SimpleNamespace(pid=44))
    supervisor._start_uvicorn(state={"split_mode": split})
    args, kwargs = calls[0]
    assert args == ["python-test", str(supervisor.COOP_WRAPPER_PATH), "--app", "backend.main:app", "--app-dir", str(supervisor.ROOT_DIR), "--host", "0.0.0.0", "--port", "8000", "--control-dir", str(supervisor.COOP_CONTROL_DIR)]
    expected_env = supervisor.os.environ.copy()
    expected_env.update(RTB_BACKEND_INSTANCE_TOKEN="token-16", RTB_BACKEND_STOP_TOKEN="token-32")
    if split:
        expected_env.update(RTB_LAB_EXTERNAL="1", DEPTH_L2_RAW_MAX_GB="400")
    assert kwargs["env"] == expected_env


@pytest.mark.parametrize("split", [True, False])
def test_foreground_mode_does_not_depend_on_preboot_write(monkeypatch, split):
    disk = {"supervisor_pid": None, "split_mode": not split}

    class BootReached(Exception):
        pass

    def save(state):
        if state.get("supervisor_pid") is not None:
            disk.update(state)

    def at_startup(state):
        assert state["split_mode"] is split
        assert disk["split_mode"] is split
        raise BootReached

    monkeypatch.setattr(supervisor, "_load_state", disk.copy)
    monkeypatch.setattr(supervisor, "_save_state", save)
    monkeypatch.setattr(supervisor, "_setup_logging", lambda: None)
    monkeypatch.setattr(supervisor, "_get_process_info", lambda pid: None)
    monkeypatch.setattr(supervisor.signal, "signal", lambda *args: None)
    monkeypatch.setattr(supervisor, "_sweep_stale_depthhf_marker", at_startup)
    with pytest.raises(BootReached):
        supervisor.cmd_start(daemon=False, split=split)
