import copy
import pytest

from backend.indicators.depth.book_tracker import BookChange
from backend_nautilus.indicators.depth.raw_book_tracker import RawBookTracker, SnapshotResult
from backend_nautilus.indicators.depth.pulling_detector import RawPullingDetector


def change(side, price, qty, ts, kind='PULLING'):
    remaining = qty if kind == 'PULLING' else 0
    trades = qty if kind == 'EXECUTION' else 0
    return BookChange(price, side, qty + remaining, remaining, -qty, kind, trades, ts)


def result(ts, *changes):
    return SnapshotResult('ready', ts, changes)


def test_outputs_expiry_and_price_after_seed():
    detector = RawPullingDetector()
    detector.set_price(5000)
    detector.update(SnapshotResult('seed', 1), price=100)
    detector.update(result(1000, change('bid', 100, 1, 1000), change('ask', 201, 2, 1000, 'REMOVED_LEVEL'), change('ask', 202, 8, 1000, 'EXECUTION')))
    values = detector.get_indicators()
    assert values['pulling_bid_volume_5m'] == 1
    assert values['pulling_ask_volume_5m'] == 2
    assert values['pulling_bid_count_5m'] == values['pulling_ask_count_5m'] == 1
    assert values['pulling_dominant'] == 'ASK'
    assert values['pulling_direction_signal'] == 'BULLISH'
    assert values['pulling_near_price'] is True
    assert values['pulling_zones'] == [{'price': 200.0, 'bid_qty': 0.0, 'ask_qty': 2}, {'price': 100.0, 'bid_qty': 1, 'ask_qty': 0.0}]
    assert values['pulling_significant_last']['timestamp'] == 1
    detector.update(result(301000))
    assert detector.get_indicators()['pulling_bid_volume_5m'] == 1
    detector.update(result(301001))
    assert detector.get_indicators()['pulling_bid_volume_5m'] == 0
    assert detector.get_indicators()['pulling_ask_volume_5m'] == 0


@pytest.mark.parametrize('bad', ['gap', 'no_data', 'invalid', 'overflow', 'seed'])
def test_discontinuity_clears_old_pulling(bad):
    tracker = RawBookTracker(max_trades=1)
    detector = RawPullingDetector()
    detector.update(tracker.process_snapshot(1000, {100: 10}, {101: 10}))
    detector.update(tracker.process_snapshot(1100, {100: 5}, {101: 10}))
    assert detector.get_indicators()['pulling_bid_volume_5m'] == 5
    if bad == 'overflow':
        tracker.add_trade(1101, 100, 1, 'sell')
        tracker.add_trade(1102, 100, 1, 'sell')
        outcome = tracker.process_snapshot(1200, {100: 1}, {101: 10})
    elif bad == 'seed':
        tracker.reset()
        outcome = tracker.process_snapshot(1200, {100: 1}, {101: 10})
    else:
        outcome = tracker.process_snapshot(1200, {102: 1} if bad == 'invalid' else {100: 1}, {101: 10}, **({bad: True} if bad != 'invalid' else {}))
    assert outcome.status == bad
    detector.update(outcome, price=100)
    assert detector.get_indicators() == {}


def test_invalid_inputs_leave_outputs_unchanged():
    detector = RawPullingDetector()
    detector.update(result(1000, change('bid', 100, 1, 1000)), price=100)
    before = copy.deepcopy(detector.get_indicators())
    invalid = [result(float('nan')), result('bad'), result(999),
               result(1100, change('wrong', 100, 1, 1100)),
               result(1100, change('bid', float('nan'), 1, 1100))]
    for item in invalid:
        with pytest.raises(ValueError):
            detector.update(item)
        assert detector.get_indicators() == before
    for price in (float('nan'), 'bad', -1):
        with pytest.raises(ValueError):
            detector.set_price(price)
        with pytest.raises(ValueError):
            detector.update(result(1100), price=price)
        assert detector.get_indicators() == before
    detector.update(result(1100))
    assert detector.get_indicators()['pulling_near_price'] is True


def test_deterministic_replay():
    def run():
        detector = RawPullingDetector()
        detector.update(SnapshotResult('seed', 10), price=100)
        detector.update(result(1000, change('ask', 101, 1, 1000)))
        return detector.get_indicators()
    assert run() == run()
    assert run()['pulling_direction_signal'] == 'BULLISH'


@pytest.mark.parametrize('before,after,delta,kind,trades', [
    (10, 8, -3, 'PULLING', 0),
    (10, 12, 2, 'PULLING', 0),
    (2, 0, -2, 'PULLING', 0),
    (10, 8, -2, 'EXECUTION', 0.5),
    (10, 8, -2, 'PULLING', 1.6),
    (10, 8, -2, 'REMOVED_LEVEL', 0),
    (0, 4, 4, 'STACKING', 0),
    (2, 2, 0, 'PULLING', 0),
    (1, 2, True, 'STACKING', 0),
])
def test_inconsistent_event_batch_is_rejected_atomically(before, after, delta, kind, trades):
    detector = RawPullingDetector()
    detector.update(result(1000, change('bid', 100, 1, 1000)), price=100)
    outputs = copy.deepcopy(detector.get_indicators())
    def recent_values():
        return [(e.price, e.side, e.qty, e.timestamp, e.significant)
                for e in detector.get_recent_significant()]

    recent = recent_values()
    invalid = BookChange(100, 'bid', before, after, delta, kind, trades, 2000)
    with pytest.raises(ValueError, match='^(invalid|inconsistent) change$'):
        detector.update(result(2000, change('ask', 101, 2, 2000), invalid), price=9000)
    assert detector.get_indicators() == outputs
    assert recent_values() == recent
    # Reusing the same timestamp proves rejection did not advance the clock;
    # unchanged proximity proves it did not apply the supplied reference price.
    detector.update(result(2000))
    assert detector.get_indicators() == outputs
