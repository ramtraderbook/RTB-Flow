"""F5 — StackingDetector must prune stale price-keyed dicts.

`_execution_timestamps` and `_refreshing_candidates` are keyed by exact
BookChange.price floats and were never cleaned: ~27,600 distinct keys/day
(~100 MB/day). Keys whose newest sample is older than every relevance window
(REFRESHING_WINDOW = 60s; the execution→stacking link only looks back 5s)
can never influence detection again, so pruning them is behaviour-preserving.

The detector clock is event-driven (sim-time from BookChange.timestamp, ms
epoch — fidelity CORE rule, never wall-clock), so these tests advance time by
stamping the synthetic changes, not by monkeypatching `time.time`.
"""
from __future__ import annotations

from backend.indicators.depth.book_tracker import BookChange
from backend.indicators.depth.stacking import StackingDetector

BASE_TS_MS = 1_000_000_000_000.0


def _change(
    price: float,
    change_type: str,
    ts_ms: float,
    qty_delta: float = 0.3,
    side: str = "bid",
) -> BookChange:
    return BookChange(
        price=price,
        side=side,
        qty_before=1.0,
        qty_after=1.0 + qty_delta,
        qty_delta=qty_delta,
        change_type=change_type,
        trade_volume=0.0,
        timestamp=ts_ms,
    )


class TestPruneBoundsKeys:
    def test_key_count_stays_bounded_across_long_price_walk(self) -> None:
        det = StackingDetector()
        det.set_price(100_000.0)

        # 4 hours of snapshots, one per second, each at a NEW distinct price:
        # without pruning this accumulates 14,400 keys in each dict.
        now_ms = BASE_TS_MS
        for i in range(14_400):
            now_ms += 1_000.0
            price = 100_000.0 + i
            det.on_book_changes(
                [_change(price, "EXECUTION", now_ms), _change(price, "STACKING", now_ms)],
                bids={}, asks={},
            )

        # Bounded by the relevance window (60s) plus the prune cadence slack —
        # far below the unbounded 14,400.
        assert len(det._execution_timestamps) <= 200
        assert len(det._refreshing_candidates) <= 200

    def test_stale_keys_removed_but_in_window_keys_kept(self) -> None:
        det = StackingDetector()

        now_ms = BASE_TS_MS
        old_price = 90_000.0
        det.on_book_changes(
            [_change(old_price, "EXECUTION", now_ms), _change(old_price, "STACKING", now_ms)],
            bids={}, asks={},
        )
        assert old_price in det._execution_timestamps

        # Advance far past every relevance window, touch a fresh price.
        now_ms += 3_600_000.0
        fresh_price = 95_000.0
        det.on_book_changes(
            [_change(fresh_price, "EXECUTION", now_ms), _change(fresh_price, "STACKING", now_ms)],
            bids={}, asks={},
        )

        assert old_price not in det._execution_timestamps
        assert old_price not in det._refreshing_candidates
        assert fresh_price in det._execution_timestamps


class TestPruneIsBehaviourPreserving:
    def test_detection_output_identical_for_in_window_prices(self) -> None:
        """A detector polluted with long-stale keys (then pruned) must produce
        exactly the same indicators as a fresh detector fed only the in-window
        events at the same absolute times."""
        polluted = StackingDetector()
        polluted.set_price(100_000.0)

        # Stale noise: non-significant events, older than WINDOW_SECONDS (300s)
        # and REFRESHING_WINDOW (60s), at prices never touched again.
        now_ms = BASE_TS_MS
        for i in range(50):
            now_ms += 1_000.0
            price = 50_000.0 + i
            polluted.on_book_changes(
                [_change(price, "EXECUTION", now_ms, qty_delta=0.1),
                 _change(price, "STACKING", now_ms, qty_delta=0.1)],
                bids={}, asks={},
            )

        now_ms += 3_600_000.0  # everything above is now ancient history
        start_ms = now_ms

        fresh = StackingDetector()
        fresh.set_price(100_000.0)

        # Identical in-window sequence for both detectors: an execution then
        # repeated stacking at the same price → refreshing confirmation path.
        price = 100_050.0
        for k in range(5):
            ts_ms = start_ms + k * 2_000.0
            changes = [_change(price, "EXECUTION", ts_ms, qty_delta=0.6),
                       _change(price, "STACKING", ts_ms, qty_delta=0.6)]
            polluted.on_book_changes(changes, bids={}, asks={})
            fresh.on_book_changes(changes, bids={}, asks={})

        assert polluted.get_indicators() == fresh.get_indicators()
        assert dict(polluted._confirmed_refreshing) == dict(fresh._confirmed_refreshing)
