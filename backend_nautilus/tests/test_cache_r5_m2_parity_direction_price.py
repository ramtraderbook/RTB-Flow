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

    def test_does_not_crash_on_mixed_none_and_float_price_at_same_ts(self):
        """JD-A-007/JD-B-003: a plain `sorted()` over (ts, direction, price)
        tuples raises TypeError when two records share (ts, direction) but
        one has entry_price=None (a test-double-only fixture — real
        SimulatedTrade instances always set entry_price) and the other a
        float, since Python cannot compare None < float. Must not crash."""

        class _NoPriceTrade:
            def __init__(self, entry_time, direction):
                self.entry_time = entry_time
                self.direction = direction
                # deliberately no entry_price attribute at all

        strategy = _FakeStrategy(
            [
                _NoPriceTrade(entry_time=100.0, direction="LONG"),
                _FakeTrade(entry_time=100.0, direction="LONG", entry_price=100.0),
            ]
        )
        # Must not raise.
        records = _entry_records_from_strategy(strategy)
        assert len(records) == 2
        assert {r[2] for r in records} == {None, 100.0}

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


class TestDirectionAndPriceMismatchesReportAllDuplicateTimestamps:
    """JD-A-008: direction_mismatches/price_mismatches previously keyed a
    dict by entry_time — two+ trades sharing the exact same entry_time
    collapsed to "last one wins", under-reporting real mismatches. They must
    now report EVERY same-timestamp trade's mismatch, not just the last."""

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

    def test_two_trades_at_same_ts_both_direction_mismatches_reported(self):
        # NOTE: _entry_records_from_strategy sorts by (entry_time, direction,
        # entry_price) — use distinct entry_prices to control ordering
        # deterministically within the same entry_time.
        cache = [
            _FakeTrade(entry_time=100.0, direction="LONG", entry_price=100.0),
            _FakeTrade(entry_time=100.0, direction="LONG", entry_price=101.0),
        ]
        fresh = [
            _FakeTrade(entry_time=100.0, direction="SHORT", entry_price=100.0),
            _FakeTrade(entry_time=100.0, direction="SHORT", entry_price=101.0),
        ]
        result = self._result(cache, fresh)

        # A dict-keyed-by-entry_time implementation would report only 1
        # mismatch here (the second overwriting the first in the dict).
        assert len(result.direction_mismatches) == 2
        assert result.direction_mismatches == [
            (100.0, "LONG", "SHORT"),
            (100.0, "LONG", "SHORT"),
        ]

    def test_two_trades_at_same_ts_both_price_mismatches_reported(self):
        cache = [
            _FakeTrade(entry_time=100.0, direction="LONG", entry_price=100.0),
            _FakeTrade(entry_time=100.0, direction="SHORT", entry_price=200.0),
        ]
        fresh = [
            _FakeTrade(entry_time=100.0, direction="LONG", entry_price=150.0),
            _FakeTrade(entry_time=100.0, direction="SHORT", entry_price=250.0),
        ]
        result = self._result(cache, fresh)

        assert len(result.price_mismatches) == 2
        assert (100.0, 100.0, 150.0) in result.price_mismatches
        assert (100.0, 200.0, 250.0) in result.price_mismatches


class TestSameTimestampUnequalCountSurfacesDiagnostic:
    """JD-A-005/JD-B-003: a same-ts bucket with a DIFFERENT trade count
    between cache and fresh (e.g. cache has 2, fresh has 1) must not
    silently truncate to the shorter list via ``zip`` — ``.matches`` must
    stay False (already fail-closed) AND a diagnostic must name the surplus,
    instead of leaving direction_mismatches/price_mismatches empty."""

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

    def test_unequal_same_ts_count_fails_and_reports_count_mismatch(self):
        cache = [
            _FakeTrade(entry_time=100.0, direction="LONG", entry_price=100.0),
            _FakeTrade(entry_time=100.0, direction="LONG", entry_price=101.0),
        ]
        fresh = [
            _FakeTrade(entry_time=100.0, direction="LONG", entry_price=100.0),
        ]
        result = self._result(cache, fresh)

        # Gate must still fail-closed (unaffected by this fix).
        assert result.matches is False

        # Diagnostic must be non-empty and name the surplus (2 cache vs 1 fresh).
        assert result.count_mismatches == [(100.0, 2, 1)]

    def test_cache_surplus_does_not_leak_none_into_direction_or_price_mismatches(self):
        """JD-A-002/JD-B-002: cache=2/fresh=1 at the same ts, with the paired
        (first) record equal on direction/price. The surplus cache record
        must surface ONLY via count_mismatches -- it must NOT leak a
        None-filled fake entry into direction_mismatches/price_mismatches."""
        cache = [
            _FakeTrade(entry_time=100.0, direction="LONG", entry_price=100.0),
            _FakeTrade(entry_time=100.0, direction="LONG", entry_price=101.0),
        ]
        fresh = [
            _FakeTrade(entry_time=100.0, direction="LONG", entry_price=100.0),
        ]
        result = self._result(cache, fresh)

        assert result.matches is False
        assert result.count_mismatches == [(100.0, 2, 1)]
        assert result.direction_mismatches == []
        assert result.price_mismatches == []

    def test_fresh_surplus_does_not_leak_none_into_direction_or_price_mismatches(self):
        """JD-A-002/JD-B-002 mirror case: cache=1/fresh=2 at the same ts. Must
        be symmetric with the cache-surplus case above -- surfaced ONLY via
        count_mismatches, never as a None-filled direction/price entry."""
        cache = [
            _FakeTrade(entry_time=100.0, direction="LONG", entry_price=100.0),
        ]
        fresh = [
            _FakeTrade(entry_time=100.0, direction="LONG", entry_price=100.0),
            _FakeTrade(entry_time=100.0, direction="LONG", entry_price=101.0),
        ]
        result = self._result(cache, fresh)

        assert result.matches is False
        assert result.count_mismatches == [(100.0, 1, 2)]
        assert result.direction_mismatches == []
        assert result.price_mismatches == []

    def test_genuine_same_position_direction_swap_still_reported_with_no_none(self):
        """A genuine same-position mismatch (equal counts, both sides present)
        must still be caught, and must never contain a None -- restores the
        declared tuple[float, str, str] / tuple[float, float, float] types."""
        cache = [_FakeTrade(entry_time=100.0, direction="LONG", entry_price=100.0)]
        fresh = [_FakeTrade(entry_time=100.0, direction="SHORT", entry_price=100.0)]
        result = self._result(cache, fresh)

        assert result.matches is False
        assert result.direction_mismatches == [(100.0, "LONG", "SHORT")]
        assert all(None not in entry for entry in result.direction_mismatches)
        assert all(None not in entry for entry in result.price_mismatches)
