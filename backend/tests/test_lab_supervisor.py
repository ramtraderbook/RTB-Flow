import pathlib
import io
import importlib
import sys
from types import SimpleNamespace

import pytest


@pytest.fixture(autouse=True)
def disable_fidelity_auto_refresh(monkeypatch):
    monkeypatch.setenv('RTB_LAB_FIDELITY_AUTO_REFRESH', '0')


@pytest.fixture
def lab(monkeypatch, tmp_path):
    monkeypatch.setenv('RTB_LAB_SUPERVISOR_LOGS_DIR', str(tmp_path))
    monkeypatch.setenv('RTB_LAB_RESEARCH_DATA_PORT', '12345')
    from scripts import lab_supervisor
    return importlib.reload(lab_supervisor)


def test_instance_bound_health(lab, monkeypatch):
    class Response:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, size):
            assert size <= 65536
            return self.body
    response = Response()
    monkeypatch.setattr(lab.urllib.request, 'build_opener', lambda *args: SimpleNamespace(open=lambda *a, **k: response))
    for body, expected in [(b'{"service":"rtb-flow-lab","instance":"mine"}', True),
                           (b'{"service":"rtb-flow-lab","instance":"foreign"}', False),
                           (b'not json', False)]:
        response.body = body
        assert lab.healthy(8001, 'mine') is expected
    assert lab.healthy(8001) is True


def test_status_instance_and_legacy(lab, monkeypatch, capsys):
    monkeypatch.setattr(lab, 'verified_identity', lambda *args: True)
    monkeypatch.setattr(lab, 'healthy', lambda port=None, instance=None: instance is None)
    lab.save_state({'pid': 42, 'instance': 'mine'})
    lab.status()
    assert 'no responde' in capsys.readouterr().out
    lab.save_state({'pid': 42})
    lab.status()
    assert '(sin verificación de instancia)' in capsys.readouterr().out


def test_launch(lab, monkeypatch):
    calls = []
    monkeypatch.setattr(lab.subprocess, 'Popen', lambda *a, **kw: calls.append((a, kw)) or SimpleNamespace(pid=42))
    proc = lab.launch_child()
    args, kw = calls[0]
    assert proc.pid == 42
    assert args[0] == [sys.executable, '-m', 'backend.lab_app']
    assert kw['cwd'] == lab.ROOT
    assert kw['env']['RTB_LAB_PORT'] == '8001'
    assert kw['env']['RTB_LAB_RESEARCH_DATA_PORT'] == '12345'


def test_child_nonce_isolation(lab, monkeypatch):
    monkeypatch.setenv('RTB_LAB_LAUNCH_NONCE', 'launch')
    monkeypatch.setenv('RTB_LAB_INSTANCE_TOKEN', 'foreign')
    calls = []
    monkeypatch.setattr(lab.subprocess, 'Popen', lambda *a, **kw: calls.append(kw) or SimpleNamespace(pid=42))
    lab.launch_child('own')
    assert calls[0]['env']['RTB_LAB_INSTANCE_TOKEN'] == 'own'
    assert 'RTB_LAB_LAUNCH_NONCE' not in calls[0]['env']


def test_wait_rejects_foreign_listener_then_accepts_matching_instance(lab, monkeypatch, capsys):
    clock = [0]
    monkeypatch.setattr(lab.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(lab.time, 'sleep', lambda n: clock.__setitem__(0, clock[0] + n))
    monkeypatch.setattr(lab, 'load_state', lambda: {'launch': 'launch', 'instance': 'mine', 'pid': 42})
    monkeypatch.setattr(lab, 'verified_identity', lambda *args: True)
    monkeypatch.setattr(lab, 'status', lambda: None)
    class Response:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, size):
            return lab.json.dumps({'service': 'rtb-flow-lab', 'instance': 'foreign' if clock[0] < 2 else 'mine'}).encode()
    monkeypatch.setattr(lab.urllib.request, 'build_opener', lambda *args: SimpleNamespace(open=lambda *a, **k: Response()))
    assert lab.wait_for_health(SimpleNamespace(poll=lambda: None), 'launch') == 0
    assert clock[0] == 2
    assert 'Lab arrancó en 2 s' in capsys.readouterr().out


def test_launch_mismatch_does_not_succeed(lab, monkeypatch, capsys):
    clock = [0]
    monkeypatch.setattr(lab.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(lab.time, 'sleep', lambda n: clock.__setitem__(0, clock[0] + n))
    monkeypatch.setattr(lab, 'load_state', lambda: {'session': 'other', 'launch': 'old', 'instance': 'old-instance', 'pid': 42})
    monkeypatch.setattr(lab, 'verified_identity', lambda *args: True)
    monkeypatch.setattr(lab, 'healthy', lambda *args: pytest.fail('foreign launch probed'))
    assert lab.wait_for_health(SimpleNamespace(poll=lambda: None), 'new') == 1
    assert 'no respondió' in capsys.readouterr().out


def test_relaunch_generates_fresh_instance_and_pops_nonce(lab, monkeypatch):
    monkeypatch.setenv('RTB_LAB_LAUNCH_NONCE', 'launch')
    instances = []
    def launch(instance):
        assert 'RTB_LAB_LAUNCH_NONCE' not in lab.os.environ
        instances.append(instance)
        assert lab.load_state()['launch'] == 'launch'
        if len(instances) == 2:
            raise KeyboardInterrupt
        return SimpleNamespace(pid=42, poll=lambda: 1)
    monkeypatch.setattr(lab, 'launch_child', launch)
    monkeypatch.setattr(lab, 'restart_delay', lambda *args: None)
    with pytest.raises(KeyboardInterrupt):
        lab.supervise()
    assert len(instances) == 2 and instances[0] != instances[1]
    assert lab.load_state()['instance'] == instances[0]
    assert 'RTB_LAB_LAUNCH_NONCE' not in lab.load_state()['environment']


def test_venv_launcher(lab, monkeypatch):
    monkeypatch.setattr(lab, 'WINDOWS', True)
    monkeypatch.setattr(lab.sys, 'prefix', 'venv')
    monkeypatch.setattr(lab.sys, 'base_prefix', 'base')
    monkeypatch.setattr(lab.sys, '_base_executable', 'base-python', raising=False)
    executable, env = lab.child_environment()
    assert executable == 'base-python'
    assert env['__PYVENV_LAUNCHER__'] == sys.executable


def test_restart_backoff_and_cooldown(lab, monkeypatch):
    sleeps = []
    monkeypatch.setattr(lab.time, 'sleep', sleeps.append)
    monkeypatch.setattr(lab.time, 'monotonic', lambda: 100)
    history = []
    for count in range(1, lab.COOLDOWN_RESTARTS + 1):
        lab.restart_delay(count, history)
    assert sleeps[:2] == [lab.BACKOFF_BASE, lab.BACKOFF_BASE * 2]
    assert sum(sleeps[2:]) == lab.COOLDOWN_SECONDS
    assert max(sleeps[2:]) <= 1
    assert history == []


def test_cooldown_stop_releases_supervisor_lock(lab, monkeypatch):
    sleeps = []
    lock = SimpleNamespace(close=lambda: sleeps.append('closed'))
    monkeypatch.setattr(lab, 'acquire_lock', lambda: lock)
    monkeypatch.setattr(lab, 'process_creation_time', lambda pid: 123)
    monkeypatch.setattr(lab, 'launch_child', lambda *args: SimpleNamespace(pid=42, poll=lambda: 1))
    monkeypatch.setattr(lab.time, 'monotonic', lambda: 100)
    def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 3:
            state = lab.load_state()
            lab.STOP.write_text(lab.json.dumps({'session': state['session']}), encoding='utf-8')
    monkeypatch.setattr(lab.time, 'sleep', sleep)
    monkeypatch.setattr(sys, 'argv', ['lab_supervisor.py', 'start'])
    assert lab.main() == 0
    assert sleeps[-1] == 'closed'
    assert sleeps[2] <= 1
    assert len(sleeps) == 4


def test_foreground_interrupt_stops_owned_child_and_releases_lock(lab, monkeypatch):
    events = []
    child = SimpleNamespace(pid=42, poll=lambda: None,
                            terminate=lambda: events.append('terminate'),
                            wait=lambda timeout: events.append(('wait', timeout)))
    monkeypatch.setattr(lab, 'acquire_lock', lambda: SimpleNamespace(close=lambda: events.append('closed')))
    monkeypatch.setattr(lab, 'process_creation_time', lambda pid: 123)
    monkeypatch.setattr(lab, 'launch_child', lambda *args: child)
    monkeypatch.setattr(lab.time, 'sleep', lambda seconds: (_ for _ in ()).throw(KeyboardInterrupt()))
    monkeypatch.setattr(sys, 'argv', ['lab_supervisor.py', 'start'])
    assert lab.main() == 0
    assert events == ['terminate', ('wait', 10), 'closed']


def test_exit_causes_restart(lab, monkeypatch):
    launched = []
    monkeypatch.setattr(lab, 'launch_child', lambda *args: launched.append(1) or SimpleNamespace(pid=42, poll=lambda: 1))
    monkeypatch.setattr(lab, 'save_state', lambda state: None)
    monkeypatch.setattr(lab, 'restart_delay', lambda *a: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        lab.supervise()
    assert launched == [1]


def test_restart_logs_child_exit_before_delay(lab, monkeypatch, caplog):
    monkeypatch.setattr(lab, 'launch_child', lambda *args: SimpleNamespace(pid=42, poll=lambda: 17))
    monkeypatch.setattr(lab, 'restart_delay', lambda *a: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        lab.supervise()
    assert ('root', 30, 'Lab exited with code 17') in caplog.record_tuples


def test_restart_logs_health_failure_before_termination(lab, monkeypatch, caplog):
    events = []
    child = SimpleNamespace(pid=42, poll=lambda: None,
                            terminate=lambda: events.append('terminate'),
                            wait=lambda timeout: events.append(('wait', timeout)))
    monkeypatch.setattr(lab, 'launch_child', lambda *args: child)
    monkeypatch.setattr(lab, 'healthy', lambda *args: False)
    monkeypatch.setattr(lab.time, 'sleep', lambda seconds: None)
    monkeypatch.setattr(lab, 'restart_delay', lambda *a: (_ for _ in ()).throw(KeyboardInterrupt()))
    def terminate():
        assert ('root', 30, 'Lab health check failed 3 times (timeout 5s); terminating') in caplog.record_tuples
        events.append('terminate')
    child.terminate = terminate
    with pytest.raises(KeyboardInterrupt):
        lab.supervise()
    assert events == ['terminate', ('wait', 10)]
    assert not any('Lab exited with code' in record.message for record in caplog.records)


@pytest.mark.parametrize('command,expected', [('other process', 1), ('python -m backend.lab_app', 0), (None, 1)])
def test_stop_identity(lab, monkeypatch, capsys, command, expected):
    lab.save_state({'pid': 42, 'pid_created': 123, 'supervisor_pid': None, 'restart_count': 0})
    monkeypatch.setattr(lab, 'process_creation_time', lambda pid: 123 if pid == 42 else None)
    killed = []
    monkeypatch.setattr(lab, 'process_command', lambda pid: command)
    monkeypatch.setattr(lab, 'terminate_pid', lambda pid, created=None: killed.append(pid))
    assert lab.stop() == expected
    assert killed == ([42] if expected == 0 else [])
    assert capsys.readouterr().out


def test_stop_waits_for_supervisor_and_child(lab, monkeypatch, capsys):
    lab.save_state({'pid': 42, 'pid_created': 123, 'supervisor_pid': 43, 'supervisor_created': 456, 'session': 's'})
    running = {42: 123, 43: 456}
    sleeps = []
    monkeypatch.setattr(lab, 'process_creation_time', lambda pid: running.get(pid))
    monkeypatch.setattr(lab, 'process_command', lambda pid: 'python -m backend.lab_app' if pid == 42 else 'python lab_supervisor.py start')
    def sleep(_):
        sleeps.append(1)
        assert lab.load_state()['stopped'] is True
        running.clear()
    monkeypatch.setattr(lab.time, 'sleep', sleep)
    assert lab.stop() == 0
    assert sleeps == [1]
    assert 'Stopped Lab' in capsys.readouterr().out


def test_stop_timeout_does_not_claim_success(lab, monkeypatch, capsys):
    lab.save_state({'pid': 42, 'pid_created': 123, 'supervisor_pid': 43, 'supervisor_created': 456, 'session': 's'})
    monkeypatch.setattr(lab, 'process_creation_time', lambda pid: {42: 123, 43: 456}.get(pid))
    monkeypatch.setattr(lab, 'process_command', lambda pid: 'python -m backend.lab_app' if pid == 42 else 'python lab_supervisor.py start')
    clock = iter([0, 0, 31])
    monkeypatch.setattr(lab.time, 'monotonic', lambda: next(clock))
    monkeypatch.setattr(lab.time, 'sleep', lambda _: None)
    assert lab.stop() == 1
    output = capsys.readouterr().out
    assert 'timeout' in output.lower()
    assert 'Stopped Lab' not in output


def test_status(lab, monkeypatch, capsys):
    lab.save_state({'pid': 42, 'pid_created': 123, 'restart_count': 3})
    monkeypatch.setattr(lab, 'process_creation_time', lambda pid: 123)
    monkeypatch.setattr(lab, 'process_command', lambda pid: 'python -m backend.lab_app')
    monkeypatch.setattr(lab, 'healthy', lambda port=None, instance=None: True)
    lab.status()
    out = capsys.readouterr().out
    assert all(part in out for part in ('PID 42', 'Responde', 'Reinicios:    3'))


def test_stop_during_restart_delay_wins(lab, monkeypatch):
    launched = []
    monkeypatch.setattr(lab, 'launch_child', lambda *args: launched.append(1) or SimpleNamespace(pid=42, poll=lambda: 1))
    monkeypatch.setattr(lab, 'process_command', lambda pid: 'python -m backend.lab_app')
    monkeypatch.setattr(lab, 'process_creation_time', lambda pid: 123)
    monkeypatch.setattr(lab, 'terminate_pid', lambda pid, created=None: None)
    original_save = lab.save_state
    def racing_save(state):
        if state.get('restart_count') == 1:
            assert lab.stop() == 0
        original_save(state)
    monkeypatch.setattr(lab, 'save_state', racing_save)
    monkeypatch.setattr(lab, 'restart_delay', lambda *args: None)
    lab.supervise()
    assert launched == [1]
    assert lab.load_state().get('stopped') is True


@pytest.mark.parametrize('field,command', [('pid', 'python -m backend.lab_app'), ('supervisor_pid', 'python scripts/lab_supervisor.py start')])
def test_duplicate_start_refused(lab, monkeypatch, capsys, field, command):
    lab.save_state({field: 42, 'pid_created' if field == 'pid' else 'supervisor_created': 123})
    monkeypatch.setattr(lab, 'process_creation_time', lambda pid: 123)
    monkeypatch.setattr(lab, 'process_command', lambda pid: command)
    monkeypatch.setattr(lab, 'supervise', lambda: pytest.fail('duplicate launched'))
    monkeypatch.setattr(sys, 'argv', ['lab_supervisor.py', 'start'])
    assert lab.main() == 1
    assert capsys.readouterr().out


def test_stop_during_backoff_when_child_is_dead(lab, monkeypatch):
    launched = []
    monkeypatch.setattr(lab, 'launch_child', lambda *args: launched.append(1) or SimpleNamespace(pid=42, poll=lambda: 1))
    monkeypatch.setattr(lab, 'process_command', lambda pid: 'python lab_supervisor.py start' if pid == lab.os.getpid() else None)
    monkeypatch.setattr(lab, 'pid_alive', lambda pid: pid == lab.os.getpid())
    alive = [True]
    monkeypatch.setattr(lab, 'process_creation_time', lambda pid: 123 if pid == lab.os.getpid() and alive[0] else None)
    monkeypatch.setattr(lab.time, 'sleep', lambda _: alive.__setitem__(0, False))
    monkeypatch.setattr(lab, 'terminate_pid', lambda pid, created=None: pytest.fail('dead child signalled'))
    def stop_once(*args):
        assert lab.stop() == 0
    monkeypatch.setattr(lab, 'restart_delay', stop_once)
    lab.supervise()
    assert launched == [1]
    assert lab.load_state()['stopped'] is True


def test_health_failure_restarts_child(lab, monkeypatch):
    events = []
    child = SimpleNamespace(pid=42, poll=lambda: None, terminate=lambda: events.append('terminate'), wait=lambda timeout: events.append(('wait', timeout)))
    monkeypatch.setattr(lab, 'launch_child', lambda *args: child)
    monkeypatch.setattr(lab.time, 'sleep', lambda seconds: None)
    monkeypatch.setattr(lab, 'healthy', lambda *args: False)
    monkeypatch.setattr(lab, 'restart_delay', lambda *args: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        lab.supervise()
    assert events == ['terminate', ('wait', 10)]
    assert lab.load_state()['restart_count'] == 1


def test_daemon_launch_arguments(lab, monkeypatch):
    calls = []
    monkeypatch.setattr(lab, 'WINDOWS', False)
    monkeypatch.setattr(lab.subprocess, 'Popen', lambda *args, **kwargs: calls.append((args, kwargs)))
    monkeypatch.setattr(sys, 'argv', ['lab_supervisor.py', 'start', '--daemon'])
    assert lab.main() == 0
    args, kwargs = calls[0]
    assert args[0] == [sys.executable, str(lab.Path(lab.__file__).resolve()), 'start']
    assert kwargs.pop('env')['RTB_LAB_SUPERVISOR_CHILD'] == '1'
    assert kwargs == {'cwd': lab.ROOT, 'stdin': lab.subprocess.DEVNULL, 'stdout': lab.subprocess.DEVNULL, 'stderr': lab.subprocess.DEVNULL, 'start_new_session': True}


def test_start_refuses_held_lock(lab, monkeypatch, capsys):
    monkeypatch.setattr(lab, 'acquire_lock', lambda: None, raising=False)
    monkeypatch.setattr(lab, 'supervise', lambda: pytest.fail('launched'))
    monkeypatch.setattr(sys, 'argv', ['lab_supervisor.py', 'start'])
    assert lab.main() == 1
    assert capsys.readouterr().out


def test_stop_during_launch_waits_and_kills_on_timeout(lab, monkeypatch):
    events = []
    def wait(timeout):
        events.append(('wait', timeout))
        if len(events) == 2:
            raise lab.subprocess.TimeoutExpired('child', timeout)
    child = SimpleNamespace(pid=42, poll=lambda: None, terminate=lambda: events.append('terminate'), kill=lambda: events.append('kill'), wait=wait)
    def launch(*args):
        state = lab.load_state()
        lab.STOP.write_text(lab.json.dumps({'session': state['session']}), encoding='utf-8')
        return child
    monkeypatch.setattr(lab, 'launch_child', launch)
    monkeypatch.setattr(lab, 'process_creation_time', lambda pid: 123, raising=False)
    lab.supervise()
    assert events == ['terminate', ('wait', 10), 'kill', ('wait', 10)]


@pytest.mark.parametrize('actual', [None, 456])
def test_stop_rejects_missing_or_changed_creation_time(lab, monkeypatch, actual):
    lab.save_state({'pid': 42, 'pid_created': 123})
    monkeypatch.setattr(lab, 'process_command', lambda pid: 'python -m backend.lab_app')
    monkeypatch.setattr(lab, 'process_creation_time', lambda pid: actual, raising=False)
    monkeypatch.setattr(lab, 'terminate_pid', lambda pid, created=None: pytest.fail('wrong process killed'))
    assert lab.stop() == 1
    assert not lab.STOP.exists()


@pytest.mark.parametrize('port', ['8000', '08000', '0', '65536', '-1', '1.2', 'abc', ' 8001'])
def test_start_rejects_invalid_port(lab, monkeypatch, capsys, port):
    monkeypatch.setenv('RTB_LAB_PORT', port)
    monkeypatch.setattr(sys, 'argv', ['lab_supervisor.py', 'start'])
    monkeypatch.setattr(lab, 'supervise', lambda: pytest.fail('started'))
    assert lab.main() == 2
    assert 'RTB_LAB_PORT' in capsys.readouterr().err


def test_health_handles_bad_status_line(lab, monkeypatch):
    import http.client

    class FakeOpener:
        def open(self, request, timeout):
            raise http.client.BadStatusLine('invalid')

    monkeypatch.setattr(lab.urllib.request, 'build_opener', lambda *h: FakeOpener())
    assert lab.healthy() is False


def test_health_no_redirect(lab, monkeypatch):
    """Stdlib probe: fixed loopback URL, no proxies, no redirect following."""
    monkeypatch.setenv('RTB_LAB_PORT', '8001')
    seen = {}

    class FakeOpener:
        def open(self, request, timeout):
            seen['url'], seen['timeout'] = request.full_url, timeout
            class Response:
                status = 200
                def __enter__(self): return self
                def __exit__(self, *args): seen['closed'] = True
            return Response()

    def build_opener(*handlers):
        seen['handlers'] = handlers
        return FakeOpener()

    monkeypatch.setattr(lab.urllib.request, 'build_opener', build_opener)
    assert lab.healthy()
    assert seen['closed'] is True
    assert seen['url'] == 'http://127.0.0.1:8001/api/lab/health' and seen['timeout'] == 5
    proxies = [h for h in seen['handlers'] if isinstance(h, lab.urllib.request.ProxyHandler)]
    assert proxies and proxies[0].proxies == {}
    assert any(isinstance(h, lab._NoRedirect) for h in seen['handlers'])


def test_health_rejects_redirect_response(lab, monkeypatch):
    monkeypatch.setenv('RTB_LAB_PORT', '8001')

    class FakeOpener:
        def open(self, request, timeout):
            class Response:
                status = 302
                def __enter__(self): return self
                def __exit__(self, *args): pass
            return Response()

    monkeypatch.setattr(lab.urllib.request, 'build_opener', lambda *h: FakeOpener())
    assert not lab.healthy()


def test_supervisor_imports_without_requests(monkeypatch):
    """The Lab supervisor runs under .venv-nautilus, which has no `requests`."""
    import importlib.util
    import sys
    monkeypatch.setitem(sys.modules, 'requests', None)
    path = pathlib.Path(__file__).resolve().parents[2] / 'scripts' / 'lab_supervisor.py'
    spec = importlib.util.spec_from_file_location('lab_supervisor_no_requests', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert hasattr(module, 'healthy')


def test_status_does_not_probe_stale_identity(lab, monkeypatch, capsys):
    lab.save_state({'pid': 42, 'pid_created': 123})
    monkeypatch.setattr(lab, 'process_creation_time', lambda pid: 456)
    monkeypatch.setattr(lab, 'process_command', lambda pid: 'python -m backend.lab_app')
    monkeypatch.setattr(lab, 'healthy', lambda: pytest.fail('stale identity probed'))
    lab.status()
    assert '🔴 Detenido' in capsys.readouterr().out


def test_recorded_environment_allowlist(lab, monkeypatch):
    monkeypatch.setenv('RTB_LAB_GENERATOR', '1')
    monkeypatch.setenv('SECRET_TOKEN', 'secret')
    monkeypatch.setattr(lab, 'launch_child', lambda *args: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        lab.supervise()
    env = lab.load_state()['environment']
    assert env['RTB_LAB_GENERATOR'] == '1'
    assert env['RTB_LAB_RESEARCH_DATA_PORT'] == '12345'
    assert 'SECRET_TOKEN' not in env
    assert set(env) <= {'RTB_DB_PATH', 'RTB_LAB_GENERATOR', 'RTB_LAB_AI', 'RTB_LAB_AI_DATA_PORT', 'RTB_LAB_RESEARCH_DATA_PORT', 'RTB_LAB_PORT'}


def test_panel_details(lab, monkeypatch, capsys, tmp_path):
    db = tmp_path / 'db'; db.touch()
    lab.save_state({'pid': 42, 'started_at': '2026-11-19T11:42:00+00:00', 'restart_count': 2,
                    'environment': {'RTB_DB_PATH': str(db), 'RTB_LAB_GENERATOR': '1', 'RTB_LAB_AI': '1'}})
    monkeypatch.setattr(lab, 'verified_identity', lambda *args: True)
    monkeypatch.setattr(lab, 'healthy', lambda port=None, instance=None: True)
    lab.status()
    out = capsys.readouterr().out
    for text in ('Corriendo (PID 42)', '2026-11-19 11:42 UTC', 'hace', 'Responde en http://127.0.0.1:8001', str(db), 'activo', 'activa', '5173'):
        assert text in out
    monkeypatch.setattr(lab, 'healthy', lambda port=None, instance=None: False)
    lab.status()
    assert 'Proceso vivo pero no responde todavía' in capsys.readouterr().out


@pytest.mark.parametrize('db', ['', 'relative.db', '<invalid>', '/nonexistent/db'])
def test_status_invalid_db_and_flags(lab, monkeypatch, capsys, db):
    lab.save_state({'stopped': True, 'environment': {'RTB_DB_PATH': db}})
    monkeypatch.setattr(lab, 'verified_identity', lambda *args: False)
    lab.status()
    out = capsys.readouterr().out
    for text in ('Detenido', 'detenido a pedido', 'sin RTB_DB_PATH válido', 'RTB_LAB_GENERATOR=1', 'RTB_LAB_AI=1'):
        assert text in out


@pytest.mark.parametrize('daemon', [False, True])
def test_start_warns(lab, monkeypatch, capsys, daemon):
    monkeypatch.delenv('RTB_DB_PATH', raising=False)
    monkeypatch.delenv('RTB_LAB_GENERATOR', raising=False)
    monkeypatch.delenv('RTB_LAB_AI', raising=False)
    monkeypatch.setattr(lab, 'acquire_lock', lambda: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(lab, 'supervise', lambda: None)
    monkeypatch.setattr(lab.subprocess, 'Popen', lambda *a, **kw: None)
    monkeypatch.setattr(sys, 'argv', ['lab_supervisor.py', 'start'] + (['--daemon'] if daemon else []))
    assert lab.main() == 0
    out = capsys.readouterr().out
    assert all(s in out for s in ('⚠️', 'RTB_DB_PATH', 'RTB_LAB_GENERATOR=1', 'RTB_LAB_AI=1'))


@pytest.mark.parametrize('db', ['', 'relative.db', '<invalid>', '/nonexistent/db'])
def test_start_invalid_db_warning(lab, monkeypatch, capsys, db):
    monkeypatch.setenv('RTB_DB_PATH', db)
    monkeypatch.setattr(lab, 'acquire_lock', lambda: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(lab, 'supervise', lambda: None)
    monkeypatch.setattr(sys, 'argv', ['lab_supervisor.py', 'start'])
    assert lab.main() == 0
    assert 'sin RTB_DB_PATH válido' in capsys.readouterr().out


def test_start_valid_environment_no_warnings(lab, monkeypatch, capsys, tmp_path):
    db = tmp_path / 'db'; db.touch()
    monkeypatch.setenv('RTB_DB_PATH', str(db))
    monkeypatch.setenv('RTB_LAB_GENERATOR', '1')
    monkeypatch.setenv('RTB_LAB_AI', '1')
    monkeypatch.setattr(lab, 'acquire_lock', lambda: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(lab, 'supervise', lambda: None)
    monkeypatch.setattr(sys, 'argv', ['lab_supervisor.py', 'start'])
    assert lab.main() == 0
    assert capsys.readouterr().out == ''


@pytest.mark.parametrize('tty,no_wait,success', [(True, False, True), (True, False, False), (False, False, False), (True, True, False)])
def test_daemon_wait(lab, monkeypatch, capsys, tty, no_wait, success):
    clock = [0]
    monkeypatch.setattr(lab.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(lab.time, 'sleep', lambda n: clock.__setitem__(0, clock[0] + n))
    monkeypatch.setattr(sys.stdout, 'isatty', lambda: tty)
    monkeypatch.setattr(lab, 'healthy', lambda port=None, instance=None: success and clock[0] >= 2)
    monkeypatch.setattr(lab, 'status', lambda: print('PANEL'))
    monkeypatch.setattr(lab, 'load_state', lambda: {'session': 'new', 'pid': 42, 'launch': 'nonce', 'instance': 'instance'} if clock[0] >= 1 else {})
    monkeypatch.setattr(lab.uuid, 'uuid4', lambda: SimpleNamespace(hex='nonce'))
    monkeypatch.setattr(lab, 'verified_identity', lambda state, field: bool(state.get('pid')))
    monkeypatch.setattr(lab.subprocess, 'Popen', lambda *a, **kw: SimpleNamespace(poll=lambda: None))
    monkeypatch.setattr(sys, 'argv', ['lab_supervisor.py', 'start', '--daemon'] + (['--no-wait'] if no_wait else []))
    assert lab.main() == (1 if tty and not no_wait and not success else 0)
    out = capsys.readouterr().out
    if tty and not no_wait:
        if success:
            assert '✅ Lab arrancó en 2 s' in out and 'PANEL' in out
        else:
            assert clock[0] >= 90 and 'status' in out and 'log --lines 100' in out
    else:
        assert clock[0] == 0 and 'PANEL' not in out


def test_cp1252_output(lab, monkeypatch):
    stream = io.TextIOWrapper(io.BytesIO(), encoding='cp1252')
    monkeypatch.setattr(sys, 'stdout', stream)
    lab.status()
    lab.warn_launch_environment()
    stream.flush()
    assert b'RTB-Flow Lab' in stream.buffer.getvalue()
    assert b'RTB_DB_PATH' in stream.buffer.getvalue()


def test_child_marker_suppresses_warnings_and_is_not_inherited(lab, monkeypatch, capsys):
    monkeypatch.setenv('RTB_LAB_SUPERVISOR_CHILD', '1')
    monkeypatch.setattr(lab, 'acquire_lock', lambda: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(lab, 'supervise', lambda: None)
    monkeypatch.setattr(sys, 'argv', ['lab_supervisor.py', 'start'])
    assert lab.main() == 0
    assert capsys.readouterr().out == ''
    assert 'RTB_LAB_SUPERVISOR_CHILD' not in lab.child_environment()[1]


def test_status_recorded_port(lab, monkeypatch, capsys):
    lab.save_state({'pid': 42, 'environment': {'RTB_LAB_PORT': '8123'}})
    monkeypatch.setenv('RTB_LAB_PORT', '8999')
    monkeypatch.setattr(lab, 'verified_identity', lambda *a: True)
    seen = []
    monkeypatch.setattr(lab, 'healthy', lambda port=None, instance=None: seen.append(port) or True)
    lab.status()
    assert seen == [8123]
    assert ':8123' in capsys.readouterr().out


def test_status_invalid_recorded_port(lab, monkeypatch, capsys):
    lab.save_state({'pid': 42, 'environment': {'RTB_LAB_PORT': '8000'}})
    monkeypatch.setattr(lab, 'verified_identity', lambda *a: True)
    monkeypatch.setattr(lab, 'healthy', lambda *a: pytest.fail('invalid port probed'))
    lab.status()
    assert 'RTB_LAB_PORT' in capsys.readouterr().out


def test_daemon_old_session_and_early_exit(lab, monkeypatch, capsys):
    lab.save_state({'session': 'old'})
    clock = [0]
    monkeypatch.setattr(lab.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(lab.time, 'sleep', lambda n: clock.__setitem__(0, clock[0] + n))
    monkeypatch.setattr(sys.stdout, 'isatty', lambda: True)
    monkeypatch.setattr(lab, 'verified_identity', lambda state, field: bool(state.get('pid')) and field == 'pid')
    monkeypatch.setattr(lab, 'healthy', lambda *a: pytest.fail('old session probed'))
    monkeypatch.setattr(lab.subprocess, 'Popen', lambda *a, **kw: SimpleNamespace(poll=lambda: 1 if clock[0] >= 2 else None))
    monkeypatch.setattr(sys, 'argv', ['lab_supervisor.py', 'start', '--daemon'])
    assert lab.main() == 1
    assert 'log --lines 100' in capsys.readouterr().out


def test_health_cannot_target_data_port(lab, monkeypatch):
    monkeypatch.setenv("RTB_LAB_PORT", "8000")
    monkeypatch.setattr(lab.urllib.request, "build_opener",
                        lambda *h: pytest.fail("Data port probed"))
    assert not lab.healthy()


def test_stop_rejects_data_with_lab_text_in_app_dir(lab, monkeypatch):
    lab.save_state({"pid": 42, "pid_created": 123})
    monkeypatch.setattr(lab, "process_creation_time",
                        lambda pid: 123 if pid == 42 else None)
    monkeypatch.setattr(
        lab, "process_command",
        lambda pid: ("python -m uvicorn backend.main:app "
                     "--app-dir /fixture/backend.lab_app --port 8000")
        if pid == 42 else None,
    )
    monkeypatch.setattr(lab, "terminate_pid",
                        lambda pid, created=None: pytest.fail("Data PID signalled"))
    assert lab.stop() == 1
    assert not lab.STOP.exists()


def test_no_data_targets(lab):
    source = lab.Path(lab.__file__).read_text(encoding='utf-8')
    import inspect
    assert 'backend.main' not in inspect.getsource(lab.launch_child)
    import re
    assert not re.search(r'(?<![\da-fA-F])8000(?![\da-fA-F])', source)


def test_terminate_refuses_when_handle_identity_changed(lab, monkeypatch):
    """A recycled PID (e.g. Data) has another creation time: never signal it."""
    if lab.WINDOWS:
        import os
        own = lab.process_creation_time(os.getpid())
        with pytest.raises(OSError):
            lab.terminate_pid(os.getpid(), (own or 0) + 1)
    else:
        monkeypatch.setattr(lab, 'process_creation_time', lambda pid: 1)
        monkeypatch.setattr(lab.os, 'pidfd_open', lambda pid: 99, raising=False)
        monkeypatch.setattr(lab.os, 'close', lambda fd: None)
        monkeypatch.setattr(lab.signal, 'pidfd_send_signal', lambda *a: pytest.fail('signalled'), raising=False)
        with pytest.raises(OSError):
            lab.terminate_pid(42, 2)
