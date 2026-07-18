"""Study A (Overnight range ONH/ONL) — Batch 5 tests.

Covers spec.md "Secondary Study Pack (A, C, D, E)" — Study A: correct
event detection/classification, no-look-ahead (overnight window never
leaks D's own bars), INSUFFICIENT_DATA below min_n, deterministic rebuild.
Synthetic dict-shaped snapshot fixtures throughout — same
``(timestamp_ms, values)`` shape as ``test_probability_study_b.py``,
WITHOUT importing ``nautilus_trader``.
"""
from __future__ import annotations

import pytest

from backend.probability import runner
from backend.probability.calendar import date_str_to_day_start_ms
from backend.probability.events import specs_phase1
from backend.probability.events.detector import (
    classify_open_vs_overnight_range,
    detect_overnight_event,
)
from backend.probability.features.session_structure import overnight_high_low
from backend.probability.outcomes.labels import label_overnight_event
from backend.probability.stats.aggregation import aggregate_boolean_cells
from backend.probability.studies import registry as studies_registry
import backend.probability.studies  # noqa: F401 — registers Study A

_DAY_MS = 86_400_000
_D_MINUS_1 = 10 * _DAY_MS
_D = 11 * _DAY_MS

# Overnight window default: last 8h of D-1, ending exactly at D's boundary.
_ON_BAR_1 = (_D - 60 * 60_000, {"ohlcv_5m_high": 105.5, "ohlcv_5m_low": 104.5})
_ON_BAR_2 = (_D - 30 * 60_000, {"ohlcv_5m_high": 106.0, "ohlcv_5m_low": 104.0})
_ON_SNAPSHOTS = [_ON_BAR_1, _ON_BAR_2]
# ONH = 106.0, ONL = 104.0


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


class TestClassifyOpenVsOvernightRange:
    def test_above_onh(self) -> None:
        ctx = classify_open_vs_overnight_range(107.0, onh=106.0, onl=104.0)
        assert ctx == specs_phase1.OPENING_VS_ON_ABOVE_ONH

    def test_below_onl(self) -> None:
        ctx = classify_open_vs_overnight_range(103.0, onh=106.0, onl=104.0)
        assert ctx == specs_phase1.OPENING_VS_ON_BELOW_ONL

    def test_inside_range(self) -> None:
        ctx = classify_open_vs_overnight_range(105.0, onh=106.0, onl=104.0)
        assert ctx == specs_phase1.OPENING_VS_ON_INSIDE_RANGE

    def test_rejects_degenerate_range(self) -> None:
        with pytest.raises(ValueError):
            classify_open_vs_overnight_range(105.0, onh=104.0, onl=104.0)


class TestOvernightHighLowNoLookAhead:
    """The overnight window is [day_start - overnight_minutes, day_start) —
    it must NEVER include D's own (in-progress) bars."""

    def test_window_excludes_d_bars(self) -> None:
        d_snapshots_leaking = [_bar(_D + 5 * 60_000, open_=999.0, high=999.0, low=999.0, close=999.0)]
        onh, onl = overnight_high_low(_ON_SNAPSHOTS + d_snapshots_leaking, _D)
        assert onh == 106.0
        assert onl == 104.0

    def test_window_returns_none_without_coverage(self) -> None:
        onh, onl = overnight_high_low([], _D)
        assert onh is None
        assert onl is None


class TestDetectAndLabelOvernightEvent:
    def test_open_above_onh_breaks_only_onh(self) -> None:
        d_snapshots = [
            _bar(_D + 5 * 60_000, open_=107.0, high=108.0, low=106.5, close=107.5),
        ]
        event = detect_overnight_event(
            date="day-11", day_start_ms=_D, d_minus_1_snapshots=_ON_SNAPSHOTS, d_snapshots=d_snapshots
        )
        assert event is not None
        assert event.opening_vs_on == specs_phase1.OPENING_VS_ON_ABOVE_ONH
        assert event.onh == 106.0
        assert event.onl == 104.0
        assert event.break_onh_ts_ms == _D + 5 * 60_000
        assert event.break_onl_ts_ms is None

        labels = label_overnight_event(event, d_snapshots)
        assert labels.break_at_least_one_on_extreme is True
        assert labels.break_only_one_on_extreme is True
        assert labels.break_both_on_extremes is False
        assert labels.failed_onl_touch_onh is False
        assert labels.failed_onh_touch_onl is False
        assert labels.mfe_bps is not None and labels.mae_bps is not None

    def test_failed_onl_then_touch_onh(self) -> None:
        d_snapshots = [
            _bar(_D + 5 * 60_000, open_=105.0, high=105.5, low=104.5, close=105.0),  # INSIDE
            _bar(_D + 10 * 60_000, open_=105.0, high=105.5, low=103.5, close=104.0),  # breaks ONL
            _bar(_D + 15 * 60_000, open_=104.0, high=107.0, low=103.8, close=106.5),  # breaks ONH later
        ]
        event = detect_overnight_event(
            date="day-11", day_start_ms=_D, d_minus_1_snapshots=_ON_SNAPSHOTS, d_snapshots=d_snapshots
        )
        assert event is not None
        assert event.break_onl_ts_ms == _D + 10 * 60_000
        assert event.break_onh_ts_ms == _D + 15 * 60_000

        labels = label_overnight_event(event, d_snapshots)
        assert labels.break_both_on_extremes is True
        assert labels.break_only_one_on_extreme is False
        assert labels.failed_onl_touch_onh is True
        assert labels.failed_onh_touch_onl is False

    def test_returns_none_without_prior_overnight_coverage(self) -> None:
        d_snapshots = [_bar(_D + 5 * 60_000, open_=107.0, high=108.0, low=106.5, close=107.5)]
        event = detect_overnight_event(
            date="day-11", day_start_ms=_D, d_minus_1_snapshots=[], d_snapshots=d_snapshots
        )
        assert event is None

    def test_returns_none_without_d_snapshots(self) -> None:
        event = detect_overnight_event(
            date="day-11", day_start_ms=_D, d_minus_1_snapshots=_ON_SNAPSHOTS, d_snapshots=[]
        )
        assert event is None


class TestStudyARegistration:
    def test_study_a_is_registered_under_id_a(self) -> None:
        study = studies_registry.get_study("A")
        assert study is not None
        assert study.family == "A"
        assert study.min_n == 50


class TestAggregateBooleanCells:
    def _record(self, i: int) -> tuple:
        day_start_ms = _D + i * _DAY_MS
        # ON snapshots shifted by the SAME +i*_DAY_MS offset as `day_start_ms`
        # — the overnight window is relative to `day_start_ms`, so a fixed
        # `_ON_SNAPSHOTS` (anchored at the original `_D`) would fall outside
        # a shifted day's window (JD Round 1 FIX 4 boundary-proximity check
        # made this mismatch newly visible: previously an out-of-window ON
        # simply produced a degenerate onh/onl that still happened to work
        # by coincidence of this fixture's specific numbers).
        on_snapshots = [
            (ts + i * _DAY_MS, values) for ts, values in _ON_SNAPSHOTS
        ]
        d_snapshots = [
            _bar(day_start_ms + 5 * 60_000, open_=107.0, high=108.0, low=106.5, close=107.5),
        ]
        event = detect_overnight_event(
            date=f"day-{i}", day_start_ms=day_start_ms, d_minus_1_snapshots=on_snapshots,
            d_snapshots=d_snapshots,
        )
        assert event is not None
        labels = label_overnight_event(event, d_snapshots)
        return (
            {"opening_vs_on": event.opening_vs_on},
            {k: getattr(labels, k) for k in specs_phase1.OVERNIGHT_OUTCOME_KEYS},
            {"mfe": labels.mfe_bps, "mae": labels.mae_bps, "ttt": labels.time_to_first_touch_min},
            {},
        )

    def test_sufficient_sample_renders_full_stats(self) -> None:
        records = [self._record(i) for i in range(60)]
        cells = aggregate_boolean_cells(
            records, outcome_keys=specs_phase1.OVERNIGHT_OUTCOME_KEYS, min_n=50
        )
        cell_key = "ABOVE_ONH::break_only_one_on_extreme"
        matching = [c for c in cells if c.cell_key == cell_key]
        assert len(matching) == 1
        cell = matching[0]
        assert cell.status == "OK"
        assert cell.n == 60
        assert cell.outcomes.p_hat == 1.0
        assert cell.outcomes.method == "wilson"

    def test_below_min_n_cell_is_insufficient_data(self) -> None:
        records = [self._record(i) for i in range(5)]
        cells = aggregate_boolean_cells(
            records, outcome_keys=specs_phase1.OVERNIGHT_OUTCOME_KEYS, min_n=50
        )
        cell_key = "ABOVE_ONH::break_only_one_on_extreme"
        matching = [c for c in cells if c.cell_key == cell_key]
        assert len(matching) == 1
        cell = matching[0]
        assert cell.status == "INSUFFICIENT_DATA"
        assert cell.outcomes.p_hat is None
        assert cell.n == 5


class TestStudyADeterministicBuild:
    """spec.md 'Deterministic Book Rebuild' — same range/config/seed twice
    must produce a byte-identical book. Monkeypatches
    `runner._load_day_snapshots` directly (module-level function) so the
    default-venv suite never touches the lazy `backend_nautilus` cache
    import chain (Batch 5 hard constraint)."""

    _D_STR = "2026-02-02"
    _D_MINUS_1_STR = "2026-02-01"

    def _fake_load_day_snapshots(self, date_str: str, *, symbol: str, cache_dir) -> list:
        day_start_ms = date_str_to_day_start_ms(self._D_STR)
        if date_str == self._D_MINUS_1_STR:
            return [
                (day_start_ms - 60 * 60_000, {"ohlcv_5m_high": 105.5, "ohlcv_5m_low": 104.5}),
                (day_start_ms - 30 * 60_000, {"ohlcv_5m_high": 106.0, "ohlcv_5m_low": 104.0}),
            ]
        if date_str == self._D_STR:
            return [
                (
                    day_start_ms + 5 * 60_000,
                    {
                        "ohlcv_5m_open": 107.0, "ohlcv_5m_high": 108.0,
                        "ohlcv_5m_low": 106.5, "ohlcv_5m_close": 107.5,
                    },
                ),
            ]
        return []

    def test_two_rebuilds_are_byte_identical(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(runner, "_load_day_snapshots", self._fake_load_day_snapshots)
        kwargs = dict(
            study_id="A", date_from=self._D_STR, date_to=self._D_STR, seed=1, min_n=1,
            source="cache",
        )

        book_a = runner.build_book(**kwargs)
        book_b = runner.build_book(**kwargs)

        assert book_a.to_dict() == book_b.to_dict()
        assert book_a.book_id == book_b.book_id
        matching = [c for c in book_a.cells if c.cell_key == "ABOVE_ONH::break_only_one_on_extreme"]
        assert len(matching) == 1
        assert matching[0].status == "OK"
        assert matching[0].n == 1
