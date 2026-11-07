"""Validated, close-stamped daily evidence for opt-in session VA studies."""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

from backend.probability.calendar import date_str_to_day_start_ms
from backend.probability.events.detector import (
    Snapshot, read_snapshot_close, read_snapshot_high_low, read_snapshot_open,
    resolve_prior_day_vp,
)

BAR_MS = 300_000
DAY_MS = 86_400_000


def _price(value: object) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if isfinite(number) and number > 0 else None


def classify_open_zone(open_price: float, *, val: float, vpoc: float, vah: float) -> str:
    """Nearest prior-VA anchor; ties belong to VPOC, outside stays outside."""
    opening, val, vpoc, vah = map(_price, (open_price, val, vpoc, vah))
    if None in (opening, val, vpoc, vah) or not val < vpoc < vah:
        raise ValueError('prices must be finite, positive and VAL < VPOC < VAH')
    if opening < val:
        return 'below'
    if opening > vah:
        return 'above'
    if opening < val + (vpoc - val) / 2:
        return 'val'
    if opening > vpoc + (vah - vpoc) / 2:
        return 'vah'
    return 'vpoc'


@dataclass(frozen=True)
class DailyEvidence:
    date: str
    open_price: float
    val: float
    vpoc: float
    vah: float
    zone: str
    first_extreme: str
    # These are bar close stamps, never claimed as exact touch times.
    snapshots: tuple[Snapshot, ...]


def daily_evidence(*, date: str, prior_snapshots: list[Snapshot],
                   snapshots: list[Snapshot]) -> DailyEvidence | None:
    """Build a day or return None for unavailable opening/prior context.

    Missing bars before a touch make order unknown. A no-touch outcome needs
    every five-minute bar through UTC close and a real final close.
    """
    try:
        start = date_str_to_day_start_ms(date)
    except (TypeError, ValueError):
        return None
    day = sorted((ts, values) for ts, values in snapshots if start < ts <= start + DAY_MS)
    if not day or day[0][0] != start + BAR_MS:
        return None
    # read_snapshot_open intentionally falls back to close; require a real open.
    if _price(day[0][1].get('ohlcv_5m_open')) is None:
        return None
    opening = _price(read_snapshot_open(day[0][1]))
    prior = [(ts, values) for ts, values in prior_snapshots if start - DAY_MS < ts <= start]
    vp = resolve_prior_day_vp(event_ts_ms=start, d_minus_1_snapshots=prior, d_snapshots=[])
    val, vpoc, vah = (_price(vp.get(key)) for key in ('val_1D', 'vpoc_1D', 'vah_1D'))
    if None in (opening, val, vpoc, vah) or not val < vpoc < vah:
        return None
    zone = classify_open_zone(opening, val=val, vpoc=vpoc, vah=vah)
    first = 'missing'
    expected = start + BAR_MS
    for ts, values in day:
        if ts != expected:
            break
        high, low = read_snapshot_high_low(values)
        high, low = _price(high), _price(low)
        if high is None or low is None or high < low:
            break
        up, down = high >= vah, low <= val
        if up or down:
            first = 'ambiguous' if up and down else ('vah' if up else 'val')
            break
        expected += BAR_MS
    else:
        if expected == start + DAY_MS + BAR_MS and _price(read_snapshot_close(day[-1][1])) is not None:
            first = 'none'
    return DailyEvidence(date, opening, val, vpoc, vah, zone, first, tuple(day))
