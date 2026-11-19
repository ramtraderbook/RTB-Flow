"""Interactive daemon startup reporting without real processes."""
from types import SimpleNamespace

import pytest

from scripts import supervisor


def test_report_waits_until_status_is_available(monkeypatch, capsys):
    clock = [0.0]
    probes = iter([None, None, {}])
    calls = []
    monkeypatch.setattr(supervisor, '_is_port_8000_trusted', lambda: (True, 42))
    monkeypatch.setattr(supervisor, '_trusted_get', lambda *args, **kwargs: next(probes))
    monkeypatch.setattr(supervisor, 'cmd_status', lambda: calls.append('status'))
    supervisor._report_daemon_startup(False, wait_s=10, poll_s=2,
        sleep=lambda n: clock.__setitem__(0, clock[0] + n), now=lambda: clock[0])
    assert '✅ Data arrancó en 4 s' in capsys.readouterr().out
    assert calls == ['status']


def test_report_timeout(monkeypatch, capsys):
    clock = [0.0]
    monkeypatch.setattr(supervisor, '_is_port_8000_trusted', lambda: (False, None))
    monkeypatch.setattr(supervisor, 'cmd_status', lambda: pytest.fail('unexpected status'))
    supervisor._report_daemon_startup(False, wait_s=4, poll_s=2,
        sleep=lambda n: clock.__setitem__(0, clock[0] + n), now=lambda: clock[0])
    out = capsys.readouterr().out
    assert 'sigue arrancando' in out
    assert 'supervisor.py status' in out and 'log --lines 100' in out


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
    monkeypatch.setattr(supervisor, '_report_daemon_startup', lambda *args, **kwargs: calls.append(True), raising=False)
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
