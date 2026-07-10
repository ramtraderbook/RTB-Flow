"""JD-A-003 (WARNING, confirmed) — the warmup-matched fresh lane in
``cache_verify.compare_entry_times`` replays ``[chunk_start_day, date_from)``
through the SAME strategy instance as ``[date_from, date_to]``, to keep
ACTOR/indicator state warm. Without a reset at the ``date_from`` boundary, the
strategy's own TRADE state (cooldowns, daily counters, pending native
exits/entries) also survives past the boundary — while the cache-eval lane
always starts perfectly flat and cold at ``date_from``. A cooldown or
daily-trade-count booked during the warmup window could then suppress (or
otherwise skew) an entry the cache lane still emits at/after ``date_from``:
a false "divergence" (or, worse, a MASKED one) that is an artifact of this
parity check's own warmup lane, not an evaluator bug.

These tests exercise ``_reset_strategy_trade_state_at_boundary`` directly
(unit-level — a full engine replay is not required to prove the reset
contract) using a lightweight fake strategy object.
"""
from __future__ import annotations

import pytest

from backend_nautilus.backtest.cache_verify import (
    WarmupPositionStillOpenError,
    _reset_strategy_trade_state_at_boundary,
)


class _FakeStrategy:
    """Minimal stand-in exposing only the attributes the reset touches."""

    def __init__(self) -> None:
        self._current_position = None
        self._pending_native_exit = None
        self._pending_native_entry = None
        self._native_open_trade = None
        self._daily_count: dict = {}
        self._last_day: int = -1
        self._last_signal_time: dict = {}


class TestResetClearsCooldownAndDailyCounterState:
    def test_daily_count_and_last_day_reset_to_cold_defaults(self):
        strat = _FakeStrategy()
        strat._daily_count = {"momentum_long": 3}
        strat._last_day = 5

        _reset_strategy_trade_state_at_boundary(strat, date_from="2026-03-10")

        assert strat._daily_count == {}
        assert strat._last_day == -1

    def test_cooldown_state_reset(self):
        """A signal fired late in the warmup window would otherwise leave a
        cooldown active into the target window, suppressing (or shifting)
        an entry the cache lane still emits at date_from."""
        strat = _FakeStrategy()
        strat._last_signal_time = {"momentum_long": 1_773_100_000_000.0}

        _reset_strategy_trade_state_at_boundary(strat, date_from="2026-03-10")

        assert strat._last_signal_time == {}

    def test_pending_native_exit_and_entry_and_open_trade_cleared(self):
        strat = _FakeStrategy()
        strat._pending_native_exit = {"order_id": "X"}
        strat._pending_native_entry = {"order_id": "Y"}
        strat._native_open_trade = {"trade": "Z"}

        _reset_strategy_trade_state_at_boundary(strat, date_from="2026-03-10")

        assert strat._pending_native_exit is None
        assert strat._pending_native_entry is None
        assert strat._native_open_trade is None


class TestOpenPositionAtBoundaryFailsClosed:
    def test_open_position_raises_instead_of_being_silently_cleared(self):
        strat = _FakeStrategy()
        strat._current_position = object()  # sentinel: still open at date_from

        with pytest.raises(WarmupPositionStillOpenError):
            _reset_strategy_trade_state_at_boundary(strat, date_from="2026-03-10")

        # Fail-closed means untouched, not force-flattened.
        assert strat._current_position is not None

    def test_error_message_mentions_the_boundary_date(self):
        strat = _FakeStrategy()
        strat._current_position = object()

        with pytest.raises(WarmupPositionStillOpenError) as exc_info:
            _reset_strategy_trade_state_at_boundary(strat, date_from="2026-03-10")

        assert "2026-03-10" in str(exc_info.value)
        assert exc_info.value.day == "2026-03-10"
