"""spe-ui-explainers — `live_context.select_freshest_data_book` unit tests.

The live Scenario Board used to anchor on the most-recently-INDEXED book
(SQLite `probability_books`), which let a short, stale, API-built demo book
SHADOW a fresh full-history book sitting on disk but never indexed (the CLI
miner / `scripts/refresh_probability_books.py` never touch the DB index —
see `backend/api/research_routes.py::_list_books_for_study`). This module
tests the pure selection function in isolation, no FastAPI/DB/filesystem
involved — mirrors the project convention of testing `live_context.py`
functions against plain dataclasses (see its own module docstring).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from backend.probability.live_context import select_freshest_data_book
from backend.probability.types import (
    Cell,
    CellDescriptives,
    OutcomeStats,
    PriorDayVP,
    ProbabilityBook,
)


def _now_ms_for(date_str: str) -> int:
    """`now_ms` such that `_expected_prior_day_str(now_ms) == the day AFTER
    `date_str``` — i.e. `date_str` IS the true D-1 relative to this `now_ms`."""
    d1 = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    today = d1 + timedelta(days=1)
    return int(today.timestamp() * 1000)


def _book(
    *,
    book_id: str,
    data_range: str,
    source_date: str | None,
) -> ProbabilityBook:
    live_prior_day_vp = (
        PriorDayVP(vah=100.0, val=90.0, vpoc=95.0, source_date=source_date)
        if source_date is not None
        else None
    )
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
        built_at=f"{data_range.split('_')[-1]}T23:59:59+00:00",
        data_range=data_range,
        code_hash="deadbeefcafefeed",
        feature_hash="feedfacefeedface",
        calendar_config={"ib_minutes": 60, "overnight_minutes": 480, "gap_reference": "prior_utc_close"},
        min_n=50,
        cells=[cell],
        global_notes=[],
        live_prior_day_vp=live_prior_day_vp,
    )


def test_empty_books_returns_none() -> None:
    assert select_freshest_data_book([], now_ms=_now_ms_for("2026-07-17")) is None


def test_books_without_live_prior_day_vp_are_never_candidates() -> None:
    books = [
        _book(book_id="B__x__1", data_range="2026-01-01_2026-01-31", source_date=None),
        _book(book_id="B__x__2", data_range="2026-02-01_2026-02-28", source_date=None),
    ]
    assert select_freshest_data_book(books, now_ms=_now_ms_for("2026-07-17")) is None


def test_prefers_exact_d1_match_over_a_later_but_wrong_source_date() -> None:
    """A book whose `source_date` == today's true D-1 wins even if another
    candidate has a lexicographically later (but still WRONG) source_date —
    e.g. a book mistakenly dated in the future relative to "today"."""
    exact = _book(book_id="B__exact__1", data_range="2020-01-01_2026-07-17", source_date="2026-07-17")
    future_but_wrong = _book(
        book_id="B__future__2", data_range="2020-01-01_2026-08-01", source_date="2026-08-01"
    )
    result = select_freshest_data_book([future_but_wrong, exact], now_ms=_now_ms_for("2026-07-17"))
    assert result is not None
    assert result.book_id == "B__exact__1"


def test_no_exact_match_falls_back_to_max_source_date() -> None:
    """spe-ui-explainers bug repro: the STALE, short demo book must NOT win
    over the FRESH full-range book just because it happens to have a lower
    `book_id`/insertion order — the max source_date always wins among
    non-exact candidates."""
    stale_short_demo = _book(
        book_id="B__2026-05-01_2026-05-31__11112222",
        data_range="2026-05-01_2026-05-31",
        source_date="2026-05-31",
    )
    fresher_but_still_not_d1 = _book(
        book_id="B__2020-01-01_2026-06-30__33334444",
        data_range="2020-01-01_2026-06-30",
        source_date="2026-06-30",
    )
    result = select_freshest_data_book(
        [stale_short_demo, fresher_but_still_not_d1], now_ms=_now_ms_for("2026-07-17")
    )
    assert result is not None
    assert result.book_id == fresher_but_still_not_d1.book_id


def test_fresh_full_range_book_wins_over_stale_demo_book() -> None:
    """The exact scenario reported: a short demo book (`source_date` in the
    past) coexists with a fresh full-range book (`source_date` == today's
    true D-1) for the same study — the fresh one must be selected, never the
    demo."""
    stale_demo = _book(
        book_id="B__2026-05-01_2026-05-31__11112222",
        data_range="2026-05-01_2026-05-31",
        source_date="2026-05-31",
    )
    fresh_full_range = _book(
        book_id="B__2020-01-01_2026-07-17__33334444",
        data_range="2020-01-01_2026-07-17",
        source_date="2026-07-17",
    )
    result = select_freshest_data_book([stale_demo, fresh_full_range], now_ms=_now_ms_for("2026-07-17"))
    assert result is not None
    assert result.book_id == fresh_full_range.book_id
    assert result.live_prior_day_vp is not None
    assert result.live_prior_day_vp.source_date == "2026-07-17"


def test_deterministic_tie_break_by_book_id_when_source_dates_tie() -> None:
    a = _book(book_id="B__x__aaaa", data_range="2026-01-01_2026-05-31", source_date="2026-05-31")
    b = _book(book_id="B__x__zzzz", data_range="2026-01-01_2026-05-31", source_date="2026-05-31")
    result1 = select_freshest_data_book([a, b], now_ms=_now_ms_for("2026-07-17"))
    result2 = select_freshest_data_book([b, a], now_ms=_now_ms_for("2026-07-17"))
    assert result1 is not None and result2 is not None
    assert result1.book_id == result2.book_id == "B__x__zzzz"  # max(book_id) wins, order-independent
