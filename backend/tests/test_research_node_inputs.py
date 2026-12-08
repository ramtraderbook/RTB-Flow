"""Node-backed Data research inputs, exercised without a running service."""
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from fastapi import FastAPI

from backend.api import lab_research_context, research_routes
from backend.probability.live_market_inputs import capture_live_market_inputs
from backend.utils.indicator_scheduler import IndicatorScheduler


class Node:
    def __init__(self, fresh):
        self.fresh = fresh
        self.history = [{'delta': 2, 'timestamp': 50}]

    def snapshot(self, newest):
        return ({'fresh': self.fresh, 'seq': 2, 'age_ms': 100},
                {'volume_5m_zscore': 1.5, 'price_high_daily': 120,
                 'delta_history_5m': self.history, 'unrelated': 42} if self.fresh else {})


def make_state(fresh):
    node = Node(fresh)
    registry = Mock()
    scheduler = IndicatorScheduler(indicator_source='node', node_client=node)
    return SimpleNamespace(symbol='btcusdt', last_price=110, signal_engine=None,
                           indicator_registry=registry, indicator_scheduler=scheduler), node


@pytest.mark.parametrize('fresh', [True, False])
def test_data_capture_uses_node_and_never_legacy(fresh):
    state, node = make_state(fresh)
    inputs = capture_live_market_inputs(state, clock=lambda: 0, strict=True)
    assert inputs.is_stale is not fresh
    assert inputs.symbol == 'BTCUSDT' and inputs.price == 110
    assert inputs.general_values == {'volume_5m_zscore': 1.5 if fresh else None,
        'price_prev_high_daily': None, 'price_prev_low_daily': None,
        'price_high_daily': 120 if fresh else None, 'price_low_daily': None}
    assert inputs.orderflow_values == {'delta_history_5m': [{'delta': 2}] if fresh else None}
    state.indicator_registry.get_module.assert_not_called()
    if fresh:
        node.history[0]['delta'] = 999
        assert inputs.orderflow_values['delta_history_5m'] == [{'delta': 2}]


@pytest.mark.asyncio
@pytest.mark.parametrize('fresh', [True, False])
async def test_data_endpoint_to_lab_decoder(monkeypatch, fresh):
    state, _ = make_state(fresh)
    monkeypatch.setenv('RTB_DATA_RESEARCH_INPUTS', '1')
    monkeypatch.setattr(research_routes, '_app_state', state)
    app = FastAPI()
    research_routes.mount_data_research_inputs(app)
    transport = httpx.ASGITransport(app=app, client=('127.0.0.1', 1234))
    async with httpx.AsyncClient(transport=transport, base_url='http://data') as client:
        response = await client.get('/api/data/v1/research/live-inputs')
    assert response.status_code == 200
    assert response.headers['cache-control'] == 'no-store'
    decoded, _ = lab_research_context._decode(response.content)
    assert decoded.is_stale is not fresh
    assert decoded.general_values['volume_5m_zscore'] == (1.5 if fresh else None)
    assert decoded.orderflow_values['delta_history_5m'] == ([{'delta': 2}] if fresh else None)
    state.indicator_registry.get_module.assert_not_called()
