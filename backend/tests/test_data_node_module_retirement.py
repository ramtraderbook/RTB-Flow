from unittest.mock import Mock

from backend.utils.indicator_scheduler import IndicatorScheduler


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
