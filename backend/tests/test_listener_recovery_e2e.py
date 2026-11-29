import asyncio
import logging
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from scripts import supervisor as sup
from scripts import cooperative_backend as wrapper


def test_exit_without_receipt_is_persisted_and_logged(monkeypatch, caplog):
    state = {'backend_pid': 123}
    saved = []
    monkeypatch.setattr(sup, '_save_state', lambda s: saved.append(dict(s)))
    monkeypatch.setattr(sup, '_request_cooperative_backend_stop', lambda *a, **k: 'exited')
    with caplog.at_level(logging.ERROR):
        assert not sup._stop_backend_processes_fail_closed(state, [123], context='restart')
    assert state['last_unclean_stop']['pid'] == 123
    assert state['last_unclean_stop']['context'] == 'restart'
    assert saved[-1]['last_unclean_stop'] == state['last_unclean_stop']
    assert 'parada NO limpia' in caplog.text


def test_live_without_receipt_still_blocks(monkeypatch):
    state = {}
    monkeypatch.setattr(sup, '_request_cooperative_backend_stop', lambda *a, **k: 'timeout')
    assert not sup._stop_backend_processes_fail_closed(state, [123], context='restart')
    assert 'last_unclean_stop' not in state


def test_stop_retry_warns_and_status_shows_unclean(monkeypatch, capsys):
    state = {'last_unclean_stop': {'at': '2026-01-01T12:00:00', 'pid': 123, 'context': 'stop', 'detail': 'exited'}}
    monkeypatch.setattr(sup, '_load_state', lambda: state)
    monkeypatch.setattr(sup, '_save_state', lambda s: None)
    monkeypatch.setattr(sup, '_is_port_8000_trusted', lambda: (True, None))
    monkeypatch.setattr(sup, '_should_query_trusted_backend', lambda *a: False)
    monkeypatch.setattr(sup, '_find_rtb_backend_pids', lambda **kw: [])
    monkeypatch.setattr(sup, '_probe_port', lambda port: SimpleNamespace(state='free', pid=None))
    monkeypatch.setattr(sup, '_get_pid_from_port', lambda port: None)
    assert sup.cmd_stop() == 0
    assert 'Última parada NO limpia' in capsys.readouterr().out
    sup.cmd_status()
    assert 'Última parada NO limpia' in capsys.readouterr().out


def test_first_stop_exit_without_receipt_is_persisted(monkeypatch, capsys):
    state = {'backend_pid': 123}
    monkeypatch.setattr(sup, '_load_state', lambda: state)
    monkeypatch.setattr(sup, '_save_state', lambda s: None)
    monkeypatch.setattr(sup, '_is_port_8000_trusted', lambda: (True, None))
    monkeypatch.setattr(sup, '_should_query_trusted_backend', lambda *a: False)
    monkeypatch.setattr(sup, '_resolve_tracked_backend_for_stop', lambda s: ('proceed', 123))
    monkeypatch.setattr(sup, '_request_cooperative_backend_stop', lambda *a, **kw: 'exited')
    assert sup.cmd_stop() == 1
    assert state['last_unclean_stop']['context'] == 'stop'
    assert 'NO terminó' in capsys.readouterr().out


@pytest.mark.parametrize('failure,expected', [(False, 0), (True, 1)])
def test_real_wrapper_receipt(tmp_path, failure, expected):
    root = Path(__file__).resolve().parents[2]
    fixture = root / 'backend' / 'tests' / 'fixtures'
    token = 'synthetic-token-0123456789'
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    env = {k: os.environ[k] for k in ('SYSTEMROOT', 'WINDIR', 'PATH', 'TEMP', 'TMP') if k in os.environ}
    env.update({'RTB_BACKEND_STOP_TOKEN': token, 'PYTHONDONTWRITEBYTECODE': '1', 'PROBE_FAIL_SHUTDOWN': str(int(failure))})
    proc = subprocess.Popen([sys.executable, str(root / 'scripts' / 'cooperative_backend.py'), '--app', 'probe_app:app', '--app-dir', str(fixture), '--host', '127.0.0.1', '--port', str(port), '--control-dir', str(tmp_path)], env=env, cwd=tmp_path, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                pytest.fail(f'wrapper exited early: {proc.returncode}')
            try:
                with socket.create_connection(('127.0.0.1', port), timeout=.2):
                    break
            except OSError:
                time.sleep(.05)
        else:
            pytest.fail('wrapper did not listen')
    finally:
        wrapper.write_stop_request(tmp_path, proc.pid, token)
    assert proc.wait(timeout=15) == expected
    assert wrapper.receipt_path(tmp_path, proc.pid).exists() is (not failure)


def test_restart_next_cycle_logs_and_relaunches(monkeypatch, caplog):
    state = {'backend_pid': 123}
    alive = [True]
    monkeypatch.setattr(sup, '_beat', lambda *a: None)
    monkeypatch.setattr(sup, '_save_state', lambda s: None)
    monkeypatch.setattr(sup, '_get_backend_trust', lambda: sup.BackendTrust('free', None, 'free'))
    monkeypatch.setattr(sup, '_backend_identity_probe', lambda pid: True if alive[0] else False)
    monkeypatch.setattr(sup, '_find_rtb_backend_pids', lambda **kw: [])
    monkeypatch.setattr(sup, '_pid_liveness', lambda pid: alive[0])
    monkeypatch.setattr(sup, '_request_cooperative_backend_stop', lambda *a, **kw: 'exited')
    monkeypatch.setattr(sup.time, 'sleep', lambda _: None)
    monkeypatch.setattr(sup, '_start_uvicorn', lambda **kw: SimpleNamespace(pid=456))
    monkeypatch.setattr(sup, '_wait_for_backend', lambda *a, **kw: True)
    monkeypatch.setattr(sup, '_record_restart_attempt', lambda *a, **kw: None)
    with caplog.at_level(logging.ERROR):
        assert not sup._restart_backend(state, reason='dead')
        alive[0] = False
        assert sup._restart_backend(state, reason='dead')
    assert state['last_unclean_stop']['pid'] == 123
    assert 'Relanzando tras' in caplog.text
    assert state['backend_pid'] == 456


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows IOCP only')
def test_application_accept_coro_reaches_handler():
    loop = wrapper.AcceptResilientProactorEventLoop()
    seen = []
    loop.set_exception_handler(lambda _, ctx: seen.append(ctx))
    async def accept_coro():
        raise ConnectionResetError('application failure')
    async def run():
        task = asyncio.create_task(accept_coro())
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        loop.call_exception_handler({'message': 'Task exception was never retrieved', 'future': task, 'exception': task.exception()})
    try:
        loop.run_until_complete(run())
        assert len(seen) == 1
    finally:
        loop.close()


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows IOCP only')
def test_iocp_helper_duplicate_is_suppressed():
    import types
    import asyncio.windows_events
    loop = wrapper.AcceptResilientProactorEventLoop()
    seen = []
    loop.set_exception_handler(lambda _, ctx: seen.append(ctx))
    async def helper():
        raise ConnectionResetError('synthetic IOCP error')
    code = helper.__code__.replace(co_qualname='IocpProactor.accept.<locals>.accept_coro', co_filename=asyncio.windows_events.__file__)
    synthetic = types.FunctionType(code, globals())
    async def run():
        task = asyncio.create_task(synthetic())
        await asyncio.sleep(0)
        loop.call_exception_handler({'message': 'Task exception was never retrieved', 'future': task, 'exception': task.exception()})
    try:
        loop.run_until_complete(run())
        assert seen == []
    finally:
        loop.close()
