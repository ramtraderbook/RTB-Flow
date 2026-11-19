import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location('monitor', Path(__file__).resolve().parents[2] / 'scripts/data_freshness_monitor.py')
monitor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(monitor)


def test_health_contract_and_recorder():
    good = {'healthy': True, 'aggtrade_age_ms': 1, 'websocket': {'connected': True}}
    assert monitor.classify(good, None, False) == 'ok'
    assert monitor.classify({**good, 'aggtrade_age_ms': None}, None, False) == 'trade_unknown'
    assert monitor.classify({**good, 'aggtrade_age_ms': 15001}, None, False) == 'trade_stale'
    assert monitor.classify({**good, 'websocket': {'connected': False}}, None, False) == 'ws_disconnected'
    assert monitor.classify({**good, 'healthy': False}, None, False) == 'health_degraded'
    assert monitor.classify(good, {'running': False}, True) == 'recorder_stopped'
    assert monitor.classify(good, None, True) == 'recorder_unknown'
    assert monitor.classify(good, {'running': True}, True) == 'ok'


def test_incident_retry_and_recovery():
    sent = []
    def sender(message):
        sent.append(message)
        return len(sent) != 1
    state = monitor.Incidents(2, sender)
    state.observe('trade_stale')
    assert sent == []
    state.observe('trade_stale')
    state.observe('trade_stale')
    state.observe('trade_stale')
    assert sent == ['ALERT: trade_stale', 'ALERT: trade_stale']
    state.observe('ok')
    state.observe('ok')
    assert sent == ['ALERT: trade_stale', 'ALERT: trade_stale', 'RECOVERY: trade_stale']


def test_running_recorder_stall_alert_and_progress_recovery(monkeypatch):
    good = {'healthy': True, 'aggtrade_age_ms': 1, 'websocket': {'connected': True}}
    counters = iter([10, 10, 10, 11])
    messages = []
    monkeypatch.setenv('RTB_MONITOR_TELEGRAM_TOKEN', '123:abc')
    monkeypatch.setenv('RTB_MONITOR_TELEGRAM_CHAT_ID', '123')
    monkeypatch.setattr(monitor.sys, 'argv', ['monitor', '--expect-l2-recorder', '--failures', '2'])
    monkeypatch.setattr(monitor, 'read_json', lambda url, timeout: good if 'hot-path' in url else {'running': True, 'recording_since': '2026-01-01T00:00:00+00:00', 'current_session_diffs': next(counters)})
    monkeypatch.setattr(monitor, 'telegram', lambda token, chat, msg, timeout: messages.append(msg) or True)
    ticks = iter([1, 2, 3, 4])
    def sleep(_):
        if next(ticks) == 4:
            raise KeyboardInterrupt
    monkeypatch.setattr(monitor.time, 'sleep', sleep)
    assert monitor.main() == 0
    assert messages == ['ALERT: recorder_stalled', 'RECOVERY: recorder_stalled']


def test_recorder_restart_and_counter_reset_do_not_alert(monkeypatch):
    good = {'healthy': True, 'aggtrade_age_ms': 1, 'websocket': {'connected': True}}
    session = '2026-01-01T00:00:00+00:00'
    sessions = iter([
        {'running': True, 'recording_since': session, 'current_session_diffs': 100},
        {'running': False}, {'running': False},
        {'running': True, 'recording_since': session, 'current_session_diffs': 1},
        {'running': True, 'recording_since': session, 'current_session_diffs': 2},
        None, None,
        {'running': True, 'recording_since': session, 'current_session_diffs': 1},
        {'running': True, 'recording_since': session, 'current_session_diffs': 2},
        {'running': True, 'recording_since': session, 'current_session_diffs': 1},
        {'running': True, 'recording_since': session, 'current_session_diffs': 2},
    ])
    messages = []
    monkeypatch.setenv('RTB_MONITOR_TELEGRAM_TOKEN', '123:abc')
    monkeypatch.setenv('RTB_MONITOR_TELEGRAM_CHAT_ID', '123')
    monkeypatch.setattr(monitor.sys, 'argv', ['monitor', '--expect-l2-recorder', '--failures', '3'])
    monkeypatch.setattr(monitor, 'read_json', lambda url, timeout: good if 'hot-path' in url else next(sessions))
    monkeypatch.setattr(monitor, 'telegram', lambda token, chat, msg, timeout: messages.append(msg) or True)
    ticks = iter(range(11))
    def sleep(_):
        if next(ticks) == 10:
            raise KeyboardInterrupt
    monkeypatch.setattr(monitor.time, 'sleep', sleep)
    assert monitor.main() == 0
    assert messages == []


def test_counter_decrease_is_new_baseline():
    progress = monitor.RecorderProgress()
    session = '2026-01-01T00:00:00+00:00'
    assert progress.observe({'recording_since': session, 'current_session_diffs': 100}) == 'recorder_baseline'
    assert progress.observe({'recording_since': session, 'current_session_diffs': 1}) == 'recorder_baseline'
    assert progress.observe({'recording_since': session, 'current_session_diffs': 1}) == 'recorder_stalled'
    assert progress.observe({'recording_since': session, 'current_session_diffs': 2}) == 'ok'


def test_equal_counters_in_distinct_sessions_do_not_alert(monkeypatch):
    good = {'healthy': True, 'aggtrade_age_ms': 1, 'websocket': {'connected': True}}
    sessions = iter([
        {'running': True, 'recording_since': f'2026-01-01T00:0{i}:00+00:00',
         'current_session_diffs': 100}
        for i in range(4)
    ])
    messages = []

    def read(url, timeout):
        if url.endswith('/hot-path'):
            return good
        status = next(sessions, None)
        if status is None:
            raise KeyboardInterrupt
        return status

    monkeypatch.setenv('RTB_MONITOR_TELEGRAM_TOKEN', '0:dummy')
    monkeypatch.setenv('RTB_MONITOR_TELEGRAM_CHAT_ID', '0')
    monkeypatch.setattr(monitor.sys, 'argv', ['monitor', '--expect-l2-recorder'])
    monkeypatch.setattr(monitor, 'read_json', read)
    monkeypatch.setattr(monitor.time, 'sleep', lambda _: None)
    monkeypatch.setattr(monitor, 'telegram', lambda _, __, msg, ___: messages.append(msg) or True)
    assert monitor.main() == 0
    assert messages == []


def test_stall_survives_session_change_until_progress(monkeypatch):
    good = {'healthy': True, 'aggtrade_age_ms': 1, 'websocket': {'connected': True}}
    sessions = iter([
        *[{'running': True, 'recording_since': '2026-01-01T00:00:00+00:00', 'current_session_diffs': 100} for _ in range(4)],
        *[{'running': True, 'recording_since': '2026-01-01T00:01:00+00:00', 'current_session_diffs': 0} for _ in range(4)],
        {'running': True, 'recording_since': '2026-01-01T00:01:00+00:00', 'current_session_diffs': 1},
    ])
    messages = []
    def read(url, timeout):
        if url.endswith('/hot-path'):
            return good
        status = next(sessions, None)
        if status is None:
            raise KeyboardInterrupt
        return status
    monkeypatch.setenv('RTB_MONITOR_TELEGRAM_TOKEN', '0:dummy')
    monkeypatch.setenv('RTB_MONITOR_TELEGRAM_CHAT_ID', '0')
    monkeypatch.setattr(monitor.sys, 'argv', ['monitor', '--expect-l2-recorder'])
    monkeypatch.setattr(monitor, 'read_json', read)
    monkeypatch.setattr(monitor.time, 'sleep', lambda _: None)
    monkeypatch.setattr(monitor, 'telegram', lambda _, __, msg, ___: messages.append(msg) or True)
    assert monitor.main() == 0
    assert messages == ['ALERT: recorder_stalled', 'RECOVERY: recorder_stalled']


def test_invalid_session_is_unknown():
    progress = monitor.RecorderProgress()
    for session in (None, '', 'not-a-date', 42):
        assert progress.observe({'recording_since': session, 'current_session_diffs': 1}) == 'recorder_unknown'


def test_http_failure_and_telegram_redaction(monkeypatch, capsys):
    class Broken:
        def open(self, request, timeout):
            raise OSError('secret https://example.invalid/token')
    monkeypatch.setattr(monitor, 'OPENER', Broken())
    assert monitor.read_json('http://127.0.0.1:8000/api/health/hot-path', 1) is None
    assert monitor.telegram('123:abc', '123', 'ALERT', 1) is False
    assert capsys.readouterr() == ('', '')


def test_no_redirects():
    assert monitor.NoRedirect().redirect_request(None, None, 302, '', {}, 'https://example.invalid') is None
