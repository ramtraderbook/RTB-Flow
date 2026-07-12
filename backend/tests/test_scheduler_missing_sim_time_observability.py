"""FIX 5 (indicators re-audit) — IndicatorScheduler observability for
MissingSimTimeError.

`MissingSimTimeError` is now fail-loud from several value paths (see
backend/indicators/general/{price_levels,volume_profile,vwap,
vwap_multiperiod}.py). Before this fix, a mid-cycle raise from
`process_trade_sync()` inside `_compute_cycle_sync()` would propagate all
the way to `_timer_loop()`'s generic `except Exception`, silently dropping
the REST of that trade batch with only an unspecific "IndicatorScheduler
compute error" log — no indication of which module/how many trades were
lost, or that it's a wiring bug rather than a transient runtime condition.

This test locks in the fix: per-trade isolation for MissingSimTimeError
specifically (the batch keeps processing), plus a specific ERROR log
naming it as a wiring bug with a dropped-trade count. Any OTHER exception
type must still propagate unchanged (this fix must not swallow anything
else).
"""
from __future__ import annotations

import logging

import pytest

from backend.utils.indicator_scheduler import IndicatorScheduler


class MissingSimTimeError(ValueError):
    """Local stand-in mirroring the real (duplicated-per-module) Legacy
    exception — the scheduler duck-types by class NAME, so this must be
    named exactly `MissingSimTimeError` to be recognized."""


class _RaisingOnFirstTradeModule:
    """Raises MissingSimTimeError on trade #0 only, processes the rest."""

    def __init__(self, exc_cls: type[BaseException] = MissingSimTimeError) -> None:
        self.processed: list[dict] = []
        self._exc_cls = exc_cls
        self._call_count = 0

    def process_trade_sync(self, trade: dict) -> None:
        self._call_count += 1
        if self._call_count == 1:
            raise self._exc_cls("no sim-time yet — wiring bug")
        self.processed.append(trade)


def _trades(n: int) -> list[dict]:
    return [
        {"price": 100.0 + i, "quantity": 1.0, "timestamp": 1_700_000_000_000 + i, "is_buyer_maker": False}
        for i in range(n)
    ]


def test_missing_sim_time_error_drops_only_the_offending_trade() -> None:
    """The rest of the batch must still be processed after a mid-cycle raise."""
    module = _RaisingOnFirstTradeModule()
    scheduler = IndicatorScheduler(interval_s=2.0, general_module=module)
    scheduler.push_trades(_trades(5))

    # Must NOT raise — per-trade isolation catches MissingSimTimeError.
    scheduler._compute_cycle_sync()

    assert len(module.processed) == 4, (
        f"expected 4 of 5 trades processed (trade #0 dropped by "
        f"MissingSimTimeError, isolation must NOT drop the rest of the "
        f"batch) — got {len(module.processed)}"
    )


def test_missing_sim_time_error_logs_wiring_bug_with_dropped_count() -> None:
    # backend.utils.logger.get_logger() sets propagate=False on this
    # logger, so caplog's root-logger handler never sees its records —
    # attach a capturing handler directly to it instead.
    target_logger = logging.getLogger("backend.utils.indicator_scheduler")
    records: list[logging.LogRecord] = []

    class _CaptureHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    handler = _CaptureHandler()
    target_logger.addHandler(handler)
    try:
        module = _RaisingOnFirstTradeModule()
        scheduler = IndicatorScheduler(interval_s=2.0, general_module=module)
        scheduler.push_trades(_trades(3))

        scheduler._compute_cycle_sync()
    finally:
        target_logger.removeHandler(handler)

    wiring_bug_records = [r for r in records if "WIRING-BUG" in r.getMessage()]
    assert wiring_bug_records, (
        f"expected a rate-limited ERROR log naming the wiring bug — got "
        f"records: {[r.getMessage() for r in records]!r}"
    )
    assert wiring_bug_records[-1].levelno == logging.ERROR
    assert " 1 " in wiring_bug_records[-1].getMessage(), (
        "log message must include the dropped-trade count (1 dropped here)"
    )


def test_other_exceptions_are_not_swallowed_by_the_missing_sim_time_guard() -> None:
    """A non-MissingSimTimeError exception must NOT be isolated per-trade —
    it must propagate exactly as before this fix (existing generic-exception
    contract at the _timer_loop level is untouched)."""

    class SomeOtherBug(RuntimeError):
        pass

    module = _RaisingOnFirstTradeModule(exc_cls=SomeOtherBug)
    scheduler = IndicatorScheduler(interval_s=2.0, general_module=module)
    scheduler.push_trades(_trades(3))

    with pytest.raises(SomeOtherBug):
        scheduler._compute_cycle_sync()


def test_missing_sim_time_log_is_rate_limited_across_cycles() -> None:
    """A second cycle immediately after the first must NOT re-log within
    the rate-limit window."""
    module = _RaisingOnFirstTradeModule()
    scheduler = IndicatorScheduler(interval_s=2.0, general_module=module)

    scheduler.push_trades(_trades(2))
    scheduler._compute_cycle_sync()
    first_log_ts = scheduler._missing_sim_time_last_log_ts
    assert first_log_ts > 0.0

    module2 = _RaisingOnFirstTradeModule()
    scheduler._general_module = module2
    scheduler.push_trades(_trades(2))
    scheduler._compute_cycle_sync()

    # Rate limit window (30s) has not elapsed — the log timestamp must not advance.
    assert scheduler._missing_sim_time_last_log_ts == first_log_ts, (
        "the rate-limit guard must prevent a second log within the window"
    )
