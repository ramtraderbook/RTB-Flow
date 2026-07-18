"""Study C (Initial Balance extension) — Batch 5 tests.

Covers spec.md "Secondary Study Pack (A, C, D, E)" — Study C: correct IB
high/low detection, break direction + extension-multiple labeling,
calendar override (IB=30m) re-keying cells, no-look-ahead, INSUFFICIENT_DATA
below min_n, deterministic rebuild.
"""
from __future__ import annotations

import pytest

from backend.probability import runner
from backend.probability.calendar import CalendarConfig, date_str_to_day_start_ms
from backend.probability.events import specs_phase1
from backend.probability.events.detector import detect_initial_balance_event
from backend.probability.outcomes.labels import label_initial_balance_event
from backend.probability.stats.aggregation import aggregate_boolean_cells
from backend.probability.studies import registry as studies_registry
import backend.probability.studies  # noqa: F401 — registers Study C

_DAY_MS = 86_400_000
_D = 11 * _DAY_MS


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


# IB (default 60m) bars: high=106 @ +30min, low=99 @ +30min -> IB range = 7.
_IB_BARS = [
    _bar(_D + 5 * 60_000, open_=102.0, high=105.0, low=100.0, close=103.0),
    _bar(_D + 30 * 60_000, open_=103.0, high=106.0, low=99.0, close=101.0),
]


class TestDetectInitialBalanceEvent:
    def test_ib_high_low_and_break_up(self) -> None:
        d_snapshots = _IB_BARS + [
            _bar(_D + 65 * 60_000, open_=101.0, high=107.0, low=100.5, close=106.5),
            _bar(_D + 70 * 60_000, open_=106.5, high=110.0, low=106.0, close=109.5),
        ]
        event = detect_initial_balance_event(date="day-11", day_start_ms=_D, d_snapshots=d_snapshots)
        assert event is not None
        assert event.ib_high == 106.0
        assert event.ib_low == 99.0
        assert event.ib_range == pytest.approx(7.0)
        assert event.break_up_ts_ms == _D + 65 * 60_000
        assert event.break_down_ts_ms is None

        labels = label_initial_balance_event(event, d_snapshots)
        assert labels.direction == "up"
        assert labels.break_ib is True
        # target 0.5x = 106 + 0.5*7 = 109.5 -> touched by bar @ +70min (high=110.0)
        assert labels.extend_0_5x is True
        # target 1.0x = 113.0 -> never touched
        assert labels.extend_1_0x is False
        assert labels.extend_1_5x is False
        assert labels.extend_2_0x is False

    def test_no_break_yields_no_direction(self) -> None:
        d_snapshots = _IB_BARS + [
            _bar(_D + 65 * 60_000, open_=101.0, high=104.0, low=100.0, close=102.0),
        ]
        event = detect_initial_balance_event(date="day-11", day_start_ms=_D, d_snapshots=d_snapshots)
        assert event is not None
        assert event.break_up_ts_ms is None
        assert event.break_down_ts_ms is None

        labels = label_initial_balance_event(event, d_snapshots)
        assert labels.direction is None
        assert labels.break_ib is False
        assert labels.extend_0_5x is False

    def test_returns_none_without_d_snapshots(self) -> None:
        event = detect_initial_balance_event(date="day-11", day_start_ms=_D, d_snapshots=[])
        assert event is None


class TestCalendarOverrideReKeysIBWindow:
    """spec.md 'Calendar override changes windows' — Study C's IB=30m
    override must produce a DIFFERENT ib_high/ib_low than the default 60m."""

    def test_ib_30m_override_excludes_the_second_bar(self) -> None:
        # Second bar moved to +35min (JD Round 1 FIX 4 off-by-one fix:
        # snapshots are CLOSE-stamped, so a window `(start, end]` includes
        # the bar closing EXACTLY at `end` — a bar at +30min would now fall
        # INSIDE a 30m IB window; +35min genuinely falls outside it).
        d_snapshots = [
            _bar(_D + 5 * 60_000, open_=102.0, high=105.0, low=100.0, close=103.0),
            _bar(_D + 35 * 60_000, open_=103.0, high=106.0, low=99.0, close=101.0),
        ]

        default_event = detect_initial_balance_event(
            date="day-11", day_start_ms=_D, d_snapshots=d_snapshots
        )
        assert default_event is not None
        assert default_event.ib_high == 106.0
        assert default_event.ib_low == 99.0

        override_event = detect_initial_balance_event(
            date="day-11", day_start_ms=_D, d_snapshots=d_snapshots,
            config=CalendarConfig(ib_minutes=30),
        )
        assert override_event is not None
        # Only the first bar (+5min) falls inside (day_start, day_start+30min].
        assert override_event.ib_high == 105.0
        assert override_event.ib_low == 100.0
        assert override_event.ib_range != default_event.ib_range


class TestStudyCRegistration:
    def test_study_c_is_registered_under_id_c(self) -> None:
        study = studies_registry.get_study("C")
        assert study is not None
        assert study.family == "C"
        assert study.min_n == 50


class TestAggregateBooleanCells:
    def _record(self) -> tuple:
        d_snapshots = _IB_BARS + [
            _bar(_D + 65 * 60_000, open_=101.0, high=107.0, low=100.5, close=106.5),
        ]
        event = detect_initial_balance_event(date="day-11", day_start_ms=_D, d_snapshots=d_snapshots)
        assert event is not None
        labels = label_initial_balance_event(event, d_snapshots)
        return (
            {},
            {
                "break_ib": labels.break_ib,
                "extend_0_5x": labels.extend_0_5x,
                "extend_1_0x": labels.extend_1_0x,
                "extend_1_5x": labels.extend_1_5x,
                "extend_2_0x": labels.extend_2_0x,
            },
            {"mfe": labels.mfe_bps, "mae": labels.mae_bps, "ttt": labels.time_to_first_touch_min},
            {"direction": labels.direction},
        )

    def test_sufficient_sample_renders_full_stats(self) -> None:
        records = [self._record() for _ in range(60)]
        cells = aggregate_boolean_cells(
            records, outcome_keys=specs_phase1.INITIAL_BALANCE_OUTCOME_KEYS, min_n=50
        )
        matching = [c for c in cells if c.cell_key == "break_ib"]
        assert len(matching) == 1
        assert matching[0].status == "OK"
        assert matching[0].n == 60
        assert matching[0].outcomes.p_hat == 1.0

        stratified = [c for c in cells if c.cell_key == "break_ib::direction=up"]
        assert len(stratified) == 1
        assert stratified[0].n == 60

    def test_below_min_n_cell_is_insufficient_data(self) -> None:
        records = [self._record() for _ in range(5)]
        cells = aggregate_boolean_cells(
            records, outcome_keys=specs_phase1.INITIAL_BALANCE_OUTCOME_KEYS, min_n=50
        )
        matching = [c for c in cells if c.cell_key == "break_ib"]
        assert len(matching) == 1
        assert matching[0].status == "INSUFFICIENT_DATA"
        assert matching[0].n == 5


class TestStudyCDeterministicBuild:
    _D_STR = "2026-02-02"

    def _fake_load_day_snapshots(self, date_str: str, *, symbol: str, cache_dir) -> list:
        day_start_ms = date_str_to_day_start_ms(self._D_STR)
        if date_str != self._D_STR:
            return []
        return [
            (day_start_ms + 5 * 60_000, {
                "ohlcv_5m_open": 102.0, "ohlcv_5m_high": 105.0,
                "ohlcv_5m_low": 100.0, "ohlcv_5m_close": 103.0,
            }),
            (day_start_ms + 30 * 60_000, {
                "ohlcv_5m_open": 103.0, "ohlcv_5m_high": 106.0,
                "ohlcv_5m_low": 99.0, "ohlcv_5m_close": 101.0,
            }),
            (day_start_ms + 65 * 60_000, {
                "ohlcv_5m_open": 101.0, "ohlcv_5m_high": 107.0,
                "ohlcv_5m_low": 100.5, "ohlcv_5m_close": 106.5,
            }),
        ]

    def test_two_rebuilds_are_byte_identical(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(runner, "_load_day_snapshots", self._fake_load_day_snapshots)
        kwargs = dict(
            study_id="C", date_from=self._D_STR, date_to=self._D_STR, seed=1, min_n=1,
            source="cache",
        )

        book_a = runner.build_book(**kwargs)
        book_b = runner.build_book(**kwargs)

        assert book_a.to_dict() == book_b.to_dict()
        assert book_a.book_id == book_b.book_id
        matching = [c for c in book_a.cells if c.cell_key == "break_ib"]
        assert len(matching) == 1
        assert matching[0].status == "OK"

    def test_calendar_override_changes_book_id(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(runner, "_load_day_snapshots", self._fake_load_day_snapshots)
        default_book = runner.build_book(
            study_id="C", date_from=self._D_STR, date_to=self._D_STR, seed=1, min_n=1,
            source="cache",
        )
        override_book = runner.build_book(
            study_id="C", date_from=self._D_STR, date_to=self._D_STR, seed=1, min_n=1,
            calendar_config=CalendarConfig(ib_minutes=30), source="cache",
        )
        assert default_book.book_id != override_book.book_id
        assert default_book.calendar_config["ib_minutes"] == 60
        assert override_book.calendar_config["ib_minutes"] == 30
