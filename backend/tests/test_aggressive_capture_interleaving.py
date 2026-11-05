"""Regresión independiente: fallos y appends intercalados conservan el cap."""
import asyncio
import sqlite3

import pytest

from backend.engine.aggressive_orders import AggressiveOrderTracker
from backend.main import flush_aggressive_orders_once


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_capture_failure_then_interleaved_success(cancel):
    tracker = AggressiveOrderTracker(pending_limit=3)

    def add(ts):
        return tracker.add(dict(
            timestamp=ts, price=65000.0, quantity=0.02,
            is_buyer_maker=False,
        ))

    first = add(1)

    class Failing:
        async def insert_aggressive_orders(self, rows):
            assert rows == [first]
            add(1)
            add(2)
            add(3)
            if cancel:
                raise asyncio.CancelledError()
            raise sqlite3.OperationalError("synthetic disk full")

    error = asyncio.CancelledError if cancel else sqlite3.OperationalError
    with pytest.raises(error):
        await flush_aggressive_orders_once(Failing(), tracker)
    pending = tracker.snapshot_pending()
    assert len(pending) == 3 and pending[0] is first
    assert pending[1] == first and pending[1] is not first

    class Successful:
        async def insert_aggressive_orders(self, rows):
            pass

    assert await flush_aggressive_orders_once(Successful(), tracker) == 3
    first = add(5)

    class Interleaved:
        async def insert_aggressive_orders(self, rows):
            add(5)
            add(6)
            add(7)

    assert await flush_aggressive_orders_once(Interleaved(), tracker) == 1
    remaining = tracker.snapshot_pending()
    assert [row["timestamp"] for row in remaining] == [5, 6]
    assert remaining[0] is not first
    assert tracker.get_capture_status() == dict(
        pending=2, pending_limit=3, paused=False, skipped_total=2,
        gap_count=2, last_gap_start_timestamp=7, last_skipped_timestamp=7,
    )
    assert tracker.get_summary()["large_buy_count"] == 8
    assert tracker.get_recent(limit=1)[0]["timestamp"] == 7
