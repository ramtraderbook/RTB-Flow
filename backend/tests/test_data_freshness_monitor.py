import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location('monitor', Path(__file__).resolve().parents[2] / 'scripts/data_freshness_monitor.py')
monitor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(monitor)


@pytest.fixture(autouse=True)
def legacy_monitor_mode(monkeypatch):
    monkeypatch.setenv('RTB_MONITOR_INDICATOR_NODE', '0')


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


def test_hf_recorder_classification_and_progress():
    good = {'healthy': True, 'aggtrade_age_ms': 1, 'websocket': {'connected': True}}
    assert monitor.classify(good, None, False, hf_recorder=None, expect_hf_recorder=True) == 'hf_recorder_unknown'
    assert monitor.classify(good, None, False, hf_recorder={'running': False}, expect_hf_recorder=True) == 'hf_recorder_stopped'
    assert monitor.classify(good, None, False, hf_recorder={'running': True}, expect_hf_recorder=True) == 'ok'

    hf_progress = monitor.RecorderProgress('current_session_snapshots', 'hf_recorder_stalled', 'hf_recorder_unknown')
    session = '2026-12-05T17:57:15+00:00'
    assert hf_progress.observe({'recording_since': session, 'current_session_snapshots': 10}) == 'recorder_baseline'
    assert hf_progress.observe({'recording_since': session, 'current_session_snapshots': 10}) == 'hf_recorder_stalled'
    assert hf_progress.observe({'recording_since': session, 'current_session_snapshots': 11}) == 'ok'


def test_escalating_repeat_alerts_and_timed_recovery():
    now = [0.0]
    sent = []
    state = monitor.Incidents(
        2,
        lambda msg: sent.append(msg) or True,
        repeat_intervals=(900.0, 3600.0, 7200.0),
        clock=lambda: now[0],
        context_fn=lambda: 'sup: cooldown activo (38)',
    )
    state.observe('health_unreachable')
    assert sent == []
    now[0] = 30.0
    state.observe('health_unreachable')
    assert sent == ['ALERT: health_unreachable | sup: cooldown activo (38)']

    # Not yet 15m -> silent
    now[0] = 900.0
    state.observe('health_unreachable')
    assert len(sent) == 1

    # At +15m -> first escalation
    now[0] = 930.0
    state.observe('health_unreachable')
    assert sent[-1] == 'ALERT (persistente 15m): health_unreachable | sup: cooldown activo (38)'

    # At +1h 15m -> second escalation
    now[0] = 930.0 + 3600.0
    state.observe('health_unreachable')
    assert sent[-1] == 'ALERT (persistente 1h 15m): health_unreachable | sup: cooldown activo (38)'

    # At +3h 15m -> repeats at final 2h interval
    now[0] = 930.0 + 3600.0 + 7200.0
    state.observe('health_unreachable')
    assert sent[-1] == 'ALERT (persistente 3h 15m): health_unreachable | sup: cooldown activo (38)'

    # Recovery reports total downtime
    now[0] += 60.0
    state.observe('ok')
    assert sent[-1] == 'RECOVERY (3h 16m): health_unreachable'


def test_supervisor_context_and_secret_redaction(tmp_path):
    (tmp_path / 'supervisor_state.json').write_text(
        '{"in_cooldown": true, "cooldown_count": 38, "cooldown_until": "2026-12-05T18:00:41+00:00", '
        '"session_restart_count": 105, "supervisor_heartbeat_at": "2026-12-05T17:48:43+00:00"}',
        encoding='utf-8',
    )
    (tmp_path / 'backend.log').write_text(
        "Traceback (most recent call last):\n"
        "pydantic_core._pydantic_core.ValidationError: 2 validation errors for Settings\n"
        "  Extra inputs are not permitted [input_value='ntD1JILmgrcvsphngqHY3ptw1234567890', input_type=str]\n"
        "  For further information visit https://errors.pydantic.dev/2.12/v/extra_forbidden\n",
        encoding='utf-8',
    )
    from datetime import datetime, timezone
    now_utc = datetime(2026, 12, 5, 17, 49, 0, tzinfo=timezone.utc)
    ctx = monitor.build_diagnostic_context(tmp_path, now_utc=now_utc, stale_seconds=180)
    assert 'cooldown activo (38, hasta 18:00 UTC)' in ctx
    assert 'reinicios=105' in ctx
    assert 'ValidationError: 2 validation errors for Settings' in ctx
    assert 'ntD1JILmgrcvsphngqHY3ptw' not in ctx

    redacted = monitor.sanitize_diagnostic(
        "ERROR token=1234567:ABCDEF_secret_token_99999 input_value='superSecret123' https://api.telegram.org/bot999:abc/sendMessage"
    )
    assert 'ABCDEF_secret_token_99999' not in redacted
    assert 'superSecret123' not in redacted
    assert 'bot999:abc' not in redacted


def test_supervisor_stale_and_stopped_detection():
    from datetime import datetime, timezone
    now_utc = datetime(2026, 12, 5, 18, 0, 0, tzinfo=timezone.utc)
    assert monitor.check_supervisor(None, now_utc=now_utc) == 'supervisor_unknown'
    assert monitor.check_supervisor({'supervisor_intentionally_stopped': True}, now_utc=now_utc) == 'supervisor_stopped'
    assert monitor.check_supervisor({'supervisor_heartbeat_at': '2026-12-05T17:50:00+00:00'}, now_utc=now_utc, stale_seconds=180) == 'supervisor_stale'
    assert monitor.check_supervisor({'supervisor_heartbeat_at': '2026-12-05T17:58:30+00:00'}, now_utc=now_utc, stale_seconds=180) == 'ok'


def test_daily_heartbeat_fires_once_per_scheduled_hour_and_event_log(tmp_path):
    from datetime import datetime
    times = iter([
        datetime(2026, 12, 5, 7, 59),
        datetime(2026, 12, 5, 8, 0),
        datetime(2026, 12, 5, 8, 30),
        datetime(2026, 12, 5, 20, 1),
        datetime(2026, 12, 6, 8, 0),
    ])
    hb = monitor.DailyHeartbeat((8, 20), now_fn=lambda: next(times))
    assert hb.due() is None
    assert hb.due().hour == 8
    assert hb.due() is None
    assert hb.due().hour == 20
    assert hb.due().day == 6

    log_path = tmp_path / 'monitor.log'
    monitor.append_event_log(log_path, 'SENT', 'ALERT: health_unreachable token=1234567:secretTokenValue123456')
    content = log_path.read_text(encoding='utf-8')
    assert 'SENT | ALERT: health_unreachable' in content
    assert 'secretTokenValue123456' not in content


def test_authorization_header_redaction_and_cooldown_iso_parsing(tmp_path):
    redacted = monitor.sanitize_diagnostic(
        "ERROR Authorization: Basic dXNlcjpwYXNz Proxy-Authorization: Bearer eyJ.abc.def"
    )
    assert 'dXNlcjpwYXNz' not in redacted
    assert 'eyJ.abc.def' not in redacted
    assert 'Authorization: [REDACTED]' in redacted
    assert 'Proxy-Authorization: [REDACTED]' in redacted

    # Non-UTC offset is normalized to UTC; bool cooldown_count is excluded
    (tmp_path / 'supervisor_state.json').write_text(
        '{"in_cooldown": true, "cooldown_count": true, "cooldown_until": "2026-12-05T13:00:41-05:00", '
        '"session_restart_count": 2, "supervisor_heartbeat_at": "2026-12-05T17:48:43+00:00"}',
        encoding='utf-8',
    )
    from datetime import datetime, timezone
    ctx = monitor.build_diagnostic_context(tmp_path, now_utc=datetime(2026, 12, 5, 17, 49, 0, tzinfo=timezone.utc))
    assert 'cooldown activo (hasta 18:00 UTC)' in ctx
    assert 'True' not in ctx

    # Malformed cooldown_until is ignored cleanly
    (tmp_path / 'supervisor_state.json').write_text(
        '{"in_cooldown": true, "cooldown_count": 5, "cooldown_until": "not-an-iso-timestamp-value", '
        '"supervisor_heartbeat_at": "2026-12-05T17:48:43+00:00"}',
        encoding='utf-8',
    )
    ctx_bad = monitor.build_diagnostic_context(tmp_path, now_utc=datetime(2026, 12, 5, 17, 49, 0, tzinfo=timezone.utc))
    assert 'cooldown activo (5)' in ctx_bad
    assert 'hasta' not in ctx_bad


def test_heartbeat_subthreshold_failure_and_bool_counter_exclusion(tmp_path):
    from datetime import datetime
    state = monitor.Incidents(3, lambda _: True)
    state.observe('health_unreachable')  # 1/3 sub-threshold -> incident is still None
    msg = monitor._format_heartbeat(
        datetime(2026, 12, 5, 8, 0),
        state,
        hf_recorder={'current_session_snapshots': True},
        l2_recorder={'current_session_diffs': False},
        logs_dir='',
        stale_seconds=180,
        current_result='health_unreachable',
    )
    assert 'Data OK' not in msg
    assert 'fallo transitorio (health_unreachable, 1/3)' in msg

    state_ok = monitor.Incidents(3, lambda _: True)
    (tmp_path / 'supervisor_state.json').write_text('{"session_restart_count": true}', encoding='utf-8')
    msg_ok = monitor._format_heartbeat(
        datetime(2026, 12, 5, 8, 0),
        state_ok,
        hf_recorder={'current_session_snapshots': True},
        l2_recorder={'current_session_diffs': False},
        logs_dir=tmp_path,
        stale_seconds=180,
        current_result='ok',
    )
    assert msg_ok == '✅ RTB-Flow heartbeat (08:00): Data OK'
