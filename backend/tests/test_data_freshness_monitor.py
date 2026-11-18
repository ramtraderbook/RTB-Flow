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
