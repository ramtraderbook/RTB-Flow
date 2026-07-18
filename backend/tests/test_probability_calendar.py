"""UTC calendar day boundary + config-driven session windows.

Requirement "Session and Calendar Configuration" (spec.md), Decision H
(design.md): UTC day boundary via `now_ms // 86_400_000`; IB/overnight/gap
windows are config-driven, no hardcoded exchange session.
"""
from __future__ import annotations

import pytest

from backend.probability.calendar import (
    DAY_MS,
    CalendarConfig,
    gap_reference_day_start_ms,
    ib_window_ms,
    overnight_window_ms,
    prior_day_start_ms,
    utc_day_end_ms,
    utc_day_index,
    utc_day_start_ms,
)


def test_utc_day_boundary_uses_floor_division_by_day_ms() -> None:
    ts = 10 * DAY_MS + 12 * 60 * 60_000  # noon on day 10
    assert utc_day_index(ts) == 10
    assert utc_day_start_ms(ts) == 10 * DAY_MS
    assert utc_day_end_ms(ts) == 11 * DAY_MS


def test_default_calendar_ib_is_first_60_minutes() -> None:
    day_start = 5 * DAY_MS
    config = CalendarConfig()
    start, end = ib_window_ms(day_start, config)
    assert start == day_start
    assert end == day_start + 60 * 60_000


def test_ib_window_respects_override() -> None:
    """spec.md "Calendar override changes windows" — an IB=30m override MUST
    re-key the window (Study C uses this in Batch 5)."""
    day_start = 5 * DAY_MS
    config = CalendarConfig(ib_minutes=30)
    start, end = ib_window_ms(day_start, config)
    assert end - start == 30 * 60_000


def test_overnight_window_ends_exactly_at_day_start() -> None:
    day_start = 5 * DAY_MS
    config = CalendarConfig()
    start, end = overnight_window_ms(day_start, config)
    assert end == day_start
    assert start < end
    assert end - start == config.overnight_minutes * 60_000


def test_prior_day_start_is_exactly_one_day_before() -> None:
    day_start = 5 * DAY_MS
    assert prior_day_start_ms(day_start) == 4 * DAY_MS


def test_gap_reference_resolves_to_prior_day_by_default() -> None:
    day_start = 5 * DAY_MS
    assert gap_reference_day_start_ms(day_start) == 4 * DAY_MS


def test_gap_reference_rejects_unsupported_reference() -> None:
    day_start = 5 * DAY_MS
    config = CalendarConfig(gap_reference="prior_us_equities_close")
    with pytest.raises(ValueError):
        gap_reference_day_start_ms(day_start, config)


def test_calendar_config_rejects_non_positive_windows() -> None:
    with pytest.raises(ValueError):
        CalendarConfig(ib_minutes=0)
    with pytest.raises(ValueError):
        CalendarConfig(overnight_minutes=-1)
