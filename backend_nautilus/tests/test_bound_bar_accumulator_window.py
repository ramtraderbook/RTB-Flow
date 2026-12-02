"""Bound L2 bars advance at source anchors even without later trades."""
import pytest
from backend_nautilus.backtest.l2_manifest import iter_continuous_bound_cycles
from backend_nautilus.data.catalog_helpers import BoundBarAccumulator


@pytest.mark.xfail(strict=True, reason="L2 segment window-end advancement deferred: requires anchor-driven advancement in l2_manifest (experimental lane)")
def test_bound_source_emits_empty_bars_before_later_l2_anchor():
    start = 1_800_057_600_000
    raw = [{'kind': 'checkpoint', 'timestamp': start, 'last_u': 1},
           {'kind': 'diff', 'timestamp': start+900000, 'U': 2, 'u': 2, 'pu': 1}]
    trades = [{'kind': 'agg_trade', 'timestamp': start+1000, 'price': 100000.,
               'quantity': 1., 'is_buyer_maker': False, 'source_order': 0, 'row_order': 0}]
    accumulator = BoundBarAccumulator(start_ms=start, end_ms=start+900000, timeframes=('5m',))
    cycles = list(iter_continuous_bound_cycles(raw, trades, accumulator=accumulator))
    bars = [event for cycle in cycles for event in cycle if event['kind'] == 'bar']
    assert [(b['timestamp'], b['close'], b['quantity']) for b in bars] == [
        (start+300000, 100000., 1.), (start+600000, 100000., 0.), (start+900000, 100000., 0.)]
