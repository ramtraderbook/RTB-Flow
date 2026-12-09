from unittest.mock import Mock

import pytest

from backend.utils.indicator_scheduler import IndicatorScheduler


@pytest.mark.parametrize('keyword', ['general_module', 'orderflow_module', 'signal_engine'])
def test_scheduler_rejects_retired_constructor_arguments(keyword):
    with pytest.raises(TypeError):
        IndicatorScheduler(**{keyword: Mock()})


def test_node_scheduler_still_feeds_depth():
    depth = Mock()
    scheduler = IndicatorScheduler(indicator_source='node', depth_module=depth)
    scheduler.push_trades([{'timestamp': 1}])
    scheduler.push_mark_price({'timestamp': 1})
    scheduler.push_bar_closed('5m', {'period_start': 1})
    scheduler._compute_cycle_sync()
    depth.process_trade_sync.assert_called_once_with({'timestamp': 1})
