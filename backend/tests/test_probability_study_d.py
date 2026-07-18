"""Study D (Gap / half-gap) — Batch 5 tests.

Covers spec.md "Secondary Study Pack (A, C, D, E)" — Study D: correct
gap/half-gap detection stratified by opening type, NO_GAP days honestly
skipped (not fabricated), no-look-ahead, INSUFFICIENT_DATA below min_n,
deterministic rebuild.
"""
from __future__ import annotations

import pytest

from backend.probability import runner
from backend.probability.calendar import CalendarConfig, date_str_to_day_start_ms
from backend.probability.events import specs_phase1
from backend.probability.events.detector import detect_gap_event
from backend.probability.features.session_structure import prior_session_close, session_gap
from backend.probability.outcomes.labels import label_gap_event
from backend.probability.stats.aggregation import aggregate_boolean_cells
from backend.probability.studies import registry as studies_registry
import backend.probability.studies  # noqa: F401 — registers Study D

_DAY_MS = 86_400_000
_D_MINUS_1 = 10 * _DAY_MS
_D = 11 * _DAY_MS

_PRIOR_CLOSE_SNAPSHOT = (_D_MINUS_1 + 23 * 60 * 60_000, {"ohlcv_5m_close": 100.0})


def _bar(ts_ms: int, *, open_: float, high: float, low: float, close: float) -> tuple[int, dict]:
    return (
        ts_ms,
        {
            "ohlcv_5m_open": open_,
            "ohlcv_5m_high": high,
            "ohlcv_5m_low": low,
            "ohlcv_5m_close": close,
        },
    )


class TestSessionGap:
    def test_gap_up(self) -> None:
        info = session_gap(prior_close=100.0, today_open=103.0)
        assert info["opening_type"] == "GAP_UP"
        assert info["gap"] == pytest.approx(3.0)
        assert info["gap_price"] == 100.0
        assert info["half_gap_price"] == pytest.approx(101.5)

    def test_gap_down(self) -> None:
        info = session_gap(prior_close=100.0, today_open=97.0)
        assert info["opening_type"] == "GAP_DOWN"

    def test_no_gap(self) -> None:
        info = session_gap(prior_close=100.0, today_open=100.0)
        assert info["opening_type"] == "NO_GAP"

    def test_missing_inputs_never_fabricates(self) -> None:
        info = session_gap(prior_close=None, today_open=103.0)
        assert info["opening_type"] is None
        assert info["gap"] is None

    def test_tick_sized_gap_below_default_epsilon_is_no_gap(self) -> None:
        """JD Round 1 FIX 4 — on a 24/7 market ANY nonzero diff used to
        classify as a gap, which made Study D report a fake ~100% P(touch)
        edge. A ~0.5 bps diff (well under the 5 bps default) must be
        honestly NO_GAP."""
        info = session_gap(prior_close=100_000.0, today_open=100_005.0)  # 0.5 bps
        assert info["opening_type"] == "NO_GAP"

    def test_gap_at_default_epsilon_still_counts(self) -> None:
        info = session_gap(prior_close=100_000.0, today_open=100_060.0)  # 6 bps > 5 bps default
        assert info["opening_type"] == "GAP_UP"

    def test_custom_gap_min_bps_override(self) -> None:
        cfg = CalendarConfig(gap_min_bps=1.0)
        info = session_gap(prior_close=100_000.0, today_open=100_005.0, config=cfg)  # 0.5 bps < 1 bps
        assert info["opening_type"] == "NO_GAP"

        info_wide = session_gap(prior_close=100_000.0, today_open=100_020.0, config=cfg)  # 2 bps > 1 bps
        assert info_wide["opening_type"] == "GAP_UP"


class TestDetectGapEvent:
    def test_gap_up_touches_half_gap_before_full_gap(self) -> None:
        d_snapshots = [
            _bar(_D + 5 * 60_000, open_=103.0, high=104.0, low=102.5, close=103.5),
            _bar(_D + 10 * 60_000, open_=103.5, high=104.0, low=101.0, close=101.5),
            _bar(_D + 15 * 60_000, open_=101.5, high=102.0, low=99.5, close=100.0),
        ]
        event = detect_gap_event(
            date="day-11", d_minus_1_snapshots=[_PRIOR_CLOSE_SNAPSHOT], d_snapshots=d_snapshots
        )
        assert event is not None
        assert event.opening_type == "GAP_UP"
        assert event.prior_close == 100.0
        assert event.gap_price == 100.0
        assert event.half_gap_price == pytest.approx(101.5)
        assert event.touch_half_gap_ts_ms == _D + 10 * 60_000
        assert event.touch_gap_ts_ms == _D + 15 * 60_000

        labels = label_gap_event(event, d_snapshots)
        assert labels.touch_gap is True
        assert labels.touch_half_gap is True
        assert labels.mfe_bps is not None and labels.mae_bps is not None

    def test_no_gap_day_yields_no_event(self) -> None:
        d_snapshots = [_bar(_D + 5 * 60_000, open_=100.0, high=101.0, low=99.5, close=100.5)]
        event = detect_gap_event(
            date="day-11", d_minus_1_snapshots=[_PRIOR_CLOSE_SNAPSHOT], d_snapshots=d_snapshots
        )
        assert event is None

    def test_returns_none_without_prior_close(self) -> None:
        d_snapshots = [_bar(_D + 5 * 60_000, open_=103.0, high=104.0, low=102.5, close=103.5)]
        event = detect_gap_event(date="day-11", d_minus_1_snapshots=[], d_snapshots=d_snapshots)
        assert event is None


class TestPriorSessionClose:
    def test_resolves_last_snapshot_close(self) -> None:
        assert prior_session_close([_PRIOR_CLOSE_SNAPSHOT]) == 100.0

    def test_none_without_coverage(self) -> None:
        assert prior_session_close([]) is None


class TestStudyDRegistration:
    def test_study_d_is_registered_under_id_d(self) -> None:
        study = studies_registry.get_study("D")
        assert study is not None
        assert study.family == "D"
        assert study.min_n == 50


class TestAggregateBooleanCells:
    def _record(self) -> tuple:
        d_snapshots = [
            _bar(_D + 5 * 60_000, open_=103.0, high=104.0, low=102.5, close=103.5),
            _bar(_D + 15 * 60_000, open_=103.5, high=104.0, low=99.5, close=100.0),
        ]
        event = detect_gap_event(
            date="day-11", d_minus_1_snapshots=[_PRIOR_CLOSE_SNAPSHOT], d_snapshots=d_snapshots
        )
        assert event is not None
        labels = label_gap_event(event, d_snapshots)
        return (
            {"opening_type": event.opening_type},
            {"touch_gap": labels.touch_gap, "touch_half_gap": labels.touch_half_gap},
            {"mfe": labels.mfe_bps, "mae": labels.mae_bps, "ttt": labels.time_to_first_touch_min},
            {},
        )

    def test_sufficient_sample_renders_full_stats(self) -> None:
        records = [self._record() for _ in range(60)]
        cells = aggregate_boolean_cells(records, outcome_keys=specs_phase1.GAP_OUTCOME_KEYS, min_n=50)
        matching = [c for c in cells if c.cell_key == "GAP_UP::touch_gap"]
        assert len(matching) == 1
        assert matching[0].status == "OK"
        assert matching[0].n == 60
        assert matching[0].outcomes.p_hat == 1.0

    def test_below_min_n_cell_is_insufficient_data(self) -> None:
        records = [self._record() for _ in range(5)]
        cells = aggregate_boolean_cells(records, outcome_keys=specs_phase1.GAP_OUTCOME_KEYS, min_n=50)
        matching = [c for c in cells if c.cell_key == "GAP_UP::touch_gap"]
        assert len(matching) == 1
        assert matching[0].status == "INSUFFICIENT_DATA"


class TestStudyDDeterministicBuild:
    _D_STR = "2026-02-02"
    _D_MINUS_1_STR = "2026-02-01"

    def _fake_load_day_snapshots(self, date_str: str, *, symbol: str, cache_dir) -> list:
        day_start_ms = date_str_to_day_start_ms(self._D_STR)
        if date_str == self._D_MINUS_1_STR:
            # Within the boundary-proximity tolerance (one 5m bar) of D-1's
            # true day-end (= D's day_start_ms) — JD Round 1 FIX 4.
            return [(day_start_ms - 5 * 60_000, {"ohlcv_5m_close": 100.0})]
        if date_str == self._D_STR:
            return [
                (day_start_ms + 5 * 60_000, {
                    "ohlcv_5m_open": 103.0, "ohlcv_5m_high": 104.0,
                    "ohlcv_5m_low": 102.5, "ohlcv_5m_close": 103.5,
                }),
                (day_start_ms + 15 * 60_000, {
                    "ohlcv_5m_open": 103.5, "ohlcv_5m_high": 104.0,
                    "ohlcv_5m_low": 99.5, "ohlcv_5m_close": 100.0,
                }),
            ]
        return []

    def test_two_rebuilds_are_byte_identical(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(runner, "_load_day_snapshots", self._fake_load_day_snapshots)
        kwargs = dict(
            study_id="D", date_from=self._D_STR, date_to=self._D_STR, seed=1, min_n=1,
            source="cache",
        )

        book_a = runner.build_book(**kwargs)
        book_b = runner.build_book(**kwargs)

        assert book_a.to_dict() == book_b.to_dict()
        assert book_a.book_id == book_b.book_id
        matching = [c for c in book_a.cells if c.cell_key == "GAP_UP::touch_gap"]
        assert len(matching) == 1
        assert matching[0].status == "OK"


class TestStudyDNoEventVsMissingData:
    """JD Round 2 FIX R2-1 (CRITICAL, owner-corroborated): a NO_GAP day
    (COMPLETE data, the 5bps gap epsilon simply didn't fire — a NORMAL,
    frequent outcome on a 24/7 market) must NEVER be folded into the
    `_coverage_ok` DEGRADED gate the way a TRUE missing-data day is.
    Confirms Study D can publish OK cells over a COMPLETE klines range even
    though the vast majority of days are honestly NO_GAP."""

    _BASE_CLOSE = 100_000.0
    _GAP_OPEN = _BASE_CLOSE * 1.0006  # 6 bps > the 5bps default epsilon -> GAP_UP
    _DATE_FROM = "2026-04-01"
    _DATE_TO = "2026-04-20"  # 20 mined days
    _GAP_DATES = frozenset({"2026-04-04", "2026-04-08", "2026-04-12", "2026-04-16", "2026-04-20"})  # 5 GAP_UP, 15 NO_GAP

    def _fake_load_day_snapshots(self, date_str: str, *, symbol: str, cache_dir) -> list:
        try:
            day_start_ms = date_str_to_day_start_ms(date_str)
        except ValueError:
            return []
        # Every mined day (2026-04-01..20) AND the one extra day serving as
        # 2026-04-01's own D-1 (2026-03-31) get COMPLETE data — zero
        # missing_data_days across the whole mined range.
        if date_str < "2026-03-31" or date_str > self._DATE_TO:
            return []
        open_price = self._GAP_OPEN if date_str in self._GAP_DATES else self._BASE_CLOSE
        open_bar = (day_start_ms + 5 * 60_000, {
            "ohlcv_5m_open": open_price,
            "ohlcv_5m_high": max(open_price, self._BASE_CLOSE) + 50.0,
            "ohlcv_5m_low": min(open_price, self._BASE_CLOSE) - 50.0,
            "ohlcv_5m_close": (open_price + self._BASE_CLOSE) / 2.0,
        })
        # Touches back down to the gap level (GAP_UP fill) on gap days;
        # harmless on NO_GAP days (no event is detected for them anyway).
        mid_bar = (day_start_ms + 15 * 60_000, {
            "ohlcv_5m_open": (open_price + self._BASE_CLOSE) / 2.0,
            "ohlcv_5m_high": self._BASE_CLOSE + 50.0,
            "ohlcv_5m_low": self._BASE_CLOSE - 50.0,
            "ohlcv_5m_close": self._BASE_CLOSE,
        })
        # Finalized close near day-end — this bar is what a LATER date's
        # D-1 lookup actually reads (within the 5m boundary tolerance).
        close_bar = (
            day_start_ms + 23 * 60 * 60_000 + 55 * 60_000,
            {"ohlcv_5m_close": self._BASE_CLOSE},
        )
        return [open_bar, mid_bar, close_bar]

    def test_study_d_publishes_ok_cells_over_a_complete_klines_range(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(runner, "_load_day_snapshots", self._fake_load_day_snapshots)

        book = runner.build_book(
            study_id="D", date_from=self._DATE_FROM, date_to=self._DATE_TO, seed=1, min_n=3,
            source="cache",
        )

        gap_cell = next((c for c in book.cells if c.cell_key == "GAP_UP::touch_gap"), None)
        assert gap_cell is not None
        assert gap_cell.n == 5  # exactly the 5 GAP_UP days, NEVER downgraded by the 15 NO_GAP days
        assert gap_cell.status == "OK"  # NOT DEGRADED — the CRITICAL fix
        assert gap_cell.outcomes.p_hat == 1.0

        notes = " ".join(book.global_notes)
        assert "INSUFFICIENT_DATA coverage" not in notes  # zero true missing-data days
        assert "excluded from the event population" in notes  # NO_GAP honestly reported, not as absence
        assert "NOT data absence" in notes
