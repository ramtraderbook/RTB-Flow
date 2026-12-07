"""Offline safety checks for the indicator node consumer."""

import asyncio
import io
import json
from pathlib import Path

import pytest

from backend.api.ws_server import ConnectionManager

from backend.indicators.node_source import NodeSnapshotClient
from backend.utils.indicator_scheduler import IndicatorScheduler


class FakeRegistry:
    def get_frontend_snapshot(self):
        return {'general': {'price_high_daily': 111, 'missing': 5},
                'orderflow': {'cvd_5m': 222}, 'depth': {'wall': 333}}

    def get_snapshot(self):
        snapshot = self.get_frontend_snapshot()
        snapshot['general']['ohlcv_5m'] = 999
        return snapshot


class FakeNode:
    def __init__(self):
        self.fresh = True

    def snapshot(self, newest):
        return ({'fresh': self.fresh, 'seq': 3, 'age_ms': 4},
                {'price_high_daily': 42, 'cvd_5m': 7, 'delta_5m': 9} if self.fresh else {})


def test_node_scheduler_payload_and_merge_clears_previous_values():
    node = FakeNode()
    scheduler = IndicatorScheduler(indicator_registry=FakeRegistry(), indicator_source='node', node_client=node)
    fresh = scheduler._compute_cycle_sync()
    assert fresh['general']['price_high_daily'] == 42
    assert fresh['general']['missing'] is None
    assert fresh['general']['ohlcv_5m'] is None
    assert fresh['orderflow']['cvd_5m'] == 7
    assert fresh['orderflow']['delta_5m'] == 9
    assert fresh['depth'] == {'wall': 333}
    assert fresh['indicator_source'] == {'mode': 'node', 'fresh': True, 'seq': 3, 'age_ms': 4}
    scheduler._latest_snapshot = fresh
    node.fresh = False
    assert scheduler.get_latest_snapshot()['orderflow']['cvd_5m'] is None
    stale = scheduler._compute_cycle_sync()
    assert stale['depth'] == fresh['depth']
    assert stale['indicator_source']['fresh'] is False
    for module in ('general', 'orderflow'):
        merged = {**fresh[module], **stale[module]}
        assert all(value is None for value in merged.values())
        assert set(fresh[module]) <= set(stale[module])


def test_legacy_and_shadow_scheduler_match_golden():
    golden = FakeRegistry().get_frontend_snapshot()
    for source in ('legacy', 'shadow'):
        scheduler = IndicatorScheduler(indicator_registry=FakeRegistry(), indicator_source=source, node_client=FakeNode())
        assert scheduler._compute_cycle_sync() == golden


def test_runtime_contract_matches_trading_inventories():
    root = Path(__file__).resolve().parents[2]
    contract = json.loads((root / 'backend/indicators/data_indicator_keys.json').read_text(encoding='utf-8'))
    expected = {'general': set(), 'orderflow': set()}
    for name in ('trading_ui_components', 'trading_ui_signals'):
        inventory = json.loads((root / f'backend_nautilus/tests/fixtures/data_indicator_contract/{name}.json').read_text(encoding='utf-8'))
        def expand(item):
            key = item['key']
            return {key.replace('{tf}', tf) for tf in item.get('timeframes', inventory['timeframes'])} if '{tf}' in key else {key}
        depth = set().union(*(expand(item) for item in inventory['depth_keys']))
        for item in inventory['keys']:
            note = item.get('note', '')
            for module in expected:
                if note.startswith(module + ' '):
                    expected[module].update(expand(item) - depth)
    assert set(contract) == set(expected)
    for module, keys in expected.items():
        assert contract[module] == sorted(keys)


def test_node_scheduler_does_not_read_test_inventories(monkeypatch):
    original = Path.read_text
    def read_text(path, *args, **kwargs):
        assert 'backend_nautilus' not in path.parts
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'read_text', read_text)
    scheduler = IndicatorScheduler(indicator_registry=FakeRegistry(), indicator_source='node', node_client=FakeNode())
    assert scheduler.frontend_snapshot()['orderflow']['delta_5m'] == 9


@pytest.mark.parametrize('fresh', [True, False])
def test_initial_websocket_snapshot_node_mode(fresh):
    class State:
        def get_snapshot(self):
            return {'price': 123, 'indicators': {'general': {'price_high_daily': 111, 'missing': 5},
                    'orderflow': {'cvd_5m': 222}, 'depth': {'wall': 456}}}
    class Socket:
        def __init__(self):
            self.messages = []
        async def send_text(self, text):
            self.messages.append(json.loads(text))
    node = FakeNode()
    node.fresh = fresh
    scheduler = IndicatorScheduler(indicator_registry=FakeRegistry(), indicator_source='node', node_client=node)
    manager = ConnectionManager()
    manager.set_state_provider(State())
    manager.set_indicator_registry(FakeRegistry())
    manager.set_indicator_snapshot_provider(scheduler.frontend_snapshot)
    socket = Socket()
    asyncio.run(manager._send_initial_snapshot(socket))
    initial = socket.messages[0]
    assert initial['type'] == 'snapshot'
    assert initial['data']['price'] == 123
    indicators = initial['data']['indicators']
    assert indicators['depth'] == {'wall': 456}
    assert indicators['general']['price_high_daily'] == (42 if fresh else None)
    assert indicators['general']['missing'] is None
    assert indicators['orderflow']['cvd_5m'] == (7 if fresh else None)
    assert indicators['indicator_source'] == {'mode': 'node', 'fresh': fresh, 'seq': 3, 'age_ms': 4}
    assert socket.messages[1]['type'] == 'indicator_update'
    assert socket.messages[1]['data']['general'] == indicators['general']
    assert socket.messages[1]['data']['orderflow'] == indicators['orderflow']


def test_initial_websocket_snapshot_legacy_preserved():
    class State:
        def get_snapshot(self):
            return {'indicators': FakeRegistry().get_frontend_snapshot(), 'price': 123}
    class Socket:
        def __init__(self):
            self.messages = []
        async def send_text(self, text):
            self.messages.append(json.loads(text))
    manager = ConnectionManager()
    manager.set_state_provider(State())
    manager.set_indicator_registry(FakeRegistry())
    socket = Socket()
    asyncio.run(manager._send_initial_snapshot(socket))
    assert socket.messages[0] == {'type': 'snapshot', 'data': State().get_snapshot()}
    assert socket.messages[1] == {'type': 'indicator_update', 'data': FakeRegistry().get_frontend_snapshot()}


def test_failed_node_expires_even_when_exchange_timestamp_does_not_advance(monkeypatch):
    now = [100.0]
    monkeypatch.setattr("backend.indicators.node_source.time.monotonic", lambda: now[0])
    client = NodeSnapshotClient()
    client.stale_s = 15
    payload = {"schema": 1, "values": {"cvd_5m": 7}, "seq": 1, "last_trade_ts_ms": 1000}
    monkeypatch.setattr("backend.indicators.node_source.urlopen", lambda *a, **k: io.BytesIO(json.dumps(payload).encode()))
    client.poll_once()
    assert client.values_or_none(["cvd_5m"], 1000) == {"cvd_5m": 7}
    now[0] += 16
    assert client.state(1000)["fresh"] is False
    assert client.values_or_none(["cvd_5m"], 1000) == {"cvd_5m": None}
