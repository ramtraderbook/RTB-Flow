"""spe-ui-explainers — freshness-TOLERANCE fix for `classify_live_context`.

The board used to hard-degrade to empty ("STALE — Sin escenarios") the
instant a Probability Book's `live_prior_day_vp.source_date` was not
LITERALLY today's true D-1 — which happened every day from 00:00 UTC until
the daily refresh finished (~02:00 UTC+), and any time the refresh failed
outright. A 1-2-day-old prior-day Value Area is still a perfectly useful
anchor, so mild staleness (`0 < stale_days <= LIVE_BOOK_MAX_STALE_DAYS`) now
WARNS instead of hiding: the classification proceeds normally and the
returned `LiveContext` carries `book_stale`/`book_stale_days`/
`book_source_date`/`book_stale_note`. Only staleness BEYOND the tolerance
(or a malformed/future `source_date`) still hard-degrades.

Pure unit tests against `classify_live_context` directly — no FastAPI/DB/
filesystem involved, mirrors `test_probability_live_context_freshest_book.py`'s
convention of testing `live_context.py` functions against plain dataclasses.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from backend.probability.live_context import LIVE_BOOK_MAX_STALE_DAYS, classify_live_context
from backend.probability.types import (
    Cell,
    CellDescriptives,
    OutcomeStats,
    PriorDayVP,
    ProbabilityBook,
)


def _now_ms_for(date_str: str) -> int:
    """`now_ms` such that `date_str` IS the true D-1 relative to it."""
    d1 = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    today = d1 + timedelta(days=1)
    return int(today.timestamp() * 1000)


def _book(*, source_date: str, book_id: str = "B__x__aaaa") -> ProbabilityBook:
    cell = Cell(
        cell_key="ABOVE_PRIOR_VAH::break_only_one_va_extreme",
        filters={"opening_context": "ABOVE_PRIOR_VAH", "outcome_key": "break_only_one_va_extreme"},
        n=60,
        outcomes=OutcomeStats(p_hat=0.62, ci_low=0.49, ci_high=0.74, method="wilson", n_success=37),
        descriptives=CellDescriptives.empty(),
        status="OK",
    )
    return ProbabilityBook(
        book_id=book_id,
        study_id="B",
        study_version="1.0.0",
        symbol="BTCUSDT",
        built_at=f"{source_date}T23:59:59+00:00",
        data_range=f"2020-01-01_{source_date}",
        code_hash="deadbeefcafefeed",
        feature_hash="feedfacefeedface",
        calendar_config={"ib_minutes": 60, "overnight_minutes": 480, "gap_reference": "prior_utc_close"},
        min_n=50,
        cells=[cell],
        global_notes=[],
        live_prior_day_vp=PriorDayVP(vah=100.0, val=90.0, vpoc=95.0, source_date=source_date),
    )


_GENERAL = {"vah_1D": 999.0, "val_1D": 999.0, "vpoc_1D": 999.0, "volume_5m_zscore": 1.2}
_ORDERFLOW = {"delta_history_5m": []}


def _classify(*, source_date: str, today_d1: str, is_stale: bool = False) -> object:
    book = _book(source_date=source_date)
    return classify_live_context(
        symbol="BTCUSDT",
        is_stale=is_stale,
        price=101.0,
        general_values=_GENERAL,
        orderflow_values=_ORDERFLOW,
        prior_day_book=book,
        now_ms=_now_ms_for(today_d1),
    )


def test_source_date_equals_d1_no_staleness_flags() -> None:
    ctx = _classify(source_date="2026-07-17", today_d1="2026-07-17")
    assert ctx.degraded is False
    assert ctx.opening_context == "ABOVE_PRIOR_VAH"
    assert ctx.book_stale is False
    assert ctx.book_stale_days is None
    assert ctx.book_source_date is None
    assert ctx.book_stale_note is None


def test_mild_staleness_one_day_shows_scenarios_with_warning() -> None:
    """The exact bug repro: today's UTC day just rolled over, the freshest
    book is still dated yesterday's D-1 (1 day behind) — must NOT blank the
    board, must classify normally AND disclose the vintage."""
    ctx = _classify(source_date="2026-07-16", today_d1="2026-07-17")
    assert ctx.degraded is False
    assert ctx.opening_context == "ABOVE_PRIOR_VAH"
    assert ctx.prior_vah == 100.0
    assert ctx.book_stale is True
    assert ctx.book_stale_days == 1
    assert ctx.book_source_date == "2026-07-16"
    assert ctx.book_stale_note is not None
    assert "1 día" in ctx.book_stale_note
    assert "2026-07-16" in ctx.book_stale_note
    assert "2026-07-17" in ctx.book_stale_note


def test_mild_staleness_two_days_reports_correct_stale_days() -> None:
    ctx = _classify(source_date="2026-07-15", today_d1="2026-07-17")
    assert ctx.degraded is False
    assert ctx.book_stale is True
    assert ctx.book_stale_days == 2


def test_staleness_at_exact_tolerance_boundary_still_shows_with_warning() -> None:
    d1 = datetime(2026, 7, 17, tzinfo=timezone.utc)
    boundary_source_date = (d1 - timedelta(days=LIVE_BOOK_MAX_STALE_DAYS)).strftime("%Y-%m-%d")
    ctx = _classify(source_date=boundary_source_date, today_d1="2026-07-17")
    assert ctx.degraded is False
    assert ctx.book_stale is True
    assert ctx.book_stale_days == LIVE_BOOK_MAX_STALE_DAYS


def test_staleness_beyond_tolerance_degrades_honestly() -> None:
    d1 = datetime(2026, 7, 17, tzinfo=timezone.utc)
    beyond_source_date = (d1 - timedelta(days=LIVE_BOOK_MAX_STALE_DAYS + 1)).strftime("%Y-%m-%d")
    ctx = _classify(source_date=beyond_source_date, today_d1="2026-07-17")
    assert ctx.degraded is True
    assert ctx.opening_context is None
    assert "too stale" in ctx.degraded_reason.lower()
    assert ctx.book_stale is False
    assert ctx.book_stale_days is None


def test_months_old_demo_book_still_degrades_honestly() -> None:
    """The months-old demo book case this tolerance is explicitly NOT meant
    to rescue — correctly still hides."""
    ctx = _classify(source_date="2026-01-31", today_d1="2026-07-17")
    assert ctx.degraded is True
    assert ctx.book_stale is False


def test_ws_stale_still_hard_degrades_regardless_of_book_vintage() -> None:
    """The SEPARATE hard-degrade for "registry snapshot is stale / WS
    reconnecting" is unrelated to book vintage and must remain untouched by
    this tolerance — even a perfectly fresh (D-1) book must not rescue it."""
    ctx = _classify(source_date="2026-07-17", today_d1="2026-07-17", is_stale=True)
    assert ctx.degraded is True
    assert "registry snapshot is stale" in ctx.degraded_reason
    assert ctx.book_stale is False
    assert ctx.book_stale_days is None
