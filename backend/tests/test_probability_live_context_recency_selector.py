"""JD B1 (spe-ui-explainers Judgment Day, CRITICAL fix) — unit tests for
`live_context.select_freshest_data_book_by_recency` and
`book_recency_staleness`.

The bug: `select_freshest_data_book` (the B-oriented selector) excludes any
book without a resolvable `live_prior_day_vp`, but `classify_live_context`
only ever CONSUMES `live_prior_day_vp` for study B
(`research_routes._LIVE_PRIOR_DAY_STUDY_ID`). Applying that same B-only gate
to every OTHER study's live-board selection silently dropped valid,
cell-rich A/C/D/E/F books whenever their own `date_to`'s D-1 Value Area
simply didn't resolve. `select_freshest_data_book_by_recency` fixes this by
never requiring `live_prior_day_vp` at all — pure unit tests against plain
dataclasses, no FastAPI/DB/filesystem involved, mirroring the project
convention established by `test_probability_live_context_freshest_book.py`.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from backend.probability.live_context import (
    LIVE_BOOK_MAX_STALE_DAYS,
    book_recency_staleness,
    select_freshest_data_book_by_recency,
)
from backend.probability.types import (
    Cell,
    CellDescriptives,
    OutcomeStats,
    PriorDayVP,
    ProbabilityBook,
)


def _now_ms_for(date_str: str) -> int:
    """`now_ms` such that `date_str` IS today's true D-1 relative to it."""
    d1 = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    today = d1 + timedelta(days=1)
    return int(today.timestamp() * 1000)


def _non_b_book(
    *,
    book_id: str,
    study_id: str = "A",
    data_range: str,
    live_prior_day_vp: PriorDayVP | None = None,
) -> ProbabilityBook:
    """A minimal non-B study book — `live_prior_day_vp` defaults to `None`
    (the exact case B1 fixes: A/C/D/E/F books whose OWN `date_to` D-1 VA
    never resolved)."""
    cell = Cell(
        cell_key="on::onh_first::break_only_one",
        filters={
            "conditional": True, "context": "on", "precondition": "onh_first",
            "outcome_key": "break_only_one", "unconditional": None,
        },
        n=60,
        outcomes=OutcomeStats(p_hat=0.55, ci_low=0.4, ci_high=0.7, method="wilson", n_success=33),
        descriptives=CellDescriptives.empty(),
        status="OK",
    )
    return ProbabilityBook(
        book_id=book_id,
        study_id=study_id,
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
    assert select_freshest_data_book_by_recency([], now_ms=_now_ms_for("2026-07-17")) is None


def test_book_with_null_live_prior_day_vp_is_still_a_candidate() -> None:
    """The CRITICAL B1 assertion: unlike `select_freshest_data_book`, a book
    with `live_prior_day_vp=None` must NOT vanish from selection — its
    `data_range` end date is used as the recency proxy instead."""
    book = _non_b_book(
        book_id="A__2020-01-01_2026-07-17__aaaaaaaa",
        data_range="2020-01-01_2026-07-17",
        live_prior_day_vp=None,
    )
    result = select_freshest_data_book_by_recency([book], now_ms=_now_ms_for("2026-07-17"))
    assert result is not None
    assert result.book_id == book.book_id


def test_prefers_most_recent_data_range_end_when_no_live_prior_day_vp() -> None:
    older = _non_b_book(
        book_id="A__2020-01-01_2026-05-31__11112222",
        data_range="2020-01-01_2026-05-31",
        live_prior_day_vp=None,
    )
    fresher = _non_b_book(
        book_id="A__2020-01-01_2026-07-17__33334444",
        data_range="2020-01-01_2026-07-17",
        live_prior_day_vp=None,
    )
    result = select_freshest_data_book_by_recency([older, fresher], now_ms=_now_ms_for("2026-07-17"))
    assert result is not None
    assert result.book_id == fresher.book_id


def test_live_prior_day_vp_source_date_takes_precedence_over_data_range_end() -> None:
    """When `live_prior_day_vp` DID resolve, its `source_date` is the
    recency proxy (not `data_range`'s end, though in practice they agree)."""
    book = _non_b_book(
        book_id="A__2020-01-01_2026-07-17__aaaaaaaa",
        data_range="2020-01-01_2026-07-17",
        live_prior_day_vp=PriorDayVP(vah=100.0, val=90.0, vpoc=95.0, source_date="2026-07-17"),
    )
    result = select_freshest_data_book_by_recency([book], now_ms=_now_ms_for("2026-07-17"))
    assert result is not None
    assert result.book_id == book.book_id


def test_future_dated_book_is_excluded() -> None:
    """Same not-yet-finalized exclusion principle as the B-oriented
    selector's JD B3 fix — a `date_to == today` (or later) book is never a
    valid live anchor for ANY study."""
    future_book = _non_b_book(
        book_id="A__2020-01-01_2026-07-18__aaaaaaaa",
        data_range="2020-01-01_2026-07-18",
        live_prior_day_vp=None,
    )
    assert select_freshest_data_book_by_recency([future_book], now_ms=_now_ms_for("2026-07-17")) is None


def test_unparseable_data_range_is_dropped_without_crashing() -> None:
    malformed = _non_b_book(
        book_id="A__x__bad", data_range="not-a-range_also-not-a-date", live_prior_day_vp=None
    )
    assert select_freshest_data_book_by_recency([malformed], now_ms=_now_ms_for("2026-07-17")) is None


def test_widest_data_range_tie_break_applies_here_too() -> None:
    short_book = _non_b_book(
        book_id="A__2026-05-01_2026-07-17__zzzzzzzz",
        data_range="2026-05-01_2026-07-17",
        live_prior_day_vp=None,
    )
    full_history_book = _non_b_book(
        book_id="A__2020-01-01_2026-07-17__aaaaaaaa",
        data_range="2020-01-01_2026-07-17",
        live_prior_day_vp=None,
    )
    result = select_freshest_data_book_by_recency(
        [short_book, full_history_book], now_ms=_now_ms_for("2026-07-17")
    )
    assert result is not None
    assert result.book_id == full_history_book.book_id


# ── book_recency_staleness ───────────────────────────────────────────────

def test_recency_staleness_exact_d1_is_zero_days() -> None:
    book = _non_b_book(
        book_id="A__x__aaaa", data_range="2020-01-01_2026-07-17", live_prior_day_vp=None
    )
    source_date, stale_days = book_recency_staleness(book, now_ms=_now_ms_for("2026-07-17"))
    assert source_date == "2026-07-17"
    assert stale_days == 0


def test_recency_staleness_mild_lag_reports_positive_days() -> None:
    book = _non_b_book(
        book_id="A__x__aaaa", data_range="2020-01-01_2026-07-15", live_prior_day_vp=None
    )
    source_date, stale_days = book_recency_staleness(book, now_ms=_now_ms_for("2026-07-17"))
    assert source_date == "2026-07-15"
    assert stale_days == 2
    assert stale_days <= LIVE_BOOK_MAX_STALE_DAYS


def test_recency_staleness_beyond_tolerance_still_reports_the_true_gap() -> None:
    """`book_recency_staleness` itself never hides anything — hiding a
    too-stale book is the CALLER's decision (`research_routes.py`'s
    `/live/scenarios` loop), not this pure math helper's."""
    book = _non_b_book(
        book_id="A__x__aaaa", data_range="2020-01-01_2026-01-31", live_prior_day_vp=None
    )
    source_date, stale_days = book_recency_staleness(book, now_ms=_now_ms_for("2026-07-17"))
    assert source_date == "2026-01-31"
    assert stale_days > LIVE_BOOK_MAX_STALE_DAYS


def test_recency_staleness_malformed_data_range_returns_none_none() -> None:
    book = _non_b_book(book_id="A__x__bad", data_range="not-a-date-at-all", live_prior_day_vp=None)
    source_date, stale_days = book_recency_staleness(book, now_ms=_now_ms_for("2026-07-17"))
    assert source_date is None
    assert stale_days is None
