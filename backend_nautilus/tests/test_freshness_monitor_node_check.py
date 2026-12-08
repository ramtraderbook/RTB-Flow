import sys
import time

from scripts import data_freshness_monitor as monitor


def test_node_health_requires_fresh_tape_and_all_feeds():
    now = int(time.time() * 1000)
    health = {'status': 'ok', 'last_trade_ts_ms': now, 'tape': {'stale': False},
              'feeds': {name: {'running': True} for name in ('funding', 'net_positions', 'liquidation')}}
    assert monitor.classify_node(health, now_ms=now) == 'ok'
    for key, value in [('status', 'warming'), ('tape', {'stale': True}),
                       ('last_trade_ts_ms', now - 15001), ('feeds', {})]:
        assert monitor.classify_node({**health, key: value}, now_ms=now) != 'ok'
    assert monitor.classify_node(None, now_ms=now) != 'ok'


def test_send_test_opt_in_uses_existing_alert(monkeypatch):
    monkeypatch.setenv('RTB_MONITOR_TELEGRAM_TOKEN', '123:fake')
    monkeypatch.setenv('RTB_MONITOR_TELEGRAM_CHAT_ID', '123')
    monkeypatch.setattr(sys, 'argv', ['monitor', '--send-test', '--expect-indicator-node'])
    requests = []
    def read(url, timeout):
        requests.append(url)
        if url.endswith('/hot-path'):
            return {'healthy': True, 'aggtrade_age_ms': 1, 'websocket': {'connected': True}}
        return None
    sent = []
    monkeypatch.setattr(monitor, 'read_json', read)
    monkeypatch.setattr(monitor, 'telegram', lambda *args: sent.append(args[2]) or True)
    assert monitor.main() == 0
    assert requests[-1] == 'http://127.0.0.1:8002/health'
    assert 'indicator_node_unreachable' in sent[0]
