"""Offline contract and regression checks for Data node module partitions."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend import main
from backend.api import routes
from backend.api.ws_server import ConnectionManager
from backend.ai_analysis.collector import MarketDataCollector
from backend.utils.indicator_scheduler import IndicatorScheduler


ROOT = Path(__file__).resolve().parents[2]
CONTRACT = ROOT / 'backend/indicators/data_module_keys.json'
FIXTURE = ROOT / 'backend/tests/fixtures/data_module_keys_live_capture.json'


def test_module_contract_covers_live_capture_and_is_disjoint():
    contract = json.loads(CONTRACT.read_text(encoding='utf-8'))
    fixture = json.loads(FIXTURE.read_text(encoding='utf-8'))
    assert set(contract) == {'general', 'orderflow', 'extra_by_module', 'extra_reason'}
    for module in ('general', 'orderflow'):
        assert contract[module] == sorted(set(contract[module]))
        assert set(contract[module]) >= set(fixture[module])
    general = set(contract['general']) | set(contract['extra_by_module']['general'])
    orderflow = set(contract['orderflow']) | set(contract['extra_by_module']['orderflow'])
    assert general.isdisjoint(orderflow)
    trading = json.loads((ROOT / 'backend/indicators/data_indicator_keys.json').read_text(encoding='utf-8'))
    for module in ('general', 'orderflow'):
        assert set(trading[module]) <= set(contract[module]) | set(contract['extra_by_module'][module])


class EmptyRegistry:
    def get_snapshot(self):
        return {'general': {}, 'orderflow': {}, 'depth': {}}

    def get_frontend_snapshot(self):
        return self.get_snapshot()


class FakeNode:
    def __init__(self, fresh=True):
        self.fresh = fresh

    def snapshot(self, newest):
        return ({'fresh': self.fresh, 'seq': 1, 'age_ms': 0},
                {'price_high_daily': 42, 'cvd_5m': 7, 'oi_current': 123})


@pytest.mark.parametrize('surface', ['rest', 'indicator_update', 'initial_ws'])
@pytest.mark.parametrize('fresh', [True, False])
@pytest.mark.parametrize('module,key,value', [('general', 'price_high_daily', 42), ('orderflow', 'cvd_5m', 7)])
def test_node_partition_without_legacy_modules(monkeypatch, surface, fresh, module, key, value):
    def forbidden(*args, **kwargs):
        raise AssertionError('legacy constructor called in node mode')

    monkeypatch.setattr(main, 'GeneralModule', forbidden)
    monkeypatch.setattr(main, 'OrderFlowModule', forbidden)
    registry = EmptyRegistry()
    state = SimpleNamespace(indicator_registry=registry)
    assert asyncio.run(main._initialize_legacy_indicators(state, 'node', None)) == (None, None)
    scheduler = IndicatorScheduler(indicator_registry=registry, indicator_source='node', node_client=FakeNode(fresh))
    state.indicator_scheduler = scheduler
    monkeypatch.setattr(routes, '_app_state', state)
    contract = json.loads(CONTRACT.read_text(encoding='utf-8'))
    if surface == 'rest':
        result = asyncio.run(routes.get_indicators_snapshot())
    elif surface == 'indicator_update':
        result = scheduler.frontend_snapshot()
    else:
        class Socket:
            def __init__(self):
                self.messages = []
            async def send_text(self, text):
                self.messages.append(json.loads(text))
        manager = ConnectionManager()
        manager.set_state_provider(SimpleNamespace(get_snapshot=lambda: {'indicators': registry.get_snapshot()}))
        manager.set_indicator_registry(registry)
        manager.set_indicator_snapshot_provider(scheduler.frontend_snapshot)
        socket = Socket()
        asyncio.run(manager._send_initial_snapshot(socket))
        result = socket.messages[0]['data']['indicators']
        assert socket.messages[1]['data'][module] == result[module]
    expected = set(contract[module]) | set(contract['extra_by_module'][module])
    assert expected
    actual = set(result[module])
    assert actual == expected, f'{surface} {module}: actual={len(actual)}, expected={len(expected)}, missing={len(expected - actual)}, extra={len(actual - expected)}'
    assert result[module][key] == (value if fresh else None)
    if not fresh:
        assert all(value is None for value in result[module].values())


@pytest.mark.parametrize('fresh', [True, False])
def test_ai_collector_uses_node_not_legacy_registry(fresh):
    class Registry(EmptyRegistry):
        def get(self, module, key):
            assert module not in ('general', 'orderflow'), 'legacy partition accessed'
            return None
    registry = Registry()
    scheduler = IndicatorScheduler(indicator_registry=registry, indicator_source='node', node_client=FakeNode(fresh))
    snapshot = MarketDataCollector(registry, SimpleNamespace(indicator_scheduler=scheduler)).collect()
    assert snapshot['oi_current'] == (123 if fresh else None)
    assert snapshot['indicator_source']['fresh'] is fresh
