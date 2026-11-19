"""Interactive daemon startup reporting without real processes."""
from types import SimpleNamespace

import pytest

from scripts import supervisor


SPAWN = '2026-11-19T12:00:00+00:00'


def run_report(monkeypatch, *, states, hot, alive=True, split=False, wait_s=10):
    """Drive the report with a fake clock; `states`/`hot` are per-poll sequences."""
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
    monkeypatch.setattr(supervisor, '_pid_liveness', lambda pid: alive)
    monkeypatch.setattr(supervisor, '_is_port_8000_trusted', lambda: (True, 42))
    monkeypatch.setattr(supervisor, '_trusted_get', hot_path)
    monkeypatch.setattr(supervisor, 'cmd_status', lambda: calls.append('status'))
    ok = supervisor._report_daemon_startup(
        split, spawned_pid=77, spawned_at=SPAWN, wait_s=wait_s, poll_s=2,
        sleep=lambda n: clock.__setitem__(0, clock[0] + n), now=lambda: clock[0])
    return ok, calls


FRESH = {'supervisor_identity_pid': 77, 'backend_pid': 9, 'backend_started_at': '2026-11-19T12:00:05+00:00'}


def test_report_success_requires_fresh_backend_and_healthy_hot_path(monkeypatch, capsys):
    ok, calls = run_report(monkeypatch, states=[{}, FRESH, FRESH],
                           hot=[None, {'healthy': False}, {'healthy': True}])
    assert ok is True and calls == ['status']
    assert '✅ Data arrancó en 6 s' in capsys.readouterr().out


def test_report_supervisor_exited_early(monkeypatch, capsys):
    ok, calls = run_report(monkeypatch, states=[{}], hot=[None], alive=False)
    out = capsys.readouterr().out
    assert ok is False and calls == []
    assert 'El supervisor terminó al arrancar' in out and 'log --lines 100' in out


def test_report_adopted_backend_is_not_fresh_success(monkeypatch, capsys):
    adopted = {'supervisor_identity_pid': 77, 'backend_pid': 9, 'backend_started_at': '2026-11-19T11:00:00+00:00'}
    ok, calls = run_report(monkeypatch, states=[adopted], hot=[{'healthy': True}], split=True)
    out = capsys.readouterr().out
    assert ok is True and calls == ['status']
    assert '✅ Data arrancó' not in out
    assert 'backend que ya estaba corriendo' in out and 'modo split' in out


def test_report_old_supervisor_state_is_not_success(monkeypatch, capsys):
    old = {'supervisor_identity_pid': 12, 'backend_pid': 9, 'backend_started_at': '2026-11-19T12:00:05+00:00'}
    ok, calls = run_report(monkeypatch, states=[old], hot=[{'healthy': True}], wait_s=4)
    out = capsys.readouterr().out
    assert ok is False and calls == []
    assert 'sigue arrancando' in out


def test_report_timeout_when_hot_path_never_healthy(monkeypatch, capsys):
    ok, calls = run_report(monkeypatch, states=[FRESH], hot=[{'healthy': False}], wait_s=4)
    out = capsys.readouterr().out
    assert ok is False and calls == []
    assert 'supervisor.py status' in out and 'log --lines 100' in out


def test_report_output_survives_cp1252(monkeypatch):
    import io
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding='cp1252')
    monkeypatch.setattr(supervisor.sys, 'stdout', stream)
    ok, _ = run_report(monkeypatch, states=[FRESH], hot=[{'healthy': True}])
    stream.flush()
    assert ok is True and b'Data arranc' in raw.getvalue()


def test_failed_interactive_wait_exits_nonzero(monkeypatch, tmp_path):
    state = {'supervisor_pid': None}
    monkeypatch.setattr(supervisor, 'LOGS_DIR', tmp_path)
    monkeypatch.setattr(supervisor, '_load_state', lambda: state.copy())
    monkeypatch.setattr(supervisor, '_save_state', lambda value: state.update(value))
    monkeypatch.setattr(supervisor.subprocess, 'Popen', lambda *a, **k: SimpleNamespace(pid=43))
    monkeypatch.setattr(supervisor.sys.stdout, 'isatty', lambda: True)
    monkeypatch.setattr(supervisor, '_report_daemon_startup', lambda *a, **k: False)
    with pytest.raises(SystemExit) as exc:
        supervisor.cmd_start(daemon=True)
    assert exc.value.code == 1


def setup_start(monkeypatch, tmp_path, tty):
    state = {'supervisor_pid': None}
    monkeypatch.setattr(supervisor, 'LOGS_DIR', tmp_path)
    monkeypatch.setattr(supervisor, '_load_state', lambda: state.copy())
    monkeypatch.setattr(supervisor, '_save_state', lambda value: state.update(value))
    monkeypatch.setattr(supervisor.subprocess, 'Popen', lambda *args, **kwargs: SimpleNamespace(pid=43))
    monkeypatch.setattr(supervisor.sys.stdout, 'isatty', lambda: tty)


@pytest.mark.parametrize('tty,wait,expected', [(False, True, False), (True, False, False), (True, True, True)])
def test_daemon_wait_gate(monkeypatch, tmp_path, tty, wait, expected):
    setup_start(monkeypatch, tmp_path, tty)
    calls = []
    monkeypatch.setattr(supervisor, '_report_daemon_startup', lambda *args, **kwargs: calls.append(True) or True, raising=False)
    supervisor.cmd_start(daemon=True, wait=wait)
    assert bool(calls) is expected


def test_no_wait_cli(monkeypatch):
    calls = []
    monkeypatch.setattr(supervisor, 'cmd_start', lambda **kwargs: calls.append(kwargs))
    monkeypatch.setattr(supervisor.sys, 'argv', ['supervisor.py', 'start', '--daemon', '--no-wait'])
    supervisor.main()
    assert calls[0]['wait'] is False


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
