"""UTC absolute-minute/time helpers matching the combo study conventions."""
from __future__ import annotations

from datetime import date, datetime, timezone
import math

EPOCH = date(1970, 1, 1)
EPOCH_ORD = EPOCH.toordinal()
MINUTES = 1440
MS_MINUTE = 60_000
MS_HOUR = 3_600_000
MS_DAY = 86_400_000


def abs_minutes_to_ms(abs_minutes: int) -> int:
    return (int(abs_minutes) - EPOCH_ORD * MINUTES) * MS_MINUTE


def ms_to_abs_minutes(ms: int) -> int:
    return int(ms) // MS_MINUTE + EPOCH_ORD * MINUTES


def abs_min(day: date, hour: int = 0, minute: int = 0) -> int:
    return day.toordinal() * MINUTES + hour * 60 + minute


def abs_to_date(abs_minutes: int) -> date:
    return date.fromordinal(int(abs_minutes) // MINUTES)


def abs_to_iso(abs_minutes: int) -> str:
    seconds = (int(abs_minutes) - EPOCH_ORD * MINUTES) * 60
    return datetime.fromtimestamp(seconds, tz=timezone.utc).strftime(
        '%Y-%m-%dT%H:%M:%SZ')


def ms_to_iso(ms: int) -> str:
    return datetime.fromtimestamp(int(ms) / 1000.0,
                                  tz=timezone.utc).strftime(
                                      '%Y-%m-%dT%H:%M:%SZ')


def iso_to_ms(value: str) -> int:
    return int(datetime.fromisoformat(
        str(value).replace('Z', '+00:00')).timestamp() * 1000)


def floor_4h_abs(abs_minutes: int) -> int:
    """Floor an absolute minute to the latest 00/04/08/12/16/20 UTC slot."""
    minutes = int(abs_minutes)
    return minutes - (minutes % 240)


def current_4h_slot(now_ms: int) -> int:
    abs_now = ms_to_abs_minutes(now_ms)
    return floor_4h_abs(abs_now)


__all__ = [
    'EPOCH', 'EPOCH_ORD', 'MINUTES', 'MS_MINUTE', 'MS_HOUR', 'MS_DAY',
    'abs_min', 'abs_minutes_to_ms', 'abs_to_date', 'abs_to_iso',
    'current_4h_slot', 'floor_4h_abs', 'iso_to_ms', 'ms_to_abs_minutes',
    'ms_to_iso',
]
