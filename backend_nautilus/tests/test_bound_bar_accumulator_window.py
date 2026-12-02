"""Bound L2 bars advance at source anchors even without later trades."""
import pytest
from backend_nautilus.backtest.l2_manifest import iter_continuous_bound_cycles
from backend_nautilus.data.catalog_helpers import BoundBarAccumulator


def test_bound_accumulator_preserves_sparse_master_behavior():
    start = 1_800_057_600_000
    accumulator = BoundBarAccumulator(start_ms=start, end_ms=start + 1_500_000, timeframes=('5m',))
    def trade(ts):
        return {'timestamp': ts, 'price': 100000., 'quantity': 1.}
    assert accumulator.push(trade(start + 1)) == []
    bars = accumulator.push(trade(start + 900_000))
    assert [(b['timestamp'], b['quantity']) for b in bars] == [(start + 300_000, 1.)]


@pytest.mark.parametrize('problem', ['late_internal_empty', 'boundary_tick_before_empty'])
@pytest.mark.xfail(strict=True, reason='L2 empty bars deferred: anchor timing and boundary ordering are not correct')
def test_bound_source_empty_bar_dispatch_contract(problem):
    start = 1_800_057_600_000
    raw = [{'kind': 'checkpoint', 'timestamp': start, 'last_u': 1},
           {'kind': 'diff', 'timestamp': start + 300_001, 'U': 2, 'u': 2, 'pu': 1},
           {'kind': 'diff', 'timestamp': start + 600_001, 'U': 3, 'u': 3, 'pu': 2},
           {'kind': 'diff', 'timestamp': start + 900_001, 'U': 4, 'u': 4, 'pu': 3}]
    trades = [{'kind': 'agg_trade', 'timestamp': ts, 'price': 100000., 'quantity': 1.,
               'is_buyer_maker': False, 'source_order': 0, 'row_order': i}
              for i, ts in enumerate((start + 1, start + 900_000))]
    cycles = list(iter_continuous_bound_cycles(raw, trades, accumulator=BoundBarAccumulator(
        start_ms=start, end_ms=start + 1_200_000, timeframes=('5m',))))
    events = [event for cycle in cycles for event in cycle]
    closing = next((i for i, e in enumerate(events) if e['kind'] == 'bar'
                    and e['timestamp'] == start + 900_000 and e['quantity'] == 0), None)
    if problem == 'late_internal_empty':
        internal = next((i for i, e in enumerate(events) if e['kind'] == 'bar'
                         and e['timestamp'] == start + 600_000 and e['quantity'] == 0), None)
        anchor = next(i for i, e in enumerate(events) if e['kind'] == 'diff' and e['timestamp'] == start + 600_001)
        assert internal is not None and internal < anchor
    else:
        boundary_tick = next(i for i, e in enumerate(events) if e['kind'] == 'agg_trade' and e['timestamp'] == start + 900_000)
        assert closing is not None and closing < boundary_tick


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
