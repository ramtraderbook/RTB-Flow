import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend import main
from backend.indicators.base import IndicatorRegistry
from backend.utils.indicator_scheduler import IndicatorScheduler


@pytest.mark.parametrize('source', ['node', 'legacy', 'shadow'])
def test_indicator_startup_respects_source(monkeypatch, source):
    calls = []
    class Module:
        def __init__(self, *args, **kwargs):
            calls.append(self)
            self.module_name = 'general' if len(calls) == 1 else 'orderflow'
        def set_database(self, db): pass
        def set_runtime_loop(self, loop): pass
        def set_alert_callback(self, cb): pass
        async def initialize(self, **kwargs): pass
        def on_period_open(self, *args): pass
    def forbidden(*args, **kwargs):
        raise AssertionError('legacy constructed')
    monkeypatch.setattr(main, 'GeneralModule', forbidden if source == 'node' else Module)
    monkeypatch.setattr(main, 'OrderFlowModule', forbidden if source == 'node' else Module)
    state = SimpleNamespace(rest_client=object(), db=object(), indicator_registry=IndicatorRegistry(),
                            aggregator=SimpleNamespace(set_period_open_callback=Mock()), general_module=None)
    general, orderflow = asyncio.run(main._initialize_legacy_indicators(state, source, None))
    assert (general is None) == (source == 'node')
    assert (orderflow is None) == (source == 'node')
    assert len(calls) == (0 if source == 'node' else 2)
    assert state.aggregator.set_period_open_callback.call_count == (0 if source == 'node' else 1)


def test_node_scheduler_never_feeds_injected_legacy_modules():
    legacy = Mock()
    depth = Mock()
    scheduler = IndicatorScheduler(indicator_source='node', general_module=legacy,
                                   orderflow_module=legacy, depth_module=depth)
    scheduler.push_trades([{'timestamp': 1}])
    scheduler.push_mark_price({'timestamp': 1})
    scheduler.push_bar_closed('5m', {'period_start': 1})
    scheduler._compute_cycle_sync()
    depth.process_trade_sync.assert_called_once_with({'timestamp': 1})
    legacy.process_trade_sync.assert_not_called()
    legacy.process_mark_price_sync.assert_not_called()
    legacy.on_period_close_sync.assert_not_called()
