import pytest

from backend_nautilus.indicators.depth.raw_wall_tracker import RawWallTracker


def book(walls=(10, 10)):
    bids = {100 + i: 1.0 for i in range(20)}
    asks = {200 + i: 1.0 for i in range(20)}
    bids.update({110: walls[0], 111: walls[1]})
    asks.update({210: walls[0], 211: walls[1]})
    return bids, asks


def test_exact_levels_and_symmetry():
    result = RawWallTracker().update(1000, *book())
    assert [(w.side, w.price, w.qty) for w in result.walls] == [
        ('bid', 111, 10), ('bid', 110, 10), ('ask', 210, 10), ('ask', 211, 10)]


def test_threshold_boundary_and_independent_expected():
    tracker = RawWallTracker()
    result = tracker.update(1, {100: 5.0}, {200: 4.999})
    assert [(w.side, w.price, w.qty) for w in result.walls] == [('bid', 100, 5.0)]
    result = tracker.update(2, {100: 5, **{i: 1 for i in range(80, 99)}}, {200: 5})
    assert [(w.side, w.price) for w in result.walls] == [('bid', 100), ('ask', 200)]


def test_sample_sigma_changes_membership_with_population():
    tracker = RawWallTracker()
    result = tracker.update(1, {90: 10, 91: 1, 92: 1, 93: 1, 94: 1}, {200: 5})
    assert [(w.side, w.price) for w in result.walls] == [('ask', 200)]
    result = tracker.update(2, {90: 10, 91: 1, 92: 1, 93: 1, 94: 1, 95: 1}, {200: 5})
    assert [(w.side, w.price) for w in result.walls] == [('bid', 90), ('ask', 200)]


def test_lifetime_removal_and_reappearance_boundary():
    tracker = RawWallTracker()
    tracker.update(1000, {100: 5}, {200: 5})
    updated = tracker.update(2000, {100: 6}, {200: 6})
    assert [(w.first_seen_ms, w.last_seen_ms, w.lifetime_ms, w.peak_qty) for w in updated.walls] == [(1000, 2000, 1000, 6)] * 2
    removed = tracker.update(3000, {100: 1}, {200: 1})
    assert removed.walls == () and [(w.side, w.price) for w in removed.removed] == [('bid', 100), ('ask', 200)]
    returned = tracker.update(4999, {100: 5}, {200: 5})
    assert [w.first_seen_ms for w in returned.walls] == [3000, 3000]
    tracker.update(5000, {100: 1}, {200: 1})
    returned = tracker.update(7000, {100: 5}, {200: 5})
    assert [w.first_seen_ms for w in returned.walls] == [7000, 7000]


@pytest.mark.parametrize('kwargs', [{'gap': True}, {'no_data': True}])
def test_discontinuity_discards_state_without_removal(kwargs):
    tracker = RawWallTracker()
    tracker.update(1, {100: 5}, {200: 5})
    result = tracker.update(2, {100: 1}, {200: 1}, **kwargs)
    assert result.status in ('gap', 'no_data') and result.walls == result.removed == ()
    reseed = tracker.update(3, {100: 5}, {200: 5})
    assert reseed.status == 'seed' and [w.first_seen_ms for w in reseed.walls] == [3, 3]


@pytest.mark.parametrize('timestamp,bids,asks', [(1, {100: 5}, {200: 5}), (2, {100: float('nan')}, {200: 5}), (2, {200: 5}, {100: 5})])
def test_invalid_resets_without_inferred_removal(timestamp, bids, asks):
    tracker = RawWallTracker()
    tracker.update(1, {100: 5}, {200: 5})
    result = tracker.update(timestamp, bids, asks)
    assert result.status == 'invalid' and result.walls == result.removed == ()
    assert tracker.update(3, {100: 5}, {200: 5}).status == 'seed'


def test_history_is_bounded_and_results_deterministic():
    def run():
        tracker = RawWallTracker(max_history=2)
        results = [tracker.update(1, {100: 5}, {200: 5})]
        results.append(tracker.update(2, {100: 1}, {200: 1}))
        results.append(tracker.update(3, {101: 5}, {201: 5}))
        results.append(tracker.update(4, {101: 1}, {201: 1}))
        return results, tracker.history
    first = run()
    assert [(w.side, w.price) for w in first[1]] == [('bid', 101), ('ask', 201)]
    assert first == run()
