import pytest

from backend_nautilus.indicators.depth.raw_book_tracker import RawBookTracker


def snap(t, bids=None, asks=None, **flags):
    return dict(timestamp_ms=t, bids={100: 10} if bids is None else bids,
                asks={101: 10} if asks is None else asks, **flags)


def test_matching_future_consumption_and_symmetry():
    tracker = RawBookTracker(trade_window_ms=100)
    assert tracker.process_snapshot(**snap(1000)).status == 'seed'
    tracker.add_trade(1050, 100, 4, 'sell')
    tracker.add_trade(1051, 101, 4, 'buy')
    tracker.add_trade(1200, 100, 10, 'sell')
    changes = tracker.process_snapshot(**snap(1100, {100: 6}, {101: 6})).changes
    assert [(c.side, c.change_type, c.trade_volume, c.timestamp) for c in changes] == [
        ('bid', 'EXECUTION', 4, 1100), ('ask', 'EXECUTION', 4, 1100)]
    assert [c.change_type for c in tracker.process_snapshot(**snap(1150, {100: 5}, {101: 5})).changes] == ['PULLING', 'PULLING']
    assert [c.change_type for c in tracker.process_snapshot(**snap(1200, {100: 1}, {101: 1})).changes] == ['EXECUTION', 'PULLING']


@pytest.mark.parametrize('trade_ts,expected', [(1099, 'PULLING'), (1100, 'EXECUTION'), (1101, 'EXECUTION')])
def test_window_boundary(trade_ts, expected):
    tracker = RawBookTracker(trade_window_ms=100)
    tracker.process_snapshot(**snap(1000))
    tracker.add_trade(trade_ts, 100, 4, 'sell')
    assert tracker.process_snapshot(**snap(1200, {100: 6})).changes[0].change_type == expected


def test_threshold_side_price_and_level_types():
    tracker = RawBookTracker()
    tracker.process_snapshot(**snap(1, {100: 10, 99: 2}, {101: 10, 102: 2}))
    tracker.add_trade(2, 100, 3.2, 'sell')
    tracker.add_trade(2, 101, 3.19, 'buy')
    tracker.add_trade(2, 99, 50, 'buy')
    tracker.add_trade(2, 102.01, 50, 'buy')
    changes = tracker.process_snapshot(**snap(3, {100: 6, 98: 1}, {101: 6, 102: 3, 103: 1})).changes
    assert [(c.side, c.price, c.change_type) for c in changes] == [
        ('bid', 98, 'NEW_LEVEL'), ('bid', 99, 'REMOVED_LEVEL'), ('bid', 100, 'EXECUTION'),
        ('ask', 101, 'PULLING'), ('ask', 102, 'STACKING'), ('ask', 103, 'NEW_LEVEL')]


@pytest.mark.parametrize('kwargs,status', [({'gap': True}, 'gap'), ({'no_data': True}, 'no_data'),
    ({'bids': {102: 1}}, 'invalid'), ({'bids': {100: -1}}, 'invalid'),
    ({'timestamp_ms': float('nan')}, 'invalid'), ({'timestamp_ms': 'bad'}, 'invalid'),
    ({'timestamp_ms': 1000}, 'invalid')])
def test_bad_books_reset_and_reseed(kwargs, status):
    tracker = RawBookTracker()
    tracker.process_snapshot(**snap(1000))
    tracker.add_trade(1001, 100, 9, 'sell')
    args = snap(1010)
    args.update(kwargs)
    result = tracker.process_snapshot(**args)
    assert (result.status, result.changes) == (status, ())
    assert tracker.process_snapshot(**snap(1020, {100: 2})).status == 'seed'
    assert tracker.process_snapshot(**snap(1030, {100: 1})).changes[0].change_type == 'PULLING'


def test_overflow_must_not_fabricate_pulling():
    tracker = RawBookTracker(max_trades=1)
    tracker.process_snapshot(**snap(1000))
    tracker.add_trade(1001, 100, 10, 'sell')
    tracker.add_trade(1002, 101, 1, 'buy')
    result = tracker.process_snapshot(**snap(1003, {100: 1}))
    assert (result.status, result.changes) == ('overflow', ())
    assert tracker.process_snapshot(**snap(1004, {100: 1})).status == 'seed'


def test_invalid_trade_rejected_without_affecting_correlation():
    tracker = RawBookTracker()
    tracker.process_snapshot(**snap(1))
    tracker.add_trade(2, 100, 4, 'sell')
    for args in [(float('nan'), 100, 1, 'sell'), (2, 'x', 1, 'sell'), (2, 100, 1, 'bad')]:
        with pytest.raises(ValueError):
            tracker.add_trade(*args)
    assert tracker.process_snapshot(**snap(3, {100: 6})).changes[0].change_type == 'EXECUTION'


def test_deterministic_replay():
    def run():
        tracker = RawBookTracker()
        tracker.process_snapshot(**snap(1))
        tracker.add_trade(2, 100.01, 8, 'sell')
        return tracker.process_snapshot(**snap(3, {100: 2}))
    assert run() == run()
    assert run().changes[0].change_type == 'PULLING'
