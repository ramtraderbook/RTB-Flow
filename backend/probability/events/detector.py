"""Study B event detection — no-look-ahead opening-context classification +
first-break trigger tracking (spec.md "Study B — Prior-Day Value Area",
"No-Look-Ahead Feature Freeze").

Pure stdlib — snapshots are dict-shaped ``(timestamp_ms, values)`` pairs
mirroring ``backend_nautilus/backtest/cache.py::RegistrySnapshot``, WITHOUT
importing ``nautilus_trader`` (design.md §3). This module has NO cache I/O
of its own — that lives in ``features/volume_profile.py``; it only operates
on snapshot lists handed to it by ``runner.py``.

Opening-context classification (Phase 1 design decision, documented here
since spec.md names the four labels without pinning exact boundaries):
prior-day VAH/VAL split the axis into the familiar three "beyond value"
regions (``ABOVE_PRIOR_VAH`` / ``BELOW_PRIOR_VAL`` / inside-VA); WITHIN the
value area, the inner half around VPOC (the auction's point of control) is
``INSIDE_PRIOR_VA`` ("balanced", core value) and the outer bands near the VA
edges are ``INSIDE_PRIOR_RANGE`` ("in range but off-center", spec.md's
fourth label) — a genuinely useful distinction (open dead-center at VPOC
behaves differently than open near a VA edge) that only needs
vah/val/vpoc, matching "prior-day VP = LAST 5m snapshot of D-1" (no extra
day-range aggregation required).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from backend.probability.calendar import (
    CalendarConfig,
    date_str_to_day_start_ms,
    ib_window_ms,
    overnight_window_ms,
)
from backend.probability.events.specs_phase1 import (
    OPENING_CONTEXT_ABOVE_PRIOR_VAH,
    OPENING_CONTEXT_BELOW_PRIOR_VAL,
    OPENING_CONTEXT_INSIDE_PRIOR_RANGE,
    OPENING_CONTEXT_INSIDE_PRIOR_VA,
    OPENING_VS_ON_ABOVE_ONH,
    OPENING_VS_ON_BELOW_ONL,
    OPENING_VS_ON_INSIDE_RANGE,
)
# Re-exported (not re-defined) — Batch 5 split these into their own module so
# `features/session_structure.py` can share them without a circular import
# (see `snapshot_utils.py` docstring). Existing callers doing
# `from backend.probability.events.detector import Snapshot,
# read_snapshot_high_low` keep working unchanged.
from backend.probability.snapshot_utils import (
    Snapshot,
    read_snapshot_close,
    read_snapshot_high_low,
    read_snapshot_open,
)

# Fraction of the VA half-width around VPOC still counted "core value"
# (INSIDE_PRIOR_VA) vs the outer edge band (INSIDE_PRIOR_RANGE).
_CORE_VALUE_FRACTION = 0.5

# JD Round 1 FIX 4 — boundary-proximity honesty: one 5m bar of tolerance
# between the earliest snapshot actually used as a day's "open" and the
# true UTC day-start boundary. A bigger gap means a cache gap at the
# boundary — the day is honestly skipped (INSUFFICIENT_DATA), never
# fabricated by treating a mid-day bar as if it were the open.
_BOUNDARY_TOLERANCE_MS = 5 * 60_000


def _day_start_ms_or_none(date_str: str) -> int | None:
    """Best-effort `YYYY-MM-DD` -> UTC day-start ms. Returns `None` (never
    raises) for a non-date `date_str` — production callers (`runner.py`)
    always pass a real date; synthetic test labels (e.g. `"day-11"`) simply
    skip the boundary check rather than false-rejecting on an unparseable
    label."""
    try:
        return date_str_to_day_start_ms(date_str)
    except (ValueError, TypeError):
        return None


def _open_boundary_ok(open_ts_ms: int, date_str: str) -> bool:
    """True when `open_ts_ms` (the earliest d_snapshot used as the day's
    "open") is within `_BOUNDARY_TOLERANCE_MS` of `date_str`'s true UTC
    day-start boundary."""
    day_start_ms = _day_start_ms_or_none(date_str)
    if day_start_ms is None:
        return True
    return abs(open_ts_ms - day_start_ms) <= _BOUNDARY_TOLERANCE_MS


def freeze_features_at(*, event_ts_ms: int, snapshots: list[Snapshot]) -> dict[str, Any]:
    """Resolve the feature values frozen AT ``event_ts_ms``: the LAST
    snapshot with ``ts <= event_ts_ms``.

    Requirement "No-Look-Ahead Feature Freeze" (spec.md): raises
    ``ValueError`` if ANY passed snapshot is timestamped strictly AFTER
    ``event_ts_ms`` — a caller handing this function future data is a
    look-ahead bug, and this function fails loud rather than silently
    filtering it out (defense in depth on top of callers only ever
    assembling "known so far" snapshot lists in the first place).
    """
    for ts, _ in snapshots:
        if ts > event_ts_ms:
            raise ValueError(
                f"freeze_features_at: snapshot ts={ts} is AFTER "
                f"event_ts_ms={event_ts_ms} — look-ahead violation "
                "(spec.md 'No-Look-Ahead Feature Freeze')."
            )
    if not snapshots:
        return {}
    _, last_values = max(snapshots, key=lambda pair: pair[0])
    return dict(last_values)


def resolve_prior_day_vp(
    *,
    event_ts_ms: int,
    d_minus_1_snapshots: list[Snapshot],
    d_snapshots: list[Snapshot],
) -> dict[str, Any]:
    """Resolve prior-day VAH/VAL/VPOC = D-1's LAST finalized snapshot with
    ``ts <= event_ts_ms``.

    ``d_snapshots`` (today's in-progress profile) is accepted but
    INTENTIONALLY IGNORED — never used to resolve prior-day VP, proving D's
    forming profile never leaks into the D-1 lookup (spec.md "Prior-day VP
    uses only finalized D-1 data").
    """
    del d_snapshots  # never used — see docstring
    if not d_minus_1_snapshots:
        return {}
    eligible = [(ts, values) for ts, values in d_minus_1_snapshots if ts <= event_ts_ms]
    if not eligible:
        return {}
    _, last_values = max(eligible, key=lambda pair: pair[0])
    return dict(last_values)


def classify_opening_context(
    open_price: float,
    *,
    prior_vah: float,
    prior_val: float,
    prior_vpoc: float,
) -> str:
    """Classify ``open_price`` vs D-1's finalized Value Area into one of
    the four Study B opening contexts (see module docstring for the
    boundary design decision)."""
    if prior_vah <= prior_val:
        raise ValueError(
            f"classify_opening_context: prior_vah={prior_vah} must be > "
            f"prior_val={prior_val}"
        )
    if open_price > prior_vah:
        return OPENING_CONTEXT_ABOVE_PRIOR_VAH
    if open_price < prior_val:
        return OPENING_CONTEXT_BELOW_PRIOR_VAL

    va_half_width = (prior_vah - prior_val) / 2.0
    core_radius = _CORE_VALUE_FRACTION * va_half_width
    if abs(open_price - prior_vpoc) <= core_radius:
        return OPENING_CONTEXT_INSIDE_PRIOR_VA
    return OPENING_CONTEXT_INSIDE_PRIOR_RANGE


@dataclass(frozen=True)
class DayEvent:
    """One Study B event: the UTC-day open classified against D-1's
    finalized Value Area, plus the first-touch timestamps of prior VAH/VAL
    AFTER open (spec.md "Study B — Prior-Day Value Area")."""

    date: str
    open_ts_ms: int
    open_price: float
    opening_context: str
    prior_vah: float
    prior_val: float
    prior_vpoc: float
    break_vah_ts_ms: int | None
    break_val_ts_ms: int | None


def detect_day_event(
    *,
    date: str,
    d_minus_1_snapshots: list[Snapshot],
    d_snapshots: list[Snapshot],
) -> DayEvent | None:
    """Detect one Study B event for UTC-day ``date``, given D-1's and D's
    finalized 5m snapshots.

    Returns ``None`` when there is not enough data (missing/degenerate
    prior VP, or no D snapshots) — callers mark the day
    ``INSUFFICIENT_DATA``, never fabricate an event.
    """
    if not d_snapshots:
        return None

    open_ts_ms, open_values = min(d_snapshots, key=lambda pair: pair[0])
    if not _open_boundary_ok(open_ts_ms, date):
        return None  # cache gap at the UTC day boundary — never fabricate "open"
    open_price = read_snapshot_open(open_values)
    if open_price is None:
        return None

    prior_vp = resolve_prior_day_vp(
        event_ts_ms=open_ts_ms,
        d_minus_1_snapshots=d_minus_1_snapshots,
        d_snapshots=d_snapshots,
    )
    prior_vah = prior_vp.get("vah_1D")
    prior_val = prior_vp.get("val_1D")
    prior_vpoc = prior_vp.get("vpoc_1D")
    if prior_vah is None or prior_val is None or prior_vpoc is None:
        return None
    try:
        prior_vah = float(prior_vah)
        prior_val = float(prior_val)
        prior_vpoc = float(prior_vpoc)
    except (TypeError, ValueError):
        return None
    if prior_vah <= prior_val:
        return None

    opening_context = classify_opening_context(
        open_price, prior_vah=prior_vah, prior_val=prior_val, prior_vpoc=prior_vpoc
    )

    break_vah_ts, break_val_ts = _first_breaks(
        d_snapshots, after_ts_ms=open_ts_ms, prior_vah=prior_vah, prior_val=prior_val
    )

    return DayEvent(
        date=date,
        open_ts_ms=open_ts_ms,
        open_price=open_price,
        opening_context=opening_context,
        prior_vah=prior_vah,
        prior_val=prior_val,
        prior_vpoc=prior_vpoc,
        break_vah_ts_ms=break_vah_ts,
        break_val_ts_ms=break_val_ts,
    )


def _first_breaks(
    d_snapshots: list[Snapshot],
    *,
    after_ts_ms: int,
    prior_vah: float,
    prior_val: float,
) -> tuple[int | None, int | None]:
    """First timestamp (>= ``after_ts_ms``) at which D's bar high/low
    touches prior VAH/VAL, walked in chronological (stable-sorted) order —
    "first break of prior VAH/VAL after open" (spec.md)."""
    break_vah_ts: int | None = None
    break_val_ts: int | None = None
    for ts, values in sorted(d_snapshots, key=lambda pair: pair[0]):
        if ts < after_ts_ms:
            continue
        high, low = read_snapshot_high_low(values)
        if break_vah_ts is None and high is not None and high >= prior_vah:
            break_vah_ts = ts
        if break_val_ts is None and low is not None and low <= prior_val:
            break_val_ts = ts
        if break_vah_ts is not None and break_val_ts is not None:
            break
    return break_vah_ts, break_val_ts


def _first_touch_of_level(
    d_snapshots: list[Snapshot], *, after_ts_ms: int, level: float, direction: int
) -> int | None:
    """First timestamp (>= ``after_ts_ms``, stable chronological order) at
    which a bar touches ``level``: ``direction > 0`` -> bar HIGH >= level
    (touch from below); ``direction < 0`` -> bar LOW <= level (touch from
    above). Shared by Study C (IB extension targets) and Study D (gap/
    half-gap touches)."""
    for ts, values in sorted(d_snapshots, key=lambda pair: pair[0]):
        if ts < after_ts_ms:
            continue
        high, low = read_snapshot_high_low(values)
        if direction > 0 and high is not None and high >= level:
            return ts
        if direction < 0 and low is not None and low <= level:
            return ts
    return None


# ── Study A — Overnight range (ONH/ONL) ─────────────────────────────────

def classify_open_vs_overnight_range(open_price: float, *, onh: float, onl: float) -> str:
    """Classify ``open_price`` vs D-1's overnight-window high/low into one
    of the three Study A opening contexts (spec.md 'Secondary Study Pack
    (A, C, D, E)' — Study A)."""
    if onh <= onl:
        raise ValueError(
            f"classify_open_vs_overnight_range: onh={onh} must be > onl={onl}"
        )
    if open_price > onh:
        return OPENING_VS_ON_ABOVE_ONH
    if open_price < onl:
        return OPENING_VS_ON_BELOW_ONL
    return OPENING_VS_ON_INSIDE_RANGE


@dataclass(frozen=True)
class OvernightEvent:
    """One Study A event: the UTC-day open classified against D-1's
    overnight-window (config-driven, default last 8h of D-1) high/low, plus
    the first-touch timestamps of ONH/ONL AFTER open."""

    date: str
    day_start_ms: int
    open_ts_ms: int
    open_price: float
    onh: float
    onl: float
    opening_vs_on: str
    break_onh_ts_ms: int | None
    break_onl_ts_ms: int | None


def detect_overnight_event(
    *,
    date: str,
    day_start_ms: int,
    d_minus_1_snapshots: list[Snapshot],
    d_snapshots: list[Snapshot],
    config: CalendarConfig | None = None,
) -> OvernightEvent | None:
    """Detect one Study A event. Returns ``None`` on insufficient/degenerate
    data (no overnight coverage, no D snapshots, ``onh <= onl``) — callers
    mark the day ``INSUFFICIENT_DATA``, never fabricate an event."""
    from backend.probability.features.session_structure import overnight_high_low

    if not d_snapshots:
        return None

    onh, onl = overnight_high_low(d_minus_1_snapshots, day_start_ms, config)
    if onh is None or onl is None or onh <= onl:
        return None

    open_ts_ms, open_values = min(d_snapshots, key=lambda pair: pair[0])
    if abs(open_ts_ms - day_start_ms) > _BOUNDARY_TOLERANCE_MS:
        return None  # cache gap at the UTC day boundary — never fabricate "open"
    open_price = read_snapshot_open(open_values)
    if open_price is None:
        return None

    opening_vs_on = classify_open_vs_overnight_range(open_price, onh=onh, onl=onl)
    break_onh_ts, break_onl_ts = _first_breaks(
        d_snapshots, after_ts_ms=open_ts_ms, prior_vah=onh, prior_val=onl
    )

    return OvernightEvent(
        date=date,
        day_start_ms=day_start_ms,
        open_ts_ms=open_ts_ms,
        open_price=open_price,
        onh=onh,
        onl=onl,
        opening_vs_on=opening_vs_on,
        break_onh_ts_ms=break_onh_ts,
        break_onl_ts_ms=break_onl_ts,
    )


# ── Study C — Initial Balance (IB) extension ────────────────────────────

@dataclass(frozen=True)
class InitialBalanceEvent:
    """One Study C event: D's own Initial Balance (config-driven, default
    first 60m of the UTC day) high/low, plus the first-touch timestamps of
    an IB-high/IB-low break AFTER the IB window closes (spec.md 'Secondary
    Study Pack' — Study C, 'Calendar override changes windows')."""

    date: str
    ib_start_ms: int
    ib_end_ms: int
    ib_high: float
    ib_low: float
    ib_range: float
    break_up_ts_ms: int | None
    break_down_ts_ms: int | None


def detect_initial_balance_event(
    *,
    date: str,
    day_start_ms: int,
    d_snapshots: list[Snapshot],
    config: CalendarConfig | None = None,
) -> InitialBalanceEvent | None:
    """Detect one Study C event. Returns ``None`` on insufficient/degenerate
    IB coverage (``ib_high <= ib_low``) — never fabricates."""
    from backend.probability.features.session_structure import initial_balance_high_low

    if not d_snapshots:
        return None

    ib_start_ms, ib_end_ms = ib_window_ms(day_start_ms, config)
    ib_high, ib_low = initial_balance_high_low(d_snapshots, day_start_ms, config)
    if ib_high is None or ib_low is None or ib_high <= ib_low:
        return None

    ib_range = ib_high - ib_low
    break_up_ts, break_down_ts = _first_breaks(
        d_snapshots, after_ts_ms=ib_end_ms, prior_vah=ib_high, prior_val=ib_low
    )

    return InitialBalanceEvent(
        date=date,
        ib_start_ms=ib_start_ms,
        ib_end_ms=ib_end_ms,
        ib_high=ib_high,
        ib_low=ib_low,
        ib_range=ib_range,
        break_up_ts_ms=break_up_ts,
        break_down_ts_ms=break_down_ts,
    )


# ── Study D — Gap / half-gap ─────────────────────────────────────────────

@dataclass(frozen=True)
class GapEvent:
    """One Study D event: today's open vs D-1's finalized close (spec.md
    'Secondary Study Pack' — Study D). Only produced when a real gap exists
    (``opening_type in {"GAP_UP", "GAP_DOWN"}``) — a ``"NO_GAP"`` day has
    nothing to study and is honestly skipped by the caller, not fabricated
    into a trivial always-true/always-false cell."""

    date: str
    open_ts_ms: int
    open_price: float
    prior_close: float
    gap: float
    gap_price: float
    half_gap_price: float
    opening_type: str
    touch_gap_ts_ms: int | None
    touch_half_gap_ts_ms: int | None


def detect_gap_event(
    *,
    date: str,
    d_minus_1_snapshots: list[Snapshot],
    d_snapshots: list[Snapshot],
    config: CalendarConfig | None = None,
) -> GapEvent | None:
    """Detect one Study D event. Returns ``None`` when there is no gap
    (``opening_type in {None, "NO_GAP"}``) or insufficient data."""
    from backend.probability.features.session_structure import prior_session_close, session_gap

    if not d_snapshots:
        return None

    open_ts_ms, open_values = min(d_snapshots, key=lambda pair: pair[0])
    if not _open_boundary_ok(open_ts_ms, date):
        return None  # cache gap at the UTC day boundary — never fabricate "open"
    open_price = read_snapshot_open(open_values)
    if open_price is None:
        return None

    prior_close = prior_session_close(
        d_minus_1_snapshots, day_end_ms=_day_start_ms_or_none(date)
    )
    gap_info = session_gap(prior_close=prior_close, today_open=open_price, config=config)
    opening_type = gap_info["opening_type"]
    if opening_type is None or opening_type == "NO_GAP":
        return None

    gap_price = gap_info["gap_price"]
    half_gap_price = gap_info["half_gap_price"]

    # Gap UP -> "touch" means price comes back DOWN to fill it; GAP DOWN ->
    # price must come back UP.
    direction = -1 if opening_type == "GAP_UP" else 1
    touch_gap_ts = _first_touch_of_level(
        d_snapshots, after_ts_ms=open_ts_ms, level=gap_price, direction=direction
    )
    touch_half_gap_ts = _first_touch_of_level(
        d_snapshots, after_ts_ms=open_ts_ms, level=half_gap_price, direction=direction
    )

    return GapEvent(
        date=date,
        open_ts_ms=open_ts_ms,
        open_price=open_price,
        prior_close=prior_close,
        gap=gap_info["gap"],
        gap_price=gap_price,
        half_gap_price=half_gap_price,
        opening_type=opening_type,
        touch_gap_ts_ms=touch_gap_ts,
        touch_half_gap_ts_ms=touch_half_gap_ts,
    )


# JD Round 2 FIX R2-1 (CRITICAL, owner-corroborated) — "no event" vs
# "missing data": `detect_gap_event` collapses BOTH "insufficient/degenerate
# data" AND "a NO_GAP day (complete data, the gap epsilon simply didn't
# fire — a NORMAL, frequent outcome on a 24/7 market)" into the same `None`
# return. The old caller (`runner._mine_study_d`) folded every `None` into
# `skipped_days`, which fed the `_coverage_ok` DEGRADED gate — with the 5bps
# gap epsilon (JD Round 1 FIX 4), almost every day is NO_GAP, so Study D's
# cells were downgraded to DEGRADED even over a COMPLETE klines range, and
# `global_notes` falsely reported those days "skipped (INSUFFICIENT_DATA
# coverage)". This classifier mirrors `detect_gap_event`'s OWN checks (never
# called when an event WAS produced) so the caller can tell the two apart
# without duplicating the touch/label logic.
_REASON_MISSING_DATA = "missing_data"
_REASON_NO_EVENT = "no_event"


def classify_gap_skip_reason(
    *,
    date: str,
    d_minus_1_snapshots: list[Snapshot],
    d_snapshots: list[Snapshot],
    config: CalendarConfig | None = None,
) -> str:
    """Classify WHY `detect_gap_event` returned ``None`` for ``date``:
    ``"missing_data"`` (genuinely insufficient/degenerate coverage — a
    boundary gap, no resolvable open/prior-close) or ``"no_event"`` (data is
    COMPLETE, the gap epsilon simply didn't fire — ``NO_GAP``). Callers
    (``runner.py``) fold ONLY ``"missing_data"`` into the DEGRADED-gate
    tally; ``"no_event"`` days are excluded from the event population
    silently, never mistaken for data absence."""
    if not d_snapshots:
        return _REASON_MISSING_DATA

    open_ts_ms, open_values = min(d_snapshots, key=lambda pair: pair[0])
    if not _open_boundary_ok(open_ts_ms, date):
        return _REASON_MISSING_DATA
    open_price = read_snapshot_open(open_values)
    if open_price is None:
        return _REASON_MISSING_DATA

    from backend.probability.features.session_structure import prior_session_close, session_gap

    prior_close = prior_session_close(
        d_minus_1_snapshots, day_end_ms=_day_start_ms_or_none(date)
    )
    gap_info = session_gap(prior_close=prior_close, today_open=open_price, config=config)
    if gap_info["opening_type"] is None:
        return _REASON_MISSING_DATA
    # opening_type == "NO_GAP": complete data, the epsilon filter simply
    # didn't fire — a legitimate, normal, non-event day.
    return _REASON_NO_EVENT
