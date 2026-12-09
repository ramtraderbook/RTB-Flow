"""Offline safety checks for the indicator node consumer."""

import asyncio
import io
import json
from pathlib import Path
from types import SimpleNamespace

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
    assert fresh['general']['price_low_daily'] is None
    assert 'missing' not in fresh['general']
    assert 'ohlcv_5m' not in fresh['general']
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
    assert indicators['general']['price_low_daily'] is None
    assert 'missing' not in indicators['general']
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


class MarketRegistry(FakeRegistry):
    def get(self, module, key):
        return {'oi_current': 999, 'delta_dominance_1h': 'LEGACY', 'vwap_session': 900}.get(key)
    def get_module(self, name):
        return SimpleNamespace(get_value=lambda key: self.get(name, key)) if name == 'general' else None


class MarketNode(FakeNode):
    def snapshot(self, newest):
        state, _ = super().snapshot(newest)
        return state, ({'oi_current': 123, 'vwap_session': 45, 'delta_dominance_1h': 'BUYERS',
                        'price_last': 80, 'sweep_recent_list': [], 'price_high_daily': 42,
                        'vpoc_1D': 35, 'vwap_weekly': 44, 'imbalance_buy_count_1h': 4,
                        'absorption_buy_1h': True, 'footprint_vpoc_1h': 55,
                        'delta_history_1h': [{'delta': 6}], 'cvd_history_1h': [{'cvd_value': 8}],
                        'trapped_longs_zones_1h': [{'level': 10}]} if self.fresh else {})


@pytest.mark.parametrize('fresh', [True, False])
def test_oi_snapshot_and_update_use_node(monkeypatch, fresh):
    from backend import main
    state = main.AppState()
    state.indicator_registry = MarketRegistry()
    state.indicator_registry.get_module = lambda name: None
    node = MarketNode()
    node.fresh = fresh
    state.indicator_scheduler = IndicatorScheduler(indicator_registry=state.indicator_registry, indicator_source='node', node_client=node)
    state.ws_manager_server = object()
    messages = []
    state.enqueue_ui_update = lambda kind, data: messages.append((kind, data))
    monkeypatch.setattr(main, 'state', state)
    oi = state.get_snapshot()['oi']
    asyncio.run(main._oi_update_callback({'oi': 555, 'timestamp': 77}))
    assert messages[0][0] == 'oi_update'
    for payload in (oi, messages[0][1]):
        assert payload['oi_current'] == (123 if fresh else None)
        assert all(value is None for key, value in payload.items() if key not in ('oi_current', 'indicator_source'))
        assert payload['indicator_source'] == {'mode': 'node', 'fresh': fresh, 'seq': 3, 'age_ms': 4}


@pytest.mark.parametrize('fresh', [True, False])
def test_ai_snapshot_route_uses_node_and_keeps_rename(monkeypatch, fresh):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.ai_analysis import routes
    from backend.ai_analysis.module import AIAnalysisModule
    node = MarketNode()
    node.fresh = fresh
    registry = MarketRegistry()
    registry.get_module = lambda name: None
    scheduler = IndicatorScheduler(indicator_registry=registry, indicator_source='node', node_client=node)
    state = SimpleNamespace(indicator_scheduler=scheduler, last_price=777, last_mark_price=888,
                            funding_rate=0.1, next_funding_time=100)
    module = AIAnalysisModule(registry, None, state)
    async def persistent_walls(price):
        return {'total_snapshots': 1, 'analysis_quality': 'HIGH', 'walls': ['legacy-depth']}
    module._fetch_persistent_walls = persistent_walls
    monkeypatch.setattr(routes, '_ai_module', module)
    app = FastAPI()
    app.include_router(routes.snapshot_router)
    with TestClient(app) as client:
        response = client.get('/api/analysis/snapshot?include_persistence=true')
    assert response.status_code == 200
    assert response.json()['persistent_walls']['walls'] == ['legacy-depth']
    snapshot = response.json()['snapshot']
    assert snapshot['oi_current'] == (123 if fresh else None)
    assert snapshot['vwap_session'] == (45 if fresh else None)
    assert snapshot['delta_direction_1h'] == ('BUYERS' if fresh else None)
    assert snapshot['price_last'] == (80 if fresh else None)
    assert snapshot['price_mark'] is None
    assert snapshot['indicator_source'] == {'mode': 'node', 'fresh': fresh, 'seq': 3, 'age_ms': 4}
    assert snapshot['sweeps_recent'] == ([] if fresh else None)
    assert snapshot['trapped_longs_zones_1h'] == ([{'level': 10}] if fresh else None)
    assert snapshot['aggressive_recent_whales'] is None


def test_legacy_collector_and_oi_keep_fallbacks(monkeypatch):
    from backend import main
    from backend.ai_analysis.collector import MarketDataCollector
    state = main.AppState()
    state.indicator_registry = MarketRegistry()
    state.last_price = 777
    state.ws_manager_server = object()
    messages = []
    state.enqueue_ui_update = lambda kind, data: messages.append((kind, data))
    monkeypatch.setattr(main, 'state', state)
    ai = MarketDataCollector(state.indicator_registry, state).collect()
    assert ai['oi_current'] == 999 and ai['price_last'] == 777
    assert ai['delta_direction_1h'] == 'LEGACY'
    assert ai['sweeps_recent'] == [] and 'indicator_source' not in ai
    assert state.get_snapshot()['oi']['oi_current'] == 999
    asyncio.run(main._oi_update_callback({'oi': 555, 'timestamp': 77}))
    assert messages[0][1]['oi_current'] == 999
    assert 'indicator_source' not in messages[0][1]


def test_runtime_rest_contract_matches_inventory():
    root = Path(__file__).resolve().parents[2]
    inventory = json.loads((root / 'backend_nautilus/tests/fixtures/data_indicator_contract/rest_endpoints.json').read_text(encoding='utf-8'))
    def expand(item):
        key = item['key']
        return {key.replace('{tf}', tf) for tf in item.get('timeframes', inventory['timeframes'])} if '{tf}' in key else {key}
    expected = set().union(*(expand(item) for item in inventory['keys'])) - set().union(*(expand(item) for item in inventory['depth_keys']))
    contract = json.loads((root / 'backend/indicators/data_rest_keys.json').read_text(encoding='utf-8'))
    assert contract['keys'] == sorted(expected)
    groups = {}
    for item in inventory['keys']:
        note, source = item.get('note', ''), item.get('source', '')
        match = __import__('re').search(r'returned by (/indicators/orderflow/[^;]+)', note)
        endpoint = match.group(1) if match else None
        if endpoint is None and source.startswith('backend/api/routes.py:'):
            line = int(source.rsplit(':', 1)[1])
            endpoint = ('/indicators/general/naked-vpocs' if 572 <= line <= 579 else
                        '/indicators/general/open-interest' if 645 <= line <= 657 else
                        '/indicators/general/volume-profile/{timeframe}' if 691 <= line <= 696 else
                        '/indicators/general/volume-profile-summary' if 713 <= line <= 721 else
                        '/indicators/general/vwap-multiperiod' if 744 <= line <= 774 else None)
        if endpoint:
            groups.setdefault(endpoint, set()).update(expand(item) & expected)
    profile = '/indicators/general/volume-profile/{timeframe}'
    summary = '/indicators/general/volume-profile-summary'
    groups[profile] = groups[profile] | groups[summary]
    groups[summary] = groups[profile]
    unresolved = ('/indicators/snapshot', '/indicators/general', '/indicators/orderflow',
                  '/indicators/general/{indicator_name}', '/indicators/orderflow/{indicator_name}',
                  '/indicators/general/bar-stats/{timeframe}', '/indicators/general/volume-analysis/{timeframe}',
                  '/indicators/general/trade-activity/{timeframe}', '/indicators/orderflow/delta-history/{timeframe}',
                  '/indicators/orderflow/cvd-history/{timeframe}', '/indicators/orderflow/trapped-traders',
                  '/indicators/orderflow/naked-vpocs')
    expected_endpoints = {key: sorted(value) for key, value in groups.items()}
    expected_endpoints.update({key: None for key in unresolved})
    assert contract['endpoints'] == expected_endpoints


@pytest.mark.parametrize('path', [
    '/snapshot', '/general', '/general/naked-vpocs', '/general/bar-stats/1h',
    '/general/volume-analysis/1h', '/general/trade-activity/1h', '/general/open-interest',
    '/general/volume-profile/1D', '/general/volume-profile-summary', '/general/vwap-multiperiod',
    '/general/oi_current', '/orderflow', '/orderflow/delta-history/1h', '/orderflow/cvd-history/1h',
    '/orderflow/imbalances/1h', '/orderflow/absorption/1h', '/orderflow/trapped-traders',
    '/orderflow/footprint/1h', '/orderflow/naked-vpocs', '/orderflow/cvd_1h',
])
@pytest.mark.parametrize('fresh', [True, False])
def test_rest_node_endpoints_never_use_legacy(monkeypatch, path, fresh):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.api import routes
    node = MarketNode()
    node.fresh = fresh
    registry = MarketRegistry()
    registry.get_module = lambda name: None
    scheduler = IndicatorScheduler(indicator_registry=registry, indicator_source='node', node_client=node)
    monkeypatch.setattr(routes, '_app_state', SimpleNamespace(indicator_registry=registry, indicator_scheduler=scheduler, last_price=999))
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        response = client.get('/api/indicators' + path)
    assert response.status_code == 200, (path, response.text)
    body = response.json()
    assert body['indicator_source']['fresh'] is fresh
    assert 'LEGACY' not in response.text
    if path == '/general/open-interest':
        assert body['oi_current'] == (123 if fresh else None)
    if path == '/snapshot':
        assert body['depth'] == {'wall': 333}
        assert body['general']['price_high_daily'] == (42 if fresh else None)
    if path == '/general/oi_current':
        assert body['value'] == (123 if fresh else None)
    if path in ('/general/bar-stats/1h', '/general/volume-analysis/1h', '/general/trade-activity/1h'):
        assert body['bars'] is None
    if path == '/orderflow/delta-history/1h':
        assert body['bars'] == ([{'delta': 6}] if fresh else None)
    if path == '/orderflow/cvd-history/1h':
        assert body['bars'] == ([{'cvd_value': 8}] if fresh else None)
    if path == '/general/volume-profile/1D':
        assert body['vpoc'] == (35 if fresh else None)
    if path == '/general/vwap-multiperiod':
        assert body['weekly']['value'] == (44 if fresh else None)
    if path == '/orderflow/imbalances/1h':
        assert body['imbalance_buy_count_1h'] == (4 if fresh else None)
    if path == '/orderflow/absorption/1h':
        assert body['absorption_buy_1h'] == (True if fresh else None)
    if path == '/orderflow/footprint/1h':
        assert body['footprint_vpoc_1h'] == (55 if fresh else None)
    if path == '/orderflow/trapped-traders':
        # Registry lists are capped at ten, unlike the endpoint's twenty.
        assert body['1h']['longs'] is None
        assert body['1h']['shorts'] is None


@pytest.mark.parametrize('path', [
    '/snapshot', '/general', '/general/naked-vpocs', '/general/bar-stats/1h',
    '/general/volume-analysis/1h', '/general/trade-activity/1h', '/general/open-interest',
    '/general/volume-profile/1D', '/general/volume-profile-summary', '/general/vwap-multiperiod',
    '/general/oi_current', '/orderflow', '/orderflow/delta-history/1h', '/orderflow/cvd-history/1h',
    '/orderflow/imbalances/1h', '/orderflow/absorption/1h', '/orderflow/trapped-traders',
    '/orderflow/footprint/1h', '/orderflow/naked-vpocs', '/orderflow/cvd_1h',
])
def test_rest_legacy_shadow_preserve(monkeypatch, path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.api import routes
    class Sub:
        _history = {'1h': [1]}
        _initialized_at = None
        def get_history(self, *args): return [1]
        def get_all_indicators(self, tf): return {'legacy': 1}
        def get_trapped(self, tf): return {'longs': [], 'shorts': []}
        def get_indicators(self, price):
            return {f'vwap_{p}{suffix}': 1 for p in ('weekly', 'monthly', 'semiannual', 'annual') for suffix in ('', '_dev', '_position')}
        def get_naked_vpocs(self, **kwargs): return []
        def get_summary(self, price): return {}
        @property
        def naked_vpoc_tracker(self): return self
    class Module:
        def __init__(self):
            self.bar_stats = self.volume_analyzer = self.trade_activity = self.delta = self.cvd = self.imbalance = self.absorption = self.trapped = self.footprint = self.vwap_multiperiod = Sub()
        def get_all_values(self): return {'oi_current': 9, 'cvd_1h': 7}
        def get_value(self, key): return self.get_all_values().get(key)
        def get_indicator(self, key): return SimpleNamespace(name=key, value=9, timestamp=1, timeframe='1h')
    class Registry:
        def __init__(self): self.module = Module()
        def get_module(self, name): return self.module
        def get_snapshot(self): return {'general': self.module.get_all_values(), 'orderflow': self.module.get_all_values(), 'depth': {'wall': 7}}
    registry = Registry()
    app = FastAPI()
    app.include_router(routes.router)
    responses = []
    with TestClient(app) as client:
        for mode in ('legacy', 'shadow'):
            scheduler = IndicatorScheduler(indicator_registry=registry, indicator_source=mode, node_client=MarketNode())
            monkeypatch.setattr(routes, '_app_state', SimpleNamespace(indicator_registry=registry, indicator_scheduler=scheduler, last_price=123))
            response = client.get('/api/indicators' + path)
            responses.append((response.status_code, response.json()))
    assert responses[0][0] == 200
    assert responses[0] == responses[1]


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
