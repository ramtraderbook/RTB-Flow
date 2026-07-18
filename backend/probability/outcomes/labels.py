"""Outcome labels — break-one-extreme / break-both / VA-walk end-to-end
(Study B), EXTENDED (Batch 5) with overnight-break (Study A), IB-extension
(Study C), and gap/half-gap-touch (Study D) labels, plus shared MFE/MAE/
time-to-first-touch path-stats helpers (spec.md "Study B", "Secondary Study
Pack (A, C, D, E)", "Probability Book Schema"). Extending this module,
never forking a per-study copy, keeps the path-stats formula identical
across every study.

Bar-based (5m): touches/excursions are resolved from 5m bar high/low, NOT
tick-by-tick — same tier-honesty note as the rest of the Cribado-cache path
(this is a SCREENING-grade research signal, not a claim of intrabar/tick
fidelity; see CLAUDE.md "Cribado (cache) NUNCA para PnL/WR" — every study
here reports STRUCTURE probabilities, never a trade P&L).

Pure stdlib — MUST NEVER import ``nautilus_trader`` (design.md §3).
"""
from __future__ import annotations

from dataclasses import dataclass, field

from backend.probability.events.detector import (
    DayEvent,
    GapEvent,
    InitialBalanceEvent,
    OvernightEvent,
    Snapshot,
    _first_touch_of_level,
    read_snapshot_high_low,
)

_BPS = 10_000.0


def _mfe_mae_bps_from_reference(
    *, open_ts_ms: int, open_price: float, direction: float, d_snapshots: list[Snapshot]
) -> tuple[float | None, float | None]:
    """Shared MFE/MAE-in-bps engine: excursions from ``open_price``,
    direction-aware, over every bar with ``ts >= open_ts_ms``. Every study's
    ``_mfe_mae_bps`` delegates here with its own reference price/direction —
    same formula everywhere, no per-study drift."""
    if open_price <= 0:
        return None, None

    excursions: list[float] = []
    for ts, values in d_snapshots:
        if ts < open_ts_ms:
            continue
        high, low = read_snapshot_high_low(values)
        if high is not None:
            excursions.append(direction * (high - open_price) / open_price * _BPS)
        if low is not None:
            excursions.append(direction * (low - open_price) / open_price * _BPS)

    if not excursions:
        return None, None
    return round(max(excursions), 2), round(min(excursions), 2)


def _time_to_first_touch_min_generic(
    reference_ts_ms: int, touches: list[int | None]
) -> float | None:
    """Shared time-to-first-touch (minutes) engine: earliest non-``None``
    entry in ``touches``, relative to ``reference_ts_ms``. ``None`` when no
    touch occurred — never fabricates."""
    valid = [t for t in touches if t is not None]
    if not valid:
        return None
    return (min(valid) - reference_ts_ms) / 60_000.0


@dataclass(frozen=True)
class OutcomeLabels:
    """Per-event outcome labels + path descriptives (spec.md "Study B —
    Prior-Day Value Area", "Probability Book Schema" descriptives)."""

    break_only_one_va_extreme: bool
    break_both: bool
    walks_va_end_to_end: bool
    mfe_bps: float | None
    mae_bps: float | None
    time_to_first_touch_min: float | None


def label_day_event(event: DayEvent, d_snapshots: list[Snapshot]) -> OutcomeLabels:
    """Label one ``DayEvent`` against D's own 5m snapshot series."""
    broke_vah = event.break_vah_ts_ms is not None
    broke_val = event.break_val_ts_ms is not None
    break_both = broke_vah and broke_val
    break_only_one = (broke_vah or broke_val) and not break_both

    close_price = _last_close(d_snapshots)
    walks_end_to_end = _walks_end_to_end(event, close_price)

    mfe_bps, mae_bps = _mfe_mae_bps(event, d_snapshots)
    time_to_touch = _time_to_first_touch_min(event)

    return OutcomeLabels(
        break_only_one_va_extreme=break_only_one,
        break_both=break_both,
        walks_va_end_to_end=walks_end_to_end,
        mfe_bps=mfe_bps,
        mae_bps=mae_bps,
        time_to_first_touch_min=time_to_touch,
    )


def _last_close(d_snapshots: list[Snapshot]) -> float | None:
    if not d_snapshots:
        return None
    _, values = max(d_snapshots, key=lambda pair: pair[0])
    raw = values.get("ohlcv_5m_close")
    try:
        return float(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None


def _walks_end_to_end(event: DayEvent, close_price: float | None) -> bool:
    """``True`` when the day BROKE both VA extremes AND closed beyond the
    extreme OPPOSITE the one that broke first — a full "walk" through the
    value area end-to-end, not just a double touch."""
    if close_price is None:
        return False
    if event.break_vah_ts_ms is None or event.break_val_ts_ms is None:
        return False
    if event.break_val_ts_ms == event.break_vah_ts_ms:
        # Same-bar tie (both extremes touched in the very same 5m bar) is an
        # ambiguous ordering — honestly unresolved rather than guessing which
        # extreme broke "first" (JD Round 1 FIX 3: consistent with Study A's
        # `failed_onl_touch_onh`/`failed_onh_touch_onl` tie handling below).
        return False
    if event.break_val_ts_ms < event.break_vah_ts_ms:
        # Broke VAL first (walked down) -> completes the walk if close
        # continued through/past VAH.
        return close_price >= event.prior_vah
    # Broke VAH first (walked up) -> completes the walk if close continued
    # through/past VAL.
    return close_price <= event.prior_val


def _mfe_mae_bps(
    event: DayEvent, d_snapshots: list[Snapshot]
) -> tuple[float | None, float | None]:
    """MFE/MAE in bps from ``open_price``, direction-aware:

    Phase 1 simplification (documented): direction is derived from the
    open's position relative to ``prior_vpoc`` (above -> "favorable" is up;
    below -> "favorable" is down). This measures STRUCTURE excursions for
    Study B's opening-context cells, not a simulated trade's P&L — no
    entry/exit/sizing model is implied. Delegates to the shared
    ``_mfe_mae_bps_from_reference`` engine (Batch 5) — identical formula,
    just this study's own direction rule.
    """
    if event.open_price <= 0:
        return None, None
    direction = 1.0 if event.open_price >= event.prior_vpoc else -1.0
    return _mfe_mae_bps_from_reference(
        open_ts_ms=event.open_ts_ms,
        open_price=event.open_price,
        direction=direction,
        d_snapshots=d_snapshots,
    )


def _time_to_first_touch_min(event: DayEvent) -> float | None:
    return _time_to_first_touch_min_generic(
        event.open_ts_ms, [event.break_vah_ts_ms, event.break_val_ts_ms]
    )


# ── Study A — Overnight break labels ─────────────────────────────────────

@dataclass(frozen=True)
class OvernightOutcomeLabels:
    """Per-event outcome labels + path descriptives for Study A (spec.md
    'Secondary Study Pack' — Study A)."""

    break_at_least_one_on_extreme: bool
    break_only_one_on_extreme: bool
    break_both_on_extremes: bool
    failed_onl_touch_onh: bool
    failed_onh_touch_onl: bool
    mfe_bps: float | None
    mae_bps: float | None
    time_to_first_touch_min: float | None


def label_overnight_event(
    event: OvernightEvent, d_snapshots: list[Snapshot]
) -> OvernightOutcomeLabels:
    """Label one ``OvernightEvent`` against D's own 5m snapshot series."""
    broke_onh = event.break_onh_ts_ms is not None
    broke_onl = event.break_onl_ts_ms is not None
    break_both = broke_onh and broke_onl
    break_at_least_one = broke_onh or broke_onl
    break_only_one = break_at_least_one and not break_both

    failed_onl_touch_onh = False
    failed_onh_touch_onl = False
    if break_both:
        # Same-bar ties (both extremes touched in the very same 5m bar) are
        # an ambiguous ordering — honestly leave BOTH "failed -> touch"
        # flags False rather than guessing which broke "first" (JD Round 1
        # FIX 3: this is the canonical tie-break pattern every study's
        # dual-extreme-race outcome now follows — see `_walks_end_to_end`
        # (Study B) and `label_initial_balance_event` (Study C) above/below).
        if event.break_onl_ts_ms < event.break_onh_ts_ms:
            failed_onl_touch_onh = True
        elif event.break_onh_ts_ms < event.break_onl_ts_ms:
            failed_onh_touch_onl = True

    reference_mid = (event.onh + event.onl) / 2.0
    direction = 1.0 if event.open_price >= reference_mid else -1.0
    mfe_bps, mae_bps = _mfe_mae_bps_from_reference(
        open_ts_ms=event.open_ts_ms,
        open_price=event.open_price,
        direction=direction,
        d_snapshots=d_snapshots,
    )
    time_to_touch = _time_to_first_touch_min_generic(
        event.open_ts_ms, [event.break_onh_ts_ms, event.break_onl_ts_ms]
    )

    return OvernightOutcomeLabels(
        break_at_least_one_on_extreme=break_at_least_one,
        break_only_one_on_extreme=break_only_one,
        break_both_on_extremes=break_both,
        failed_onl_touch_onh=failed_onl_touch_onh,
        failed_onh_touch_onl=failed_onh_touch_onl,
        mfe_bps=mfe_bps,
        mae_bps=mae_bps,
        time_to_first_touch_min=time_to_touch,
    )


# ── Study C — Initial Balance extension labels ───────────────────────────

_IB_EXTENSION_MULTIPLES: tuple[tuple[float, str], ...] = (
    (0.5, "extend_0_5x"),
    (1.0, "extend_1_0x"),
    (1.5, "extend_1_5x"),
    (2.0, "extend_2_0x"),
)


@dataclass(frozen=True)
class InitialBalanceOutcomeLabels:
    """Per-event outcome labels + path descriptives for Study C (spec.md
    'Secondary Study Pack' — Study C)."""

    direction: str | None  # "up" | "down" | None (no break)
    break_ib: bool
    extend_0_5x: bool
    extend_1_0x: bool
    extend_1_5x: bool
    extend_2_0x: bool
    mfe_bps: float | None
    mae_bps: float | None
    time_to_first_touch_min: float | None
    # JD C6 SUGGESTION (spe-dynamic-conditional-probabilities) — each
    # extension outcome's own first-touch ts (``None`` when never touched or
    # ``direction is None``), so a caller (``runner.py``'s Study C
    # conditional-cell wiring) can compute `time_to_touch_min` (precondition
    # -> outcome) instead of hardcoding `None`, consistent with Studies A/B.
    # Keyed by the SAME outcome_key as the boolean `extend_*` fields above.
    extension_touch_ts_ms: dict[str, int | None] = field(default_factory=dict)


def label_initial_balance_event(
    event: InitialBalanceEvent, d_snapshots: list[Snapshot]
) -> InitialBalanceOutcomeLabels:
    """Label one ``InitialBalanceEvent`` against D's own 5m snapshot
    series. Direction = whichever IB extreme broke FIRST after the IB
    window closed; ``None`` when neither broke (no break -> every
    extension flag is honestly ``False``, never fabricated)."""
    broke_up = event.break_up_ts_ms is not None
    broke_down = event.break_down_ts_ms is not None

    direction: str | None
    break_ts: int | None
    if broke_up and broke_down and event.break_up_ts_ms == event.break_down_ts_ms:
        # Same-bar tie (both IB extremes broke in the very same 5m bar) is an
        # ambiguous ordering — honestly unresolved, never guess which extreme
        # broke "first" (JD Round 1 FIX 3: consistent with Study A's tie
        # handling in `label_overnight_event` above).
        direction = None
        break_ts = None
    elif broke_up and (not broke_down or event.break_up_ts_ms < event.break_down_ts_ms):
        direction = "up"
        break_ts = event.break_up_ts_ms
    elif broke_down:
        direction = "down"
        break_ts = event.break_down_ts_ms
    else:
        direction = None
        break_ts = None

    extensions: dict[str, bool] = {}
    extension_touch_ts_ms: dict[str, int | None] = {}
    for multiple, key in _IB_EXTENSION_MULTIPLES:
        touch_ts: int | None = None
        if direction == "up":
            level = event.ib_high + multiple * event.ib_range
            touch_ts = _first_touch_of_level(
                d_snapshots, after_ts_ms=break_ts, level=level, direction=1
            )
        elif direction == "down":
            level = event.ib_low - multiple * event.ib_range
            touch_ts = _first_touch_of_level(
                d_snapshots, after_ts_ms=break_ts, level=level, direction=-1
            )
        extensions[key] = touch_ts is not None
        extension_touch_ts_ms[key] = touch_ts

    mfe_bps: float | None = None
    mae_bps: float | None = None
    if direction is not None:
        ref_direction = 1.0 if direction == "up" else -1.0
        ib_mid = (event.ib_high + event.ib_low) / 2.0
        mfe_bps, mae_bps = _mfe_mae_bps_from_reference(
            open_ts_ms=event.ib_end_ms,
            open_price=ib_mid,
            direction=ref_direction,
            d_snapshots=d_snapshots,
        )

    time_to_touch = (
        _time_to_first_touch_min_generic(event.ib_end_ms, [break_ts])
        if break_ts is not None
        else None
    )

    return InitialBalanceOutcomeLabels(
        direction=direction,
        break_ib=direction is not None,
        mfe_bps=mfe_bps,
        mae_bps=mae_bps,
        time_to_first_touch_min=time_to_touch,
        extension_touch_ts_ms=extension_touch_ts_ms,
        **extensions,
    )


# ── Study D — Gap / half-gap touch labels ────────────────────────────────

@dataclass(frozen=True)
class GapOutcomeLabels:
    """Per-event outcome labels + path descriptives for Study D (spec.md
    'Secondary Study Pack' — Study D)."""

    touch_gap: bool
    touch_half_gap: bool
    mfe_bps: float | None
    mae_bps: float | None
    time_to_first_touch_min: float | None


def label_gap_event(event: GapEvent, d_snapshots: list[Snapshot]) -> GapOutcomeLabels:
    """Label one ``GapEvent`` against D's own 5m snapshot series.
    "Favorable" direction = toward filling the gap (GAP_UP -> down;
    GAP_DOWN -> up) — the natural "does it fill?" framing for this study."""
    touch_gap = event.touch_gap_ts_ms is not None
    touch_half_gap = event.touch_half_gap_ts_ms is not None

    direction = -1.0 if event.opening_type == "GAP_UP" else 1.0
    mfe_bps, mae_bps = _mfe_mae_bps_from_reference(
        open_ts_ms=event.open_ts_ms,
        open_price=event.open_price,
        direction=direction,
        d_snapshots=d_snapshots,
    )
    time_to_touch = _time_to_first_touch_min_generic(
        event.open_ts_ms, [event.touch_gap_ts_ms, event.touch_half_gap_ts_ms]
    )

    return GapOutcomeLabels(
        touch_gap=touch_gap,
        touch_half_gap=touch_half_gap,
        mfe_bps=mfe_bps,
        mae_bps=mae_bps,
        time_to_first_touch_min=time_to_touch,
    )
