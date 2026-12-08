import http.client
import importlib.util
import json
from pathlib import Path
import sys
import urllib.parse

import pytest

spec = importlib.util.spec_from_file_location('monitor_cli', Path(__file__).resolve().parents[2] / 'scripts/data_freshness_monitor.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

GOOD = {'healthy': True, 'aggtrade_age_ms': 1, 'websocket': {'connected': True}}
STALE = {**GOOD, 'aggtrade_age_ms': 20000}
DOWN = {**GOOD, 'websocket': {'connected': False}}


def run_cli(monkeypatch, samples, results, extra=()):
    attempts = []
    polls = iter(samples)
    responses = iter(results)
    class Response:
        def __init__(self, payload): self.payload = payload
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, size): return json.dumps(self.payload).encode()
    class Opener:
        def open(self, request, timeout):
            if isinstance(request, str):
                value = next(polls)
                if isinstance(value, Exception): raise value
                return Response(value)
            attempts.append(urllib.parse.parse_qs(request.data.decode())['text'][0])
            if not next(responses, True): raise http.client.HTTPException('secret URL')
            return Response({'ok': True})
    monkeypatch.setattr(m, 'OPENER', Opener())
    monkeypatch.setattr(sys, 'argv', ['monitor', '--no-expect-indicator-node', '--failures', '2', *extra])
    monkeypatch.setenv('RTB_MONITOR_TELEGRAM_TOKEN', '123:fake')
    monkeypatch.setenv('RTB_MONITOR_TELEGRAM_CHAT_ID', '123')
    remaining = len(samples)
    def sleep(_):
        nonlocal remaining
        remaining -= 1
        if not remaining: raise KeyboardInterrupt
    monkeypatch.setattr(m.time, 'sleep', sleep)
    assert m.main() == 0
    return attempts


@pytest.mark.parametrize('hot, recorder, status', [(GOOD, {'running': True}, 'sana'), (None, {'running': True}, 'health_unreachable'), (GOOD, {'running': False}, 'recorder_stopped')])
def test_send_test_once(monkeypatch, capsys, hot, recorder, status):
    calls = []
    monkeypatch.setenv('RTB_MONITOR_TELEGRAM_TOKEN', '123:fake')
    monkeypatch.setenv('RTB_MONITOR_TELEGRAM_CHAT_ID', '123')
    monkeypatch.setattr(sys, 'argv', ['monitor', '--send-test', '--expect-l2-recorder', '--no-expect-indicator-node'])
    monkeypatch.setattr(m, 'read_json', lambda url, timeout: hot if url.endswith('/hot-path') else recorder)
    monkeypatch.setattr(m, 'telegram', lambda *args: calls.append(args) or True)
    monkeypatch.setattr(m.time, 'sleep', lambda _: pytest.fail('unexpected sleep'))
    assert m.main() == 0
    assert calls == [('123:fake', '123', f'✅ RTB-Flow monitor: prueba de alerta. Data: {status}', 5)]
    assert capsys.readouterr().err == ''


def test_send_test_failure_redacted(monkeypatch, capsys):
    calls = []
    monkeypatch.setenv('RTB_MONITOR_TELEGRAM_TOKEN', '123:fake')
    monkeypatch.setenv('RTB_MONITOR_TELEGRAM_CHAT_ID', '123')
    monkeypatch.setattr(sys, 'argv', ['monitor', '--send-test'])
    monkeypatch.setattr(m, 'read_json', lambda *_: None)
    monkeypatch.setattr(m, 'telegram', lambda *args: calls.append(args) or False)
    assert m.main() == 1
    assert len(calls) == 1
    assert '123:fake' not in capsys.readouterr().err


def test_send_test_rejects_invalid_credentials_before_send(monkeypatch, capsys):
    monkeypatch.setenv('RTB_MONITOR_TELEGRAM_TOKEN', 'invalid-secret')
    monkeypatch.setenv('RTB_MONITOR_TELEGRAM_CHAT_ID', '123')
    monkeypatch.setattr(sys, 'argv', ['monitor', '--send-test'])
    monkeypatch.setattr(m, 'telegram', lambda *_: pytest.fail('unexpected send'))
    monkeypatch.setattr(m, 'read_json', lambda *_: pytest.fail('unexpected request'))
    with pytest.raises(SystemExit) as exc:
        m.main()
    assert exc.value.code == 2
    assert 'invalid-secret' not in capsys.readouterr().err


@pytest.mark.parametrize('delivery', [True, False])
def test_env_file_credentials_and_redaction(monkeypatch, tmp_path, capsys, delivery):
    env_file = tmp_path / 'monitor.env'
    env_file.write_text('# comment\nexport RTB_MONITOR_TELEGRAM_TOKEN="123:fileSecret"\nRTB_MONITOR_TELEGRAM_CHAT_ID=\'456\'\nOTHER_KEY=do-not-import\n', encoding='utf-8')
    monkeypatch.delenv('RTB_MONITOR_TELEGRAM_TOKEN', raising=False)
    monkeypatch.delenv('RTB_MONITOR_TELEGRAM_CHAT_ID', raising=False)
    monkeypatch.setattr(sys, 'argv', ['monitor', '--env-file', str(env_file), '--send-test'])
    monkeypatch.setattr(m, 'read_json', lambda *_: GOOD)
    calls = []
    monkeypatch.setattr(m, 'telegram', lambda *args: calls.append(args) or delivery)
    assert m.main() == (0 if delivery else 1)
    assert calls[0][:2] == ('123:fileSecret', '456')
    assert 'OTHER_KEY' not in m.os.environ
    assert 'RTB_MONITOR_TELEGRAM_TOKEN' not in m.os.environ
    assert '123:fileSecret' not in str(capsys.readouterr())


def test_env_precedence_and_missing_file(monkeypatch, tmp_path):
    env_file = tmp_path / 'monitor.env'
    env_file.write_text('RTB_MONITOR_TELEGRAM_TOKEN=123:file\nRTB_MONITOR_TELEGRAM_CHAT_ID=456\n')
    monkeypatch.setenv('RTB_MONITOR_TELEGRAM_TOKEN', '123:process')
    monkeypatch.setenv('RTB_MONITOR_TELEGRAM_CHAT_ID', '789')
    monkeypatch.setattr(m, 'read_json', lambda *_: GOOD)
    calls = []
    monkeypatch.setattr(m, 'telegram', lambda *args: calls.append(args) or True)
    for path in (env_file, tmp_path / 'missing'):
        monkeypatch.setattr(sys, 'argv', ['monitor', '--env-file', str(path), '--send-test'])
        assert m.main() == 0
    assert [call[:2] for call in calls] == [('123:process', '789')] * 2


@pytest.mark.parametrize('localappdata', [True, False])
def test_default_credentials_outside_repo(monkeypatch, tmp_path, capsys, localappdata):
    if localappdata:
        monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
        expected = tmp_path / 'RTB-Flow' / 'telegram_monitor.ini'
    else:
        monkeypatch.delenv('LOCALAPPDATA', raising=False)
        monkeypatch.setattr(m.Path, 'home', lambda: tmp_path)
        expected = tmp_path / '.rtb-flow' / 'telegram_monitor.ini'
    monkeypatch.delenv('RTB_MONITOR_TELEGRAM_TOKEN', raising=False)
    monkeypatch.delenv('RTB_MONITOR_TELEGRAM_CHAT_ID', raising=False)
    paths = []
    monkeypatch.setattr(m, 'monitor_credentials', lambda path: paths.append(Path(path)) or ('', ''))
    monkeypatch.setattr(sys, 'argv', ['monitor'])
    with pytest.raises(SystemExit) as exc:
        m.main()
    assert exc.value.code == 2
    assert paths == [expected]
    assert paths[0].name != '.env'
    assert not paths[0].resolve().is_relative_to(Path(__file__).resolve().parents[2])
    assert 'telegram_monitor.ini' in capsys.readouterr().err


def test_data_settings_with_separate_credentials(tmp_path, monkeypatch):
    monkeypatch.delenv('BINANCE_API_KEY', raising=False)
    monkeypatch.delenv('BINANCE_API_SECRET', raising=False)
    from backend.config import Settings
    data_env = tmp_path / 'data.env'
    data_env.write_text('BINANCE_API_KEY=dummy\nBINANCE_API_SECRET=dummy\n', encoding='utf-8')
    settings = Settings(_env_file=data_env)
    assert settings.binance_api_key == 'dummy'
    assert settings.binance_api_secret == 'dummy'


def test_unreadable_env_file_is_safe(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv('RTB_MONITOR_TELEGRAM_TOKEN', raising=False)
    monkeypatch.delenv('RTB_MONITOR_TELEGRAM_CHAT_ID', raising=False)
    monkeypatch.setattr(sys, 'argv', ['monitor', '--env-file', str(tmp_path), '--send-test'])
    with pytest.raises(SystemExit) as exc:
        m.main()
    assert exc.value.code == 2
    error = capsys.readouterr().err
    assert 'no se pudo leer' in error.lower()
    assert 'telegram_monitor.ini' in error and 'entorno' in error


def test_changing_failure_reason_is_one_incident(monkeypatch):
    assert run_cli(monkeypatch, [STALE, DOWN, STALE, GOOD], []) == [
        'ALERT: ws_disconnected', 'RECOVERY: ws_disconnected']


def test_failed_delivery_retains_order_and_observes_new_incident(monkeypatch):
    assert run_cli(monkeypatch, [STALE, STALE, GOOD, DOWN, DOWN, GOOD, GOOD, GOOD], [False, False, True, True, True, True]) == [
        'ALERT: trade_stale', 'ALERT: trade_stale', 'ALERT: trade_stale',
        'RECOVERY: trade_stale', 'ALERT: ws_disconnected', 'RECOVERY: ws_disconnected']


def test_http_exception_redacted_at_both_boundaries(monkeypatch, capsys):
    attempts = run_cli(monkeypatch, [http.client.HTTPException('secret URL'), DOWN, GOOD, GOOD], [False, True, True])
    assert attempts == ['ALERT: ws_disconnected', 'ALERT: ws_disconnected', 'RECOVERY: ws_disconnected']
    assert 'secret URL' not in str(capsys.readouterr())


def test_queue_overflow_warns_without_secrets_and_retries_once_per_poll(monkeypatch, capsys):
    samples = [item for _ in range(70) for item in (STALE, STALE, GOOD)]
    attempts = run_cli(monkeypatch, samples, [False] * len(samples))
    assert len(attempts) <= len(samples)
    assert set(attempts) == {'ALERT: trade_stale'}
    stderr = capsys.readouterr().err
    assert 'notification queue full' in stderr
    assert '123:fake' not in stderr and 'http' not in stderr


@pytest.mark.parametrize('url', ['http://[broken', 'http://localhost:invalid', 'http://localhost:99999'])
def test_invalid_origin_is_generic_cli_error(monkeypatch, capsys, url):
    monkeypatch.setattr(sys, 'argv', ['monitor', '--base-url', url])
    with pytest.raises(SystemExit) as exc:
        m.main()
    assert exc.value.code == 2
    assert 'Traceback' not in capsys.readouterr().err


@pytest.mark.parametrize('flag, bad', [('--heartbeat-hours', '24'), ('--heartbeat-hours', 'abc'), ('--repeat-intervals', '0'), ('--repeat-intervals', '-5')])
def test_invalid_new_cli_flags_exit_2(monkeypatch, capsys, flag, bad):
    monkeypatch.setenv('RTB_MONITOR_TELEGRAM_TOKEN', '123:fake')
    monkeypatch.setenv('RTB_MONITOR_TELEGRAM_CHAT_ID', '123')
    monkeypatch.setattr(sys, 'argv', ['monitor', flag, bad])
    with pytest.raises(SystemExit) as exc:
        m.main()
    assert exc.value.code == 2
    assert 'Traceback' not in capsys.readouterr().err


def test_cli_full_monitoring_with_hf_logs_repeat_and_heartbeat(monkeypatch, tmp_path):
    from datetime import datetime, timezone
    logs_dir = tmp_path / 'logs'
    logs_dir.mkdir()
    (logs_dir / 'supervisor_state.json').write_text(
        json.dumps({
            'in_cooldown': True,
            'cooldown_count': 4,
            'cooldown_until': '2026-12-05T18:00:41+00:00',
            'session_restart_count': 6,
            'supervisor_heartbeat_at': datetime.now(timezone.utc).isoformat(),
        }),
        encoding='utf-8',
    )
    (logs_dir / 'backend.log').write_text(
        'ValueError: simulated startup crash\n',
        encoding='utf-8',
    )
    log_file = logs_dir / 'monitor.log'

    responses = iter([
        None, None,  # tick 1: hot-path unreachable, l2 None (hf also None)
        None,
        None, None, None,  # tick 2 -> triggers ALERT
        GOOD, {'running': True, 'recording_since': '2026-12-05T18:00:00+00:00', 'current_session_diffs': 5},
        {'running': True, 'recording_since': '2026-12-05T18:00:00+00:00', 'current_session_snapshots': 3},
    ])
    sent = []
    monkeypatch.setenv('RTB_MONITOR_TELEGRAM_TOKEN', '123:fake')
    monkeypatch.setenv('RTB_MONITOR_TELEGRAM_CHAT_ID', '123')
    monkeypatch.setattr(
        sys, 'argv',
        [
            'monitor', '--failures', '2', '--no-expect-indicator-node',
            '--expect-l2-recorder', '--expect-hf-recorder',
            '--logs-dir', str(logs_dir),
            '--repeat-intervals', '900,3600',
            '--heartbeat-hours', '8',
            '--log-file', str(log_file),
        ],
    )
    monkeypatch.setattr(m, 'read_json', lambda url, timeout: next(responses))
    monkeypatch.setattr(m, 'telegram', lambda token, chat, msg, timeout: sent.append(msg) or True)
    hb_times = iter([datetime(2026, 12, 5, 7, 59), datetime(2026, 12, 5, 7, 59), datetime(2026, 12, 5, 8, 0)])
    monkeypatch.setattr(m, 'DailyHeartbeat', lambda hours: m.DailyHeartbeat.__new__(m.DailyHeartbeat) if False else type('HB', (), {
        'hours': frozenset(hours),
        'last_slot': None,
        'due': lambda self: (lambda n: n if n.hour in self.hours and self.last_slot != (n.date(), n.hour) and not setattr(self, 'last_slot', (n.date(), n.hour)) else None)(next(hb_times)),
    })())
    ticks = iter([1, 2, 3])
    def sleep(_):
        if next(ticks) == 3:
            raise KeyboardInterrupt
    monkeypatch.setattr(m.time, 'sleep', sleep)

    assert m.main() == 0
    assert any(msg.startswith('ALERT: health_unreachable | sup: cooldown activo (4, hasta 18:00 UTC), reinicios=6 | err: ValueError: simulated startup crash') for msg in sent)
    assert any(msg.startswith('RECOVERY (') and msg.endswith('): health_unreachable') for msg in sent)
    assert any('RTB-Flow heartbeat (08:00): Data OK | HF: 3 snaps | L2: 5 diffs | reinicios: 6' in msg for msg in sent)
    assert log_file.exists()
    assert '123:fake' not in log_file.read_text(encoding='utf-8')


def test_heartbeat_tick_does_not_double_retry_after_failed_delivery(monkeypatch, tmp_path):
    from datetime import datetime
    log_file = tmp_path / 'monitor.log'
    attempts = []
    monkeypatch.setenv('RTB_MONITOR_TELEGRAM_TOKEN', '123:fake')
    monkeypatch.setenv('RTB_MONITOR_TELEGRAM_CHAT_ID', '123')
    monkeypatch.setattr(
        sys, 'argv',
        ['monitor', '--failures', '1', '--heartbeat-hours', '8', '--log-file', str(log_file)],
    )
    monkeypatch.setattr(m, 'read_json', lambda url, timeout: None)
    monkeypatch.setattr(m, 'telegram', lambda token, chat, msg, timeout: attempts.append(msg) and False or False)
    hb_times = iter([datetime(2026, 12, 5, 8, 0)])
    monkeypatch.setattr(m, 'DailyHeartbeat', lambda hours: type('HB', (), {
        'due': lambda self: next(hb_times, None),
    })())
    def sleep(_):
        raise KeyboardInterrupt
    monkeypatch.setattr(m.time, 'sleep', sleep)

    assert m.main() == 0
    assert attempts == ['ALERT: health_unreachable']
    assert log_file.read_text(encoding='utf-8').count('SEND_FAILED') == 1
