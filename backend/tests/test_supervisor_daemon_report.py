"""Interactive daemon startup reporting without real processes."""
from types import SimpleNamespace

import pytest

from scripts import supervisor


FRESH = {'launch_nonce': 'nonce', 'backend_pid': 9}


def run_report(monkeypatch, *, states, hot, alive=True, split=False, wait_s=10,
               occupant=9, pre_backend_pid=None, status=None):
    clock = [0.0]
    states, hot = iter(states), iter(hot)
    last = {}

    def load():
        last['state'] = next(states, last.get('state', {}))
        return dict(last['state'])

    def hot_path(*args, **kwargs):
        last['hot'] = next(hot, last.get('hot'))
        return last['hot']

    calls = []
    monkeypatch.setattr(supervisor, '_load_state', load)
    monkeypatch.setattr(supervisor, '_is_port_8000_trusted', lambda: (True, occupant))
    monkeypatch.setattr(supervisor, '_trusted_get', hot_path)
    def show_status():
        calls.append('status')
        if status:
            status()
    monkeypatch.setattr(supervisor, 'cmd_status', show_status)
    proc = SimpleNamespace(pid=77, poll=lambda: None if alive else 1)
    result = supervisor._report_daemon_startup(
        split, proc=proc, nonce='nonce', pre_backend_pid=pre_backend_pid,
        wait_s=wait_s, poll_s=2,
        sleep=lambda n: clock.__setitem__(0, clock[0] + n), now=lambda: clock[0])
    return result, calls


def test_report_fresh_healthy(monkeypatch, capsys):
    result, calls = run_report(monkeypatch, states=[{}, FRESH, FRESH],
                               hot=[{'healthy': False}, {'healthy': True}])
    assert result is True and calls == ['status']
    assert '✅ Data arrancó en 4 s' in capsys.readouterr().out


def test_report_supervisor_exited_early(monkeypatch, capsys):
    result, calls = run_report(monkeypatch, states=[{}], hot=[], alive=False)
    assert result is False and calls == []
    out = capsys.readouterr().out
    assert 'El supervisor terminó al arrancar' in out and 'log --lines 100' in out


def test_report_adopted_backend(monkeypatch, capsys):
    result, calls = run_report(monkeypatch, states=[FRESH], hot=[{'healthy': True}],
                               split=True, pre_backend_pid=9)
    out = capsys.readouterr().out
    assert result is True and calls == ['status']
    assert '✅ Data arrancó' not in out
    assert 'backend que ya estaba corriendo' in out and 'modo split' in out


@pytest.mark.parametrize('state,occupant', [({'launch_nonce': 'old', 'backend_pid': 9}, 9), (FRESH, 42), (FRESH, None)])
def test_report_rejects_unenrolled_or_wrong_listener(monkeypatch, capsys, state, occupant):
    result, calls = run_report(monkeypatch, states=[state], hot=[{'healthy': True}],
                               occupant=occupant, wait_s=4)
    assert result is None and calls == []
    out = capsys.readouterr().out
    assert 'Data arrancó' not in out and 'sigue arrancando' in out


def test_report_timeout_when_hot_path_never_healthy(monkeypatch, capsys):
    result, calls = run_report(monkeypatch, states=[FRESH], hot=[{'healthy': False}], wait_s=4)
    assert result is None and calls == []
    out = capsys.readouterr().out
    assert 'supervisor.py status' in out and 'log --lines 100' in out


def test_status_encoding_failure_does_not_change_success(monkeypatch, capsys):
    def bad_status():
        raise UnicodeEncodeError('ascii', '✅', 0, 1, 'unsupported')
    result, calls = run_report(monkeypatch, states=[FRESH], hot=[{'healthy': True}], status=bad_status)
    out = capsys.readouterr().out
    assert result is True and calls == ['status']
    assert '✅ Data arrancó' in out and 'UTF-8' in out and 'sigue arrancando' not in out


def test_report_output_survives_cp1252(monkeypatch):
    import io
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding='cp1252')
    monkeypatch.setattr(supervisor.sys, 'stdout', stream)
    result, _ = run_report(monkeypatch, states=[FRESH], hot=[{'healthy': True}])
    stream.flush()
    assert result is True and b'Data arranc' in raw.getvalue()


def setup_start(monkeypatch, tmp_path, tty):
    state = {'supervisor_pid': None}
    monkeypatch.setattr(supervisor, 'LOGS_DIR', tmp_path)
    monkeypatch.setattr(supervisor, '_load_state', lambda: state.copy())
    monkeypatch.setattr(supervisor, '_save_state', lambda value: state.update(value))
    monkeypatch.setattr(supervisor.subprocess, 'Popen', lambda *args, **kwargs: SimpleNamespace(pid=43, poll=lambda: None))
    monkeypatch.setattr(supervisor.sys.stdout, 'isatty', lambda: tty)
    return state


def test_exited_interactive_wait_exits_nonzero(monkeypatch, tmp_path):
    setup_start(monkeypatch, tmp_path, True)
    monkeypatch.setattr(supervisor, '_report_daemon_startup', lambda *a, **k: False)
    with pytest.raises(SystemExit) as exc:
        supervisor.cmd_start(daemon=True)
    assert exc.value.code == 1


def test_timeout_interactive_wait_returns_normally(monkeypatch, tmp_path):
    setup_start(monkeypatch, tmp_path, True)
    monkeypatch.setattr(supervisor, '_report_daemon_startup', lambda *a, **k: None)
    assert supervisor.cmd_start(daemon=True) is None


def test_spawn_passes_nonce_and_preserves_arguments(monkeypatch, tmp_path):
    state = setup_start(monkeypatch, tmp_path, True)
    state['backend_pid'] = '9'
    calls = []
    proc = SimpleNamespace(pid=43, poll=lambda: None)
    monkeypatch.setattr(supervisor.uuid, 'uuid4', lambda: SimpleNamespace(hex='unique'))
    monkeypatch.setattr(supervisor.subprocess, 'Popen', lambda *a, **kw: calls.append((a, kw)) or proc)
    reports = []
    monkeypatch.setattr(supervisor, '_report_daemon_startup', lambda *a, **kw: reports.append((a, kw)) or True)
    supervisor.cmd_start(daemon=True, split=True)
    args, kwargs = calls[0]
    assert args == ([supervisor.sys.executable, str(supervisor.Path(supervisor.__file__).resolve()), 'start', '--split'],)
    assert kwargs == {'creationflags': supervisor.DETACHED_PROCESS | supervisor.CREATE_NEW_PROCESS_GROUP,
                      'stdout': supervisor.subprocess.DEVNULL, 'stderr': supervisor.subprocess.DEVNULL,
                      'cwd': str(supervisor.ROOT_DIR),
                      'env': {**supervisor.os.environ, 'RTB_SUPERVISOR_LAUNCH_NONCE': 'unique'}}
    assert reports[0][1]['proc'] is proc and reports[0][1]['nonce'] == 'unique'
    assert reports[0][1]['pre_backend_pid'] == 9
    assert 'RTB_SUPERVISOR_LAUNCH_NONCE' not in supervisor.os.environ


def test_stamp_consumes_nonce(monkeypatch):
    monkeypatch.setenv('RTB_SUPERVISOR_LAUNCH_NONCE', 'unique')
    saved = []
    monkeypatch.setattr(supervisor, '_save_state', lambda state: saved.append(dict(state)))
    monkeypatch.setattr(supervisor, '_get_process_info', lambda pid: None)
    state = {}
    supervisor._stamp_session_boot(state)
    assert state['launch_nonce'] == 'unique' and saved[0]['launch_nonce'] == 'unique'
    assert 'RTB_SUPERVISOR_LAUNCH_NONCE' not in supervisor.os.environ


@pytest.mark.parametrize('tty,wait,expected', [(False, True, False), (True, False, False), (True, True, True)])
def test_daemon_wait_gate(monkeypatch, tmp_path, tty, wait, expected):
    setup_start(monkeypatch, tmp_path, tty)
    calls = []
    monkeypatch.setattr(supervisor, '_report_daemon_startup', lambda *args, **kwargs: calls.append(True) or True)
    supervisor.cmd_start(daemon=True, wait=wait)
    assert bool(calls) is expected


@pytest.mark.parametrize('args,expected', [(['--daemon', '--no-wait'], {'daemon': True, 'split': False, 'wait': False}), (['--daemon'], {'daemon': True, 'split': False})])
def test_start_cli(monkeypatch, args, expected):
    calls = []
    monkeypatch.setattr(supervisor, 'cmd_start', lambda **kwargs: calls.append(kwargs))
    monkeypatch.setattr(supervisor.sys, 'argv', ['supervisor.py', 'start', *args])
    supervisor.main()
    assert calls == [expected]


@pytest.mark.parametrize('split,research,ai', [(True, False, False), (True, True, False), (True, False, True), (True, True, True), (False, False, False)])
def test_split_warnings(monkeypatch, tmp_path, capsys, split, research, ai):
    setup_start(monkeypatch, tmp_path, False)
    for key, enabled in [('RTB_DATA_RESEARCH_INPUTS', research), ('RTB_DATA_AI_INPUTS', ai)]:
        if enabled:
            monkeypatch.setenv(key, '1')
        else:
            monkeypatch.delenv(key, raising=False)
    supervisor.cmd_start(daemon=True, split=split)
    out = capsys.readouterr().out
    assert ('RTB_DATA_RESEARCH_INPUTS' in out) is (split and not research)
    assert ('Probabilístico en vivo (contexto/escenarios) de Lab responderá 503' in out) is (split and not research)
    assert ('RTB_DATA_AI_INPUTS' in out) is (split and not ai)
    assert ('la IA de Lab no podrá generar análisis' in out) is (split and not ai)
