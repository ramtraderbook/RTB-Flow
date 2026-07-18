"""Conditional (sequential) outcome resolution — the reference author's
"dynamic/sequential probability" layer: cells keyed by a realized intraday
PRECONDITION (e.g. "P(also touch ONH) once ONL is touched"), computed on top
of Study A/B/C's EXISTING event dataclasses.

No new detector fields are needed for the two-extreme-race studies (A, B):
`OvernightEvent.break_onh_ts_ms`/`break_onl_ts_ms` and
`DayEvent.break_vah_ts_ms`/`break_val_ts_ms` already record "first bar ts
(>= open) at which the level was touched" (``events/detector.py``'s
``_first_breaks``). If extreme X's first-touch ts is strictly earlier than
extreme Y's, that ordering ALREADY tells us X fired first — and Y's own
first-touch ts (when present) is, by construction, guaranteed to be AFTER
X's, so "the outcome measured strictly after the precondition ts" holds for
free, no extra look-ahead risk. Study C's IB extension already reduces to a
single `direction` ("up"/"down"/`None`) plus direction-gated extension
flags (``outcomes/labels.py::label_initial_balance_event``) — the
precondition there is read directly off `direction`, no new resolver
needed (see ``runner.py``'s Study C wiring).

Same-bar ties (both extremes resolve in the identical bar) are honestly
EXCLUDED — neither precondition fires — mirroring the established
tie-handling convention already used throughout this package
(`outcomes/labels.py`'s `_walks_end_to_end` / `label_overnight_event` /
`label_initial_balance_event`: an ambiguous same-bar ordering is never
guessed).

Pure stdlib — MUST NEVER import ``nautilus_trader`` (design.md §3, same
isolation boundary as every other module under `backend/probability/`).
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ConditionalTouch:
    """One resolved conditional-cell contribution for a single day: the
    precondition that fired, the outcome it's paired with, whether that
    outcome occurred, and (when it did) how many minutes after the
    precondition's own first-touch ts it took."""

    precondition: str
    outcome_key: str
    success: bool
    time_to_touch_min: float | None


def resolve_two_extreme_conditional(
    *,
    ts_a: int | None,
    ts_b: int | None,
    precondition_a_first: str,
    precondition_b_first: str,
    outcome_touch_b: str,
    outcome_touch_a: str,
) -> ConditionalTouch | None:
    """Resolve which of two "racing" extremes (A, B) was touched FIRST
    today, and whether the OTHER one was subsequently touched too — the
    shared shape behind Study A's ONL-first->touch-ONH (and vice versa) and
    Study B's VAL-first->break-VAH (and vice versa).

    ``ts_a``/``ts_b`` are the two extremes' own first-touch timestamps
    (``None`` when never touched). Returns ``None`` (no precondition fired
    this day — a `no_event_day` for the conditional cell, NEVER
    `missing_data`) when NEITHER extreme was touched, or when both resolved
    on the exact same bar (ambiguous tie, honestly unresolved).
    """
    if ts_a is None and ts_b is None:
        return None
    if ts_a is not None and ts_b is not None and ts_a == ts_b:
        return None

    if ts_a is not None and (ts_b is None or ts_a < ts_b):
        # A fired first (possibly the only one to fire).
        touched_b = ts_b is not None
        ttt = (ts_b - ts_a) / 60_000.0 if touched_b else None
        return ConditionalTouch(
            precondition=precondition_a_first,
            outcome_key=outcome_touch_b,
            success=touched_b,
            time_to_touch_min=ttt,
        )

    # B fired first.
    touched_a = ts_a is not None
    ttt = (ts_a - ts_b) / 60_000.0 if touched_a else None
    return ConditionalTouch(
        precondition=precondition_b_first,
        outcome_key=outcome_touch_a,
        success=touched_a,
        time_to_touch_min=ttt,
    )
