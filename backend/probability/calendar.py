"""UTC calendar day boundary + config-driven session windows.

Requirement "Session and Calendar Configuration" (spec.md): the UTC calendar
day (00:00 UTC) is the default session boundary. Overnight window, Initial
Balance (IB, default first 60m), and gap reference (prior UTC-day close) are
config-driven and user-editable — no US-equities session hardcoded as
universal truth (design.md Decision H).

Pure stdlib — this module MUST NEVER import `nautilus_trader` (design.md §3).
All boundaries are computed from a passed-in `ts_ms`/`day_start_ms` — never
`time.time()`/`datetime.now()` (project fidelity rule: no wall-clock leaks
into anything that affects published output).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

DAY_MS = 86_400_000
_HOUR_MS = 60 * 60_000
_MINUTE_MS = 60_000

DEFAULT_IB_MINUTES = 60
DEFAULT_OVERNIGHT_MINUTES = 8 * 60  # last 8h of D-1, ending at the UTC day boundary
DEFAULT_GAP_REFERENCE = "prior_utc_close"
DEFAULT_GAP_MIN_BPS = 5.0
"""Minimum |open - prior_close| / prior_close, in bps, to count as a genuine
session gap (spec.md 'Secondary Study Pack' — Study D, JD Round 1 FIX 4).
BTCUSDT trades 24/7 — ANY nonzero open-vs-prev-close diff (even a tick)
used to classify as GAP_UP/GAP_DOWN, which on a continuously-traded market
means almost every day is a microstructure-noise-sized "gap", inflating
Study D's P(touch) toward a fake ~100% edge (every noise-sized gap fills
almost immediately). 5 bps (0.05%) is small relative to BTC's typical daily
range but well above tick-sized noise — genuine session gaps stay counted,
noise does not. Config-driven (never hardcoded truth) — override per book
build like every other `CalendarConfig` field."""


@dataclass(frozen=True)
class CalendarConfig:
    """Session/calendar windows — config-driven, no hardcoded exchange
    session (spec.md "Session and Calendar Configuration"). Every field has a
    locked product default and MAY be overridden per study/book build (e.g.
    Study C's IB=30m override, spec.md "Calendar override changes windows")."""

    ib_minutes: int = DEFAULT_IB_MINUTES
    overnight_minutes: int = DEFAULT_OVERNIGHT_MINUTES
    gap_reference: str = DEFAULT_GAP_REFERENCE
    gap_min_bps: float = DEFAULT_GAP_MIN_BPS

    def __post_init__(self) -> None:
        if self.ib_minutes <= 0:
            raise ValueError(f"CalendarConfig.ib_minutes must be > 0, got {self.ib_minutes}")
        if self.overnight_minutes <= 0:
            raise ValueError(
                f"CalendarConfig.overnight_minutes must be > 0, got {self.overnight_minutes}"
            )
        if self.gap_min_bps < 0:
            raise ValueError(f"CalendarConfig.gap_min_bps must be >= 0, got {self.gap_min_bps}")

    def to_dict(self) -> dict[str, object]:
        return {
            "ib_minutes": self.ib_minutes,
            "overnight_minutes": self.overnight_minutes,
            "gap_reference": self.gap_reference,
            "gap_min_bps": self.gap_min_bps,
        }


def utc_day_index(ts_ms: int) -> int:
    """UTC calendar day index — floor division by `DAY_MS` (locked default,
    design.md Decision H). Deterministic, no timezone/DST ambiguity."""
    return ts_ms // DAY_MS


def utc_day_start_ms(ts_ms: int) -> int:
    """Start-of-day (00:00 UTC) timestamp containing `ts_ms`."""
    return utc_day_index(ts_ms) * DAY_MS


def utc_day_end_ms(ts_ms: int) -> int:
    """Exclusive end-of-day boundary — start of the NEXT UTC day."""
    return utc_day_start_ms(ts_ms) + DAY_MS


def date_str_to_day_start_ms(date_str: str) -> int:
    """Parse a `YYYY-MM-DD` string into its UTC day-start ms — the inverse
    of formatting `utc_day_start_ms(...)` back to a calendar date. Used by
    the runner/CLI (`runner.py`) to convert `--from`/`--to` date strings
    into the ts_ms this module's other helpers operate on."""
    dt = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def prior_day_start_ms(day_start_ms: int) -> int:
    """Start-of-day for D-1, given D's `day_start_ms`. Caller MUST pass an
    already-aligned day start (use `utc_day_start_ms` first) — this function
    does not re-align, keeping the D/D-1 relationship an exact one-day
    subtraction (no accidental half-day drift)."""
    return day_start_ms - DAY_MS


def ib_window_ms(day_start_ms: int, config: CalendarConfig | None = None) -> tuple[int, int]:
    """Initial Balance window: `[day_start, day_start + ib_minutes)`."""
    cfg = config or CalendarConfig()
    return day_start_ms, day_start_ms + cfg.ib_minutes * _MINUTE_MS


def overnight_window_ms(day_start_ms: int, config: CalendarConfig | None = None) -> tuple[int, int]:
    """Overnight window: the `overnight_minutes` immediately BEFORE
    `day_start_ms` (i.e. the tail of D-1, ending exactly at D's boundary)."""
    cfg = config or CalendarConfig()
    end = day_start_ms
    start = day_start_ms - cfg.overnight_minutes * _MINUTE_MS
    return start, end


def gap_reference_day_start_ms(day_start_ms: int, config: CalendarConfig | None = None) -> int:
    """Day-start of the session whose close is the gap reference price. Only
    `"prior_utc_close"` is implemented in Phase 1 (locked default); any other
    `gap_reference` value fails loud rather than silently resolving to the
    wrong session (never guess a reference price)."""
    cfg = config or CalendarConfig()
    if cfg.gap_reference != DEFAULT_GAP_REFERENCE:
        raise ValueError(
            f"gap_reference_day_start_ms: unsupported gap_reference={cfg.gap_reference!r} "
            f"(Phase 1 only implements {DEFAULT_GAP_REFERENCE!r})"
        )
    return prior_day_start_ms(day_start_ms)
