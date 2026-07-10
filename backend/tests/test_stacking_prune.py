"""F5 — StackingDetector must prune stale price-keyed dicts.

`_execution_timestamps` and `_refreshing_candidates` are keyed by exact
BookChange.price floats and were never cleaned: ~27,600 distinct keys/day
(~100 MB/day). Keys whose newest sample is older than every relevance window
(REFRESHING_WINDOW = 60s; the execution→stacking link only looks back 5s)
can never influence detection again, so pruning them is behaviour-preserving.
"""
from __future__ import annotations

import pytest

from backend.indicators.depth.book_tracker import BookChange
from backend.indicators.depth.stacking import StackingDetector


def _change(price: float, change_type: str, qty_delta: float = 0.3, side: str = "bid") -> BookChange:
    return BookChange(
        price=price,
        side=side,
        qty_before=1.0,
        qty_after=1.0 + qty_delta,
        qty_delta=qty_delta,
        change_type=change_type,
        trade_volume=0.0,
        timestamp=0.0,
    )


@pytest.fixture()
def clock(monkeypatch):
    now = [1_000_000.0]
    monkeypatch.setattr(
        "backend.indicators.depth.stacking.time.time", lambda: now[0]
    )
    return now


class TestPruneBoundsKeys:
    def test_key_count_stays_bounded_across_long_price_walk(self, clock):
        det = StackingDetector()
        det.set_price(100_000.0)

        # 4 hours of snapshots, one per second, each at a NEW distinct price:
        # without pruning this accumulates 14,400 keys in each dict.
        for i in range(14_400):
            clock[0] += 1.0
            price = 100_000.0 + i
            det.on_book_changes(
                [_change(price, "EXECUTION"), _change(price, "STACKING")],
                bids={}, asks={},
            )

        # Bounded by the relevance window (60s) plus the prune cadence slack —
        # far below the unbounded 14,400.
        assert len(det._execution_timestamps) <= 200
        assert len(det._refreshing_candidates) <= 200

    def test_stale_keys_removed_but_in_window_keys_kept(self, clock):
        det = StackingDetector()

        old_price = 90_000.0
        det.on_book_changes(
            [_change(old_price, "EXECUTION"), _change(old_price, "STACKING")],
            bids={}, asks={},
        )
        assert old_price in det._execution_timestamps

        # Advance far past every relevance window, touch a fresh price.
        clock[0] += 3_600.0
        fresh_price = 95_000.0
        det.on_book_changes(
            [_change(fresh_price, "EXECUTION"), _change(fresh_price, "STACKING")],
            bids={}, asks={},
        )

        assert old_price not in det._execution_timestamps
        assert old_price not in det._refreshing_candidates
        assert fresh_price in det._execution_timestamps


class TestPruneIsBehaviourPreserving:
    def test_detection_output_identical_for_in_window_prices(self, clock):
        """A detector polluted with long-stale keys (then pruned) must produce
        exactly the same indicators as a fresh detector fed only the in-window
        events at the same absolute times."""
        polluted = StackingDetector()
        polluted.set_price(100_000.0)

        # Stale noise: non-significant events, older than WINDOW_SECONDS (300s)
        # and REFRESHING_WINDOW (60s), at prices never touched again.
        for i in range(50):
            clock[0] += 1.0
            price = 50_000.0 + i
            polluted.on_book_changes(
                [_change(price, "EXECUTION", qty_delta=0.1),
                 _change(price, "STACKING", qty_delta=0.1)],
                bids={}, asks={},
            )

        clock[0] += 3_600.0  # everything above is now ancient history
        start = clock[0]

        fresh = StackingDetector()
        fresh.set_price(100_000.0)

        # Identical in-window sequence for both detectors: an execution then
        # repeated stacking at the same price → refreshing confirmation path.
        price = 100_050.0
        for k in range(5):
            clock[0] = start + k * 2.0
            changes = [_change(price, "EXECUTION", qty_delta=0.6),
                       _change(price, "STACKING", qty_delta=0.6)]
            polluted.on_book_changes(changes, bids={}, asks={})
            fresh.on_book_changes(changes, bids={}, asks={})

        assert polluted.get_indicators() == fresh.get_indicators()
        assert dict(polluted._confirmed_refreshing) == dict(fresh._confirmed_refreshing)
