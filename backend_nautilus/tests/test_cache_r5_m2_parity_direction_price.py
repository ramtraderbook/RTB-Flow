"""JD-A-R5 FIX M2 — the entry-times parity gate (``compare_entry_times`` /
``EntryTimesParityResult.matches``) must not be blind to a direction
(LONG<->SHORT) or entry_price swap happening at the SAME entry timestamp.

Before this fix, ``_entry_times_from_strategy`` returned ONLY
``float(t.entry_time)`` and ``.matches`` compared just those flat timestamp
lists. Two lanes that booked trades at identical timestamps but with a
flipped direction or a different fill price would be reported as a perfect
match — a false-green certification vector for the real signal-parity guard
(no known active trigger, but a real gap in what the gate actually verifies).

This fix extends the comparison to per-trade records
``(entry_time, direction, entry_price)`` while keeping the existing
``cache_entry_times_ms`` / ``fresh_entry_times_ms`` flat-timestamp fields for
backward compatibility with existing callers/tests.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import pytest

from backend_nautilus.backtest.cache_verify import (
    EntryTimesParityResult,
    _entry_records_from_strategy,
    _entry_times_from_strategy,
)


@dataclass
class _FakeTrade:
    entry_time: float
    direction: str
    entry_price: float


class _FakeSim:
    def __init__(self, trades):
        self.trade_history = trades


class _FakeStrategy:
    def __init__(self, trades):
        self._sim = _FakeSim(trades)


class TestEntryRecordsExtraction:
    def test_extracts_time_direction_price_sorted_by_time(self):
        strategy = _FakeStrategy(
            [
                _FakeTrade(entry_time=200.0, direction="SHORT", entry_price=101.5),
                _FakeTrade(entry_time=100.0, direction="LONG", entry_price=100.0),
            ]
        )
        records = _entry_records_from_strategy(strategy)
        assert records == [
            (100.0, "LONG", 100.0),
            (200.0, "SHORT", 101.5),
        ]

    def test_empty_when_no_sim(self):
        class _NoSimStrategy:
            pass

        assert _entry_records_from_strategy(_NoSimStrategy()) == []

    def test_flat_entry_times_still_available_for_backcompat(self):
        strategy = _FakeStrategy(
            [_FakeTrade(entry_time=100.0, direction="LONG", entry_price=100.0)]
        )
        assert _entry_times_from_strategy(strategy) == [100.0]


class TestMatchesIsBlindToNothingNow:
    def _result(
        self,
        cache_trades: list[_FakeTrade],
        fresh_trades: list[_FakeTrade],
    ) -> EntryTimesParityResult:
        cache_records = _entry_records_from_strategy(_FakeStrategy(cache_trades))
        fresh_records = _entry_records_from_strategy(_FakeStrategy(fresh_trades))
        return EntryTimesParityResult(
            strategy_name="fake",
            cache_entry_times_ms=[r[0] for r in cache_records],
            fresh_entry_times_ms=[r[0] for r in fresh_records],
            cache_entry_records=cache_records,
            fresh_entry_records=fresh_records,
        )

    def test_identical_records_match(self):
        trades = [_FakeTrade(entry_time=100.0, direction="LONG", entry_price=100.0)]
        result = self._result(trades, trades)
        assert result.matches is True

    def test_same_timestamp_flipped_direction_does_not_match(self):
        cache = [_FakeTrade(entry_time=100.0, direction="LONG", entry_price=100.0)]
        fresh = [_FakeTrade(entry_time=100.0, direction="SHORT", entry_price=100.0)]
        result = self._result(cache, fresh)
        assert result.matches is False

    def test_same_timestamp_different_price_does_not_match(self):
        cache = [_FakeTrade(entry_time=100.0, direction="LONG", entry_price=100.0)]
        fresh = [_FakeTrade(entry_time=100.0, direction="LONG", entry_price=101.0)]
        result = self._result(cache, fresh)
        assert result.matches is False

    def test_flat_timestamp_lists_alone_would_have_matched(self):
        """Sanity check that this is a REAL regression the old comparison
        missed — the flat ms lists are identical even though direction
        differs."""
        cache = [_FakeTrade(entry_time=100.0, direction="LONG", entry_price=100.0)]
        fresh = [_FakeTrade(entry_time=100.0, direction="SHORT", entry_price=100.0)]
        result = self._result(cache, fresh)
        assert result.cache_entry_times_ms == result.fresh_entry_times_ms
        assert result.matches is False
