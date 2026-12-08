from pathlib import Path
from types import SimpleNamespace

from scripts import indicator_node_supervisor as supervisor


def test_child_command_is_warm_and_uses_node_runner():
    command = supervisor.child_command()
    assert command[1].replace('\\', '/').endswith('scripts/run_indicator_node.py')
    assert command[2:] == ['--port', '8002']
    assert '--cold-start' not in command
    assert '.venv-nautilus' in command[0]


def test_repeated_warm_failures_stop_without_cold_fallback(monkeypatch, tmp_path):
    helper = supervisor._os_helpers
    monkeypatch.setattr(supervisor, 'LOGS', tmp_path)
    monkeypatch.setattr(helper, 'LOGS', tmp_path)
    monkeypatch.setattr(helper, 'STATE', tmp_path / 'state.json')
    monkeypatch.setattr(helper, 'STOP', tmp_path / 'stop.json')
    monkeypatch.setattr(helper, 'process_creation_time', lambda pid: 123)
    monkeypatch.setattr(supervisor.time, 'sleep', lambda seconds: None)
    launches = []
    def launch(command, **kwargs):
        launches.append(command)
        return SimpleNamespace(pid=100, returncode=1, poll=lambda: 1)
    monkeypatch.setattr(supervisor.subprocess, 'Popen', launch)
    assert supervisor.supervise() == 1
    assert len(launches) == 3
    assert all('--cold-start' not in command for command in launches)
    assert 'repeated warm startup failures' in helper.load_state()['reason']


def test_health_probe_uses_loopback_and_rejects_warming(monkeypatch):
    seen = []
    class Response:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, size): return b'{"status":"warming"}'
    class Opener:
        def open(self, url, timeout):
            seen.append((url, timeout))
            return Response()
    monkeypatch.setattr(supervisor.urllib.request, 'build_opener', lambda *args: Opener())
    assert supervisor.healthy() is False
    assert seen == [('http://127.0.0.1:8002/health', 5)]


def test_launcher_has_engine_override_and_crlf():
    raw = (Path(__file__).resolve().parents[2] / 'scripts/start_indicator_node.cmd').read_bytes()
    assert b'\r\n' in raw and b'\n' not in raw.replace(b'\r\n', b'')
    assert b'RTB_INDICATOR_NODE_ENGINE' in raw
    assert b'RTB_NATIVE_ENGINE' in raw
