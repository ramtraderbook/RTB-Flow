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


@pytest.fixture(autouse=True)
def isolated_supervisor_state(monkeypatch, tmp_path):
    monkeypatch.setattr(sup, 'STATE_PATH', tmp_path / 'supervisor_state.json')
    monkeypatch.setattr(sup, 'LOGS_DIR', tmp_path)
    monkeypatch.setattr(sup, 'COOP_CONTROL_DIR', tmp_path)


def test_consume_markers_once_and_retain_newest(tmp_path, caplog):
    import json
    for pid in range(22):
        path = tmp_path / f'unclean-{pid}.json'
        path.write_text(json.dumps({'pid': pid, 'reason': 'lifespan_shutdown_failed', 'at': str(pid)}), encoding='utf-8')
        os.utime(path, (pid + 100, pid + 100))
    with caplog.at_level(logging.ERROR):
        assert len(sup._consume_unclean_markers(tmp_path)) == 22
        assert sup._consume_unclean_markers(tmp_path) == []
    assert len([r for r in caplog.records if r.levelno == logging.ERROR]) == 22
    assert {p.name for p in tmp_path.glob('*.acked.json')} == {f'unclean-{i}.acked.json' for i in range(2, 22)}
    assert not list(tmp_path.glob('unclean-[0-9]*.json')) or all(p.name.endswith('.acked.json') for p in tmp_path.glob('unclean-*.json'))


def test_warning_uses_newest_marker(tmp_path):
    import json
    assert sup._unclean_stop_warning(tmp_path) is None
    for pid, suffix in [(1, '.json'), (2, '.acked.json')]:
        path = tmp_path / f'unclean-{pid}{suffix}'
        path.write_text(json.dumps({'pid': pid, 'reason': 'lifespan_shutdown_failed', 'at': f'time-{pid}'}), encoding='utf-8')
        os.utime(path, (pid + 100, pid + 100))
    assert sup._unclean_stop_warning(tmp_path) == '⚠️  Última parada NO limpia: time-2 (PID 2, lifespan_shutdown_failed) — posible pérdida de buffer de recorders'


def test_live_without_receipt_still_blocks(monkeypatch):
    state = {}
    monkeypatch.setattr(sup, '_request_cooperative_backend_stop', lambda *a, **k: 'timeout')
    assert not sup._stop_backend_processes_fail_closed(state, [123], context='restart')


def _write_marker(directory, pid, at='2026-01-01T12:00:00+00:00', reason='lifespan_shutdown_failed'):
    import json
    path = directory / f'unclean-{pid}.json'
    path.write_text(json.dumps({'pid': pid, 'event': 'unclean_stop', 'reason': reason, 'at': at}), encoding='utf-8')
    return path


def _patch_cmd_stop_free_port(monkeypatch, state, saved):
    monkeypatch.setattr(sup, '_load_state', lambda: state)
    monkeypatch.setattr(sup, '_save_state', lambda s: saved.append(dict(s)))
    monkeypatch.setattr(sup, '_is_port_8000_trusted', lambda: (True, None))
    monkeypatch.setattr(sup, '_should_query_trusted_backend', lambda *a: False)
    monkeypatch.setattr(sup, '_find_rtb_backend_pids', lambda **kw: [])
    monkeypatch.setattr(sup, '_probe_port', lambda port: SimpleNamespace(state='free', pid=None))
    monkeypatch.setattr(sup, '_get_pid_from_port', lambda port: None)


def test_stop_and_status_show_marker_read_only(monkeypatch, capsys, tmp_path):
    marker = _write_marker(tmp_path, 123)
    saved = []
    _patch_cmd_stop_free_port(monkeypatch, {}, saved)
    assert sup.cmd_stop() == 0
    assert 'Última parada NO limpia: 2026-01-01T12:00:00+00:00 (PID 123, lifespan_shutdown_failed)' in capsys.readouterr().out
    sup.cmd_status()
    assert 'Última parada NO limpia' in capsys.readouterr().out
    assert marker.exists()  # readers never consume/ack
    assert all('last_unclean_stop' not in s and 'unclean_stop_pending' not in s for s in saved)


def test_first_stop_exit_without_receipt_writes_no_alert_state(monkeypatch, capsys):
    state = {'backend_pid': 123}
    saved = []
    _patch_cmd_stop_free_port(monkeypatch, state, saved)
    monkeypatch.setattr(sup, '_resolve_tracked_backend_for_stop', lambda s: ('proceed', 123))
    monkeypatch.setattr(sup, '_request_cooperative_backend_stop', lambda *a, **kw: 'exited')
    assert sup.cmd_stop() == 1
    assert 'NO terminó' in capsys.readouterr().out
    # JD-A-004: the CLI never writes alert/stop-protocol data, so a stale CLI
    # snapshot cannot clobber a newer backend_pid/token through this path.
    assert 'last_unclean_stop' not in state
    assert all('last_unclean_stop' not in s and 'unclean_stop_pending' not in s for s in saved)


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
    marker = tmp_path / f'unclean-{proc.pid}.json'
    assert marker.exists() is failure
    if failure:
        import json
        record = json.loads(marker.read_text(encoding='utf-8'))
        assert record['event'] == 'unclean_stop'
        assert record['pid'] == proc.pid
        assert record['reason'] == 'lifespan_shutdown_failed'


def _patch_restart(monkeypatch, scans, alive, stop_result, launched):
    monkeypatch.setattr(sup, '_beat', lambda *a: None)
    monkeypatch.setattr(sup, '_save_state', lambda s: None)
    monkeypatch.setattr(sup, '_get_backend_trust', lambda: sup.BackendTrust('free', None, 'free'))
    monkeypatch.setattr(sup, '_backend_identity_probe', lambda pid: True if alive[0] else False)
    monkeypatch.setattr(sup, '_scan_rtb_backend_pids', lambda *a, **kw: next(scans))
    monkeypatch.setattr(sup, '_find_rtb_backend_pids', lambda **kw: [])
    monkeypatch.setattr(sup, '_pid_liveness', lambda pid: alive[0])
    monkeypatch.setattr(sup, '_request_cooperative_backend_stop', lambda *a, **kw: stop_result[0])
    monkeypatch.setattr(sup.time, 'sleep', lambda _: None)
    monkeypatch.setattr(sup, '_start_uvicorn', lambda **kw: launched.append(kw) or SimpleNamespace(pid=456))
    monkeypatch.setattr(sup, '_wait_for_backend', lambda *a, **kw: True)
    monkeypatch.setattr(sup, '_record_restart_attempt', lambda *a, **kw: None)


def test_slow_failed_flush_marker_alerts_then_relaunches(monkeypatch, caplog, tmp_path):
    """JD-A-002: the supervisor stopped waiting (timeout); the backend later
    exits without receipt and leaves its own marker. The next cycle relaunches
    (owner decision) but only after logging the unclean stop."""
    state = {'backend_pid': 123}
    alive = [True]
    stop_result = ['timeout']
    launched = []
    _patch_restart(monkeypatch, iter([([], True)] * 4), alive, stop_result, launched)
    assert not sup._restart_backend(state, reason='dead')
    assert not launched
    _write_marker(tmp_path, 123)
    alive[0] = False
    with caplog.at_level(logging.ERROR):
        assert sup._restart_backend(state, reason='dead')
    assert state['backend_pid'] == 456
    assert len(launched) == 1
    assert 'Parada NO limpia del backend (PID 123' in caplog.text
    assert 'Relanzando el backend tras una parada NO limpia' in caplog.text
    assert (tmp_path / 'unclean-123.acked.json').exists()


@pytest.mark.parametrize('scans,stop', [
    ([([], False)], 'clean'),               # first scan inconclusive
    ([([], True), ([], False)], 'clean'),   # re-scan inconclusive
    ([([123], True)] * 2, 'refused'),       # live orphan refuses the stop
    ([([123], True)] * 2, 'timeout'),       # live orphan does not finish
])
def test_free_port_never_launches_next_to_possible_writer(monkeypatch, caplog, scans, stop):
    """JD-A-001: with port 8000 free, an inconclusive scan is never absence and
    a live orphan without a clean stop blocks the launch; nothing is persisted
    across cycles, so a recycled PID cannot lock recovery later."""
    launched = []
    _patch_restart(monkeypatch, iter(scans), [True], [stop], launched)
    state = {}
    with caplog.at_level(logging.ERROR):
        assert not sup._restart_backend(state, reason='dead')
    assert not launched
    assert 'unconfirmed_backend_pids' not in state and 'pending_coop_stop' not in state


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


def test_free_port_rescan_positive_evidence_joins_stop_set(monkeypatch):
    """A PID found only by the final re-scan (the collect scan failed silently)
    is a possible writer: it must receive the cooperative stop, never be
    ignored in favour of a launch."""
    launched = []
    stops = []
    _patch_restart(monkeypatch, iter([([], True), ([13579], True)]), [True], ['refused'], launched)
    monkeypatch.setattr(
        sup, '_request_cooperative_backend_stop',
        lambda state, pid, *a, **kw: stops.append(pid) or 'refused',
    )
    assert not sup._restart_backend({}, reason='dead')
    assert stops == [13579]
    assert not launched


def test_blocked_ack_logs_error_once_then_acks(monkeypatch, caplog, tmp_path):
    """Windows: an open reader can reject the ack rename; the ERROR must not
    repeat every cycle while the ack is retried."""
    _write_marker(tmp_path, 321)
    real_replace = os.replace
    blocked = [True]

    def flaky_replace(src, dst):
        if blocked[0]:
            raise PermissionError(13, 'in use')
        return real_replace(src, dst)

    monkeypatch.setattr(sup.os, 'replace', flaky_replace)
    sup._LOGGED_UNCLEAN_MARKERS.clear()
    with caplog.at_level(logging.ERROR):
        assert sup._consume_unclean_markers(tmp_path) == []
        assert sup._consume_unclean_markers(tmp_path) == []
        blocked[0] = False
        sup._consume_unclean_markers(tmp_path)
    assert caplog.text.count('Parada NO limpia del backend (PID 321') == 1
    assert (tmp_path / 'unclean-321.acked.json').exists()


def test_restart_never_discards_orphan_from_final_scan(monkeypatch):
    """JD-A-001 (verifier probe): a failed scan cannot erase a later positive observation."""
    real_find = sup._find_rtb_backend_pids
    launched = []
    scans = iter([([], True), ([], False), ([13579], True)])
    _patch_restart(monkeypatch, scans, [None], ['refused'], launched)
    monkeypatch.setattr(sup, '_find_rtb_backend_pids', real_find)
    assert not sup._restart_backend({}, initial_startup=True)
    assert not launched


def test_transient_marker_publish_failure_still_surfaces_alert(monkeypatch, tmp_path):
    """JD-A-002 (verifier probe): one transient marker write failure cannot erase the alert."""
    monkeypatch.setenv(wrapper.STOP_TOKEN_ENV, 'synthetic-token-123456789')
    server = SimpleNamespace(
        run=lambda: None, started=True, cooperative_stop_requested=True,
        _lifespan_shutdown_clean=False, force_exit=False,
    )
    monkeypatch.setattr(wrapper, 'CooperativeUvicornServer', lambda *a, **k: server)
    monkeypatch.setattr(wrapper, 'UNCLEAN_MARKER_RETRY_DELAY_S', 0)
    original = wrapper._atomic_write_json
    failures = []

    def fail_once(path, payload):
        if path.name.startswith('unclean-') and not failures:
            failures.append(path)
            raise PermissionError('transient sharing violation')
        original(path, payload)

    monkeypatch.setattr(wrapper, '_atomic_write_json', fail_once)
    assert wrapper.main([
        '--app', 'unused:app', '--app-dir', str(tmp_path),
        '--host', '127.0.0.1', '--port', '0', '--control-dir', str(tmp_path),
    ]) == 1
    assert len(failures) == 1
    assert not wrapper.receipt_path(tmp_path, os.getpid()).exists()
    assert 'Última parada NO limpia' in (sup._unclean_stop_warning(tmp_path) or '')


def test_accept_success_after_cancel_closes_socket():
    """AcceptEx completes just before the server cancels the outer future: the
    orphaned connection is closed instead of left to garbage collection."""
    loop = asyncio.new_event_loop()
    try:
        inner = loop.create_future()
        accept = wrapper.make_resilient_accept(loop, lambda listener: inner, logger=logging.getLogger('t'))
        outer = accept(SimpleNamespace(fileno=lambda: 3))
        closed = []
        inner.set_result((SimpleNamespace(close=lambda: closed.append(True)), ('127.0.0.1', 1)))
        outer.cancel()  # before the completion callback runs
        loop.run_until_complete(asyncio.sleep(0))
        assert outer.cancelled()
        assert closed == [True]
    finally:
        loop.close()


@pytest.mark.skipif(os.name != 'nt', reason='requires Windows file sharing')
@pytest.mark.parametrize('reused', [False, True], ids=['retry', 'pid-reuse'])
def test_blocked_ack_recognizes_actual_event(tmp_path, caplog, reused):
    path = _write_marker(tmp_path, 4321)
    first = sup._read_unclean_marker(path)
    current = first
    with caplog.at_level(logging.ERROR):
        with path.open('rb'):
            assert sup._consume_unclean_markers(tmp_path) == []
            assert sup._consume_unclean_markers(tmp_path) == []
        if reused:
            current = dict(first, at='2026-01-01T12:02:00+00:00')
            wrapper._atomic_write_json(path, current)
        assert sup._consume_unclean_markers(tmp_path) == [current]
        assert sup._consume_unclean_markers(tmp_path) == []
    assert not path.exists()
    assert sup._read_unclean_marker(tmp_path / 'unclean-4321.acked.json') == current
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    expected = [first, current] if reused else [first]
    assert len(errors) == len(expected)
    assert all(event['at'] in line for event, line in zip(expected, errors))
