"""Overnight (ON) / Initial Balance (IB) / gap window features — shared by
Studies A (overnight), C (initial balance), D (gap), E (volatility regime)
(design.md §3, spec.md "Session and Calendar Configuration").

Reads directly from the SAME already-loaded 5m snapshot lists
``runner.py``/``events/detector.py`` hand it — NO cache/nautilus I/O of its
own (that stays confined to ``features/volume_profile.py`` + ``runner.py``
per the Batch 5 scope note). Every window boundary comes from
``calendar.py`` (config-driven, no hardcoded exchange session) — this module
never re-derives a boundary independently.

Pure stdlib — MUST NEVER import ``nautilus_trader`` (design.md §3).
"""
from __future__ import annotations

from backend.probability.calendar import (
    CalendarConfig,
    ib_window_ms,
    overnight_window_ms,
)
from backend.probability.snapshot_utils import (
    Snapshot,
    read_snapshot_close,
    read_snapshot_high_low,
)

_BAR_MS = 5 * 60_000
_BOUNDARY_TOLERANCE_MS = _BAR_MS  # one 5m bar (JD Round 1 FIX 4 — boundary-proximity honesty)


def _bars_in_window(
    snapshots: list[Snapshot], *, start_ms: int, end_ms: int
) -> list[Snapshot]:
    """Snapshots with ``ts`` in ``(start_ms, end_ms]`` — no-look-ahead by
    construction: the caller decides the window, this never reaches beyond
    it.

    JD Round 1 FIX 4 (off-by-one): snapshots are CLOSE-stamped (``ts`` = the
    5m bar's CLOSE, not its open). The previous ``[start_ms, end_ms)``
    filter WRONGLY included the bar closing exactly AT ``start_ms`` (that
    bar covers the 5 minutes BEFORE the window even opens) and EXCLUDED the
    bar closing exactly AT ``end_ms`` (that bar covers the window's own
    LAST 5 minutes — its true final bar). ``(start_ms, end_ms]`` is the
    correct close-stamp convention: the first bar INSIDE the window is the
    one closing at ``start_ms + bar_ms``, and the window's last bar closes
    exactly at ``end_ms``."""
    return [(ts, values) for ts, values in snapshots if start_ms < ts <= end_ms]


def _high_low_in_window(
    snapshots: list[Snapshot], *, start_ms: int, end_ms: int
) -> tuple[float | None, float | None]:
    """Max high / min low across snapshots with ``ts`` in
    ``[start_ms, end_ms)``. Returns ``(None, None)`` when the window has no
    coverage — never fabricates."""
    bars = _bars_in_window(snapshots, start_ms=start_ms, end_ms=end_ms)
    highs: list[float] = []
    lows: list[float] = []
    for _, values in bars:
        high, low = read_snapshot_high_low(values)
        if high is not None:
            highs.append(high)
        if low is not None:
            lows.append(low)
    if not highs or not lows:
        return None, None
    return max(highs), min(lows)


def overnight_high_low(
    d_minus_1_snapshots: list[Snapshot],
    day_start_ms: int,
    config: CalendarConfig | None = None,
) -> tuple[float | None, float | None]:
    """ONH/ONL: high/low of D-1's overnight window — the config-driven tail
    of D-1 ending exactly at D's UTC day boundary (spec.md 'Session and
    Calendar Configuration', default last 8h)."""
    start_ms, end_ms = overnight_window_ms(day_start_ms, config)
    return _high_low_in_window(d_minus_1_snapshots, start_ms=start_ms, end_ms=end_ms)


def initial_balance_high_low(
    d_snapshots: list[Snapshot],
    day_start_ms: int,
    config: CalendarConfig | None = None,
) -> tuple[float | None, float | None]:
    """IB high/low: D's own first ``ib_minutes`` (default 60m) — spec.md
    'Calendar override changes windows' (e.g. Study C's IB=30m override)."""
    start_ms, end_ms = ib_window_ms(day_start_ms, config)
    return _high_low_in_window(d_snapshots, start_ms=start_ms, end_ms=end_ms)


def prior_session_close(
    d_minus_1_snapshots: list[Snapshot], *, day_end_ms: int | None = None
) -> float | None:
    """D-1's finalized close — the LAST snapshot's ``ohlcv_5m_close`` (gap
    reference, spec.md default ``prior_utc_close``).

    JD Round 1 FIX 4 (boundary-proximity honesty): when ``day_end_ms``
    (D-1's true day-end boundary = D's ``day_start_ms``) is given, the last
    available D-1 snapshot must be within one 5m bar of it. A larger gap
    means a cache gap ate the tail of D-1 — the snapshot found is NOT
    really D-1's finalized close, so this returns ``None`` (never a stale
    mid-day bar masquerading as "the close"; spec.md 'Honest Data-Absence
    Handling'). ``day_end_ms=None`` (default) skips the check, unchanged
    behavior for callers that don't have the boundary handy."""
    if not d_minus_1_snapshots:
        return None
    last_ts, values = max(d_minus_1_snapshots, key=lambda pair: pair[0])
    if day_end_ms is not None and (day_end_ms - last_ts) > _BOUNDARY_TOLERANCE_MS:
        return None
    return read_snapshot_close(values)


def session_gap(
    *,
    prior_close: float | None,
    today_open: float | None,
    config: CalendarConfig | None = None,
) -> dict[str, float | str | None]:
    """Gap/half-gap levels vs prior UTC-day close (spec.md 'Secondary Study
    Pack' — Study D).

    ``gap_price`` = ``prior_close`` itself (the level today's price must
    TOUCH to "fill" the gap); ``half_gap_price`` = the midpoint between
    ``prior_close`` and ``today_open``. ``opening_type`` is
    ``"GAP_UP"``/``"GAP_DOWN"``/``"NO_GAP"`` — ``None`` (never fabricated)
    when either input is missing.

    JD Round 1 FIX 4 (gap epsilon): a gap smaller than ``config.gap_min_bps``
    (default 5 bps) is classified ``"NO_GAP"`` — on a 24/7 market ANY
    nonzero open-vs-prev-close diff used to count as a "gap", which made
    Study D report a fake ~100% P(touch) edge (every tick-sized "gap" fills
    almost instantly). A genuine gap still classifies normally."""
    if prior_close is None or today_open is None:
        return {"gap": None, "gap_price": None, "half_gap_price": None, "opening_type": None}

    cfg = config or CalendarConfig()
    gap = today_open - prior_close
    half_gap_price = (prior_close + today_open) / 2.0
    gap_bps = abs(gap) / prior_close * 10_000.0 if prior_close else 0.0
    if gap_bps < cfg.gap_min_bps:
        opening_type = "NO_GAP"
    elif gap > 0:
        opening_type = "GAP_UP"
    else:
        opening_type = "GAP_DOWN"

    return {
        "gap": gap,
        "gap_price": prior_close,
        "half_gap_price": half_gap_price,
        "opening_type": opening_type,
    }


def session_avg_bar_range_bps(snapshots: list[Snapshot]) -> float | None:
    """Mean ``(high - low) / close * 10_000`` across ``snapshots`` — the
    "session-evolving realized volatility" measure Study E baselines
    (spec.md 'Study E filters A-D cells'). Caller scopes ``snapshots`` to
    exactly the session/window being measured (whole day, so-far, etc.);
    this function performs no time filtering of its own. ``None`` when no
    bar in ``snapshots`` has all three of high/low/close — never
    fabricates."""
    ranges: list[float] = []
    for _, values in snapshots:
        high, low = read_snapshot_high_low(values)
        close = read_snapshot_close(values)
        if high is None or low is None or not close:
            continue
        ranges.append((high - low) / close * 10_000.0)
    if not ranges:
        return None
    return sum(ranges) / len(ranges)
