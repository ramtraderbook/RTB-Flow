"""Tests unitarios de `BucketDeltaTracker` (design §4.1, ADR-2).

Pure function of (prev_state, current_snapshot) — sin timestamps propios.
"""
from __future__ import annotations

from backend_nautilus.indicators.depth.bucket_delta_tracker import (
    BucketDelta,
    BucketDeltaTracker,
)


def test_first_call_seeds_and_returns_empty():
    tracker = BucketDeltaTracker()
    deltas = tracker.update({100.0: 1.0, 200.0: 2.0}, {300.0: 3.0})
    assert deltas == []


def test_positive_deltas_emitted_negative_and_zero_not_emitted():
    tracker = BucketDeltaTracker()
    tracker.update({100.0: 1.0}, {200.0: 1.0})

    deltas = tracker.update({100.0: 2.5, 300.0: 0.0}, {200.0: 0.5, 400.0: 4.0})

    # bid 100.0: 2.5 - 1.0 = +1.5 -> emitted
    # bid 300.0: missing in prev -> prev=0.0, curr=0.0 -> delta 0 -> NOT emitted
    # ask 200.0: 0.5 - 1.0 = -0.5 -> NOT emitted (negative)
    # ask 400.0: missing in prev -> prev=0.0, curr=4.0 -> delta +4.0 -> emitted
    assert deltas == [
        BucketDelta(bucket_price=100.0, side="bid", qty_delta=1.5, curr_qty=2.5),
        BucketDelta(bucket_price=400.0, side="ask", qty_delta=4.0, curr_qty=4.0),
    ]


def test_emission_order_sorted_by_bucket_price_regardless_of_input_order():
    tracker = BucketDeltaTracker()
    tracker.update({}, {})

    # Insert in reverse/unsorted dict order — Python dicts preserve insertion order.
    bid = {300.0: 1.0, 100.0: 1.0, 200.0: 1.0}
    ask = {}
    deltas = tracker.update(bid, ask)

    bid_deltas = [d for d in deltas if d.side == "bid"]
    prices = [d.bucket_price for d in bid_deltas]
    assert prices == sorted(prices)
    assert prices == [100.0, 200.0, 300.0]


def test_delta_baseline_is_previously_forwarded_snapshot():
    tracker = BucketDeltaTracker()
    snapshot = {100.0: 1.0}
    tracker.update(snapshot, {})

    first = tracker.update({100.0: 3.0}, {})
    assert first == [BucketDelta(bucket_price=100.0, side="bid", qty_delta=2.0, curr_qty=3.0)]

    # Calling update again with the SAME snapshot should yield all-zero deltas -> [].
    second = tracker.update({100.0: 3.0}, {})
    assert second == []
