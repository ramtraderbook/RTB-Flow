"""Study B (prior-day Value Area) — vertical slice tests.

Covers spec.md "Study B — Prior-Day Value Area (Primary)" scenarios:
"Opening context maps to outcome cells" and "Confirmation stratum narrows
the cell", plus the underlying `events/detector.py`/`outcomes/labels.py`
building blocks. Synthetic dict-shaped snapshot fixtures throughout — same
`(timestamp_ms, values)` shape as `test_probability_no_lookahead.py`,
WITHOUT importing `nautilus_trader` (design.md §6 test-strategy row).
"""
from __future__ import annotations

import pytest

from backend.probability import runner
from backend.probability.calendar import date_str_to_day_start_ms
from backend.probability.events.detector import classify_opening_context, detect_day_event
from backend.probability.events.specs_phase1 import (
    OPENING_CONTEXT_ABOVE_PRIOR_VAH,
    OPENING_CONTEXT_BELOW_PRIOR_VAL,
    OPENING_CONTEXT_INSIDE_PRIOR_RANGE,
    OPENING_CONTEXT_INSIDE_PRIOR_VA,
)
from backend.probability.outcomes.labels import label_day_event
from backend.probability.runner import aggregate_cells
from backend.probability.studies import registry as studies_registry
from backend.probability.types import ProbabilityBook
import backend.probability.studies  # noqa: F401 — registers Study B

_DAY_MS = 86_400_000
_D_MINUS_1 = 10 * _DAY_MS
_D = 11 * _DAY_MS

# D-1's finalized VP: VAH=100, VAL=90, VPOC=95 (from the no-look-ahead fixture).
_PRIOR_VP_SNAPSHOT = (
    _D_MINUS_1 + 23 * 60 * 60_000,
    {"vah_1D": 100.0, "val_1D": 90.0, "vpoc_1D": 95.0},
)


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


class TestClassifyOpeningContext:
    def test_above_vah(self) -> None:
        ctx = classify_opening_context(105.0, prior_vah=100.0, prior_val=90.0, prior_vpoc=95.0)
        assert ctx == OPENING_CONTEXT_ABOVE_PRIOR_VAH

    def test_below_val(self) -> None:
        ctx = classify_opening_context(85.0, prior_vah=100.0, prior_val=90.0, prior_vpoc=95.0)
        assert ctx == OPENING_CONTEXT_BELOW_PRIOR_VAL

    def test_inside_va_core_near_vpoc(self) -> None:
        ctx = classify_opening_context(95.5, prior_vah=100.0, prior_val=90.0, prior_vpoc=95.0)
        assert ctx == OPENING_CONTEXT_INSIDE_PRIOR_VA

    def test_inside_prior_range_edge_of_va(self) -> None:
        # Near VAH edge (99), far from VPOC (95) relative to the VA half-width.
        ctx = classify_opening_context(99.0, prior_vah=100.0, prior_val=90.0, prior_vpoc=95.0)
        assert ctx == OPENING_CONTEXT_INSIDE_PRIOR_RANGE

    def test_rejects_degenerate_value_area(self) -> None:
        with pytest.raises(ValueError):
            classify_opening_context(95.0, prior_vah=90.0, prior_val=90.0, prior_vpoc=90.0)


class TestDetectAndLabelDayEvent:
    def test_open_above_vah_breaks_only_vah(self) -> None:
        d_snapshots = [
            _bar(_D + 5 * 60_000, open_=105.0, high=106.0, low=104.5, close=105.5),
            _bar(_D + 10 * 60_000, open_=105.5, high=107.0, low=105.0, close=106.5),
        ]

        event = detect_day_event(
            date="day-11", d_minus_1_snapshots=[_PRIOR_VP_SNAPSHOT], d_snapshots=d_snapshots
        )
        assert event is not None
        assert event.opening_context == OPENING_CONTEXT_ABOVE_PRIOR_VAH
        assert event.open_price == 105.0
        # Already above VAH at open -> "breaks" VAH on the very first bar.
        assert event.break_vah_ts_ms == _D + 5 * 60_000
        assert event.break_val_ts_ms is None

        labels = label_day_event(event, d_snapshots)
        assert labels.break_only_one_va_extreme is True
        assert labels.break_both is False
        assert labels.walks_va_end_to_end is False
        assert labels.mfe_bps is not None and labels.mae_bps is not None

    def test_walk_end_to_end_breaks_both_and_closes_past_opposite_extreme(self) -> None:
        d_snapshots = [
            _bar(_D + 5 * 60_000, open_=95.0, high=95.5, low=94.5, close=95.0),   # opens INSIDE_VA
            _bar(_D + 10 * 60_000, open_=95.0, high=101.0, low=95.0, close=100.5),  # breaks VAH
            _bar(_D + 15 * 60_000, open_=100.5, high=101.0, low=88.0, close=88.5),  # breaks VAL, closes < VAL
        ]

        event = detect_day_event(
            date="day-11", d_minus_1_snapshots=[_PRIOR_VP_SNAPSHOT], d_snapshots=d_snapshots
        )
        assert event is not None
        assert event.opening_context == OPENING_CONTEXT_INSIDE_PRIOR_VA
        assert event.break_vah_ts_ms == _D + 10 * 60_000
        assert event.break_val_ts_ms == _D + 15 * 60_000

        labels = label_day_event(event, d_snapshots)
        assert labels.break_both is True
        assert labels.break_only_one_va_extreme is False
        assert labels.walks_va_end_to_end is True

    def test_returns_none_without_prior_vp(self) -> None:
        d_snapshots = [_bar(_D + 5 * 60_000, open_=105.0, high=106.0, low=104.5, close=105.5)]
        event = detect_day_event(date="day-11", d_minus_1_snapshots=[], d_snapshots=d_snapshots)
        assert event is None

    def test_returns_none_without_d_snapshots(self) -> None:
        event = detect_day_event(
            date="day-11", d_minus_1_snapshots=[_PRIOR_VP_SNAPSHOT], d_snapshots=[]
        )
        assert event is None

    def test_boundary_gap_at_day_start_skips_the_day(self) -> None:
        """JD Round 1 FIX 4 — a REAL `YYYY-MM-DD` date whose earliest
        d_snapshot lands well after the true UTC day-start boundary (a
        cache gap at day-start) must be skipped, never mistaken for the
        day's real open."""
        real_date = "2026-03-05"
        day_start_ms = date_str_to_day_start_ms(real_date)
        d_snapshots_late = [
            _bar(day_start_ms + 30 * 60_000, open_=105.0, high=106.0, low=104.5, close=105.5),
        ]
        event = detect_day_event(
            date=real_date, d_minus_1_snapshots=[_PRIOR_VP_SNAPSHOT], d_snapshots=d_snapshots_late
        )
        assert event is None

    def test_boundary_within_tolerance_still_detects(self) -> None:
        real_date = "2026-03-05"
        day_start_ms = date_str_to_day_start_ms(real_date)
        d_snapshots_ok = [
            _bar(day_start_ms + 5 * 60_000, open_=105.0, high=106.0, low=104.5, close=105.5),
        ]
        event = detect_day_event(
            date=real_date, d_minus_1_snapshots=[_PRIOR_VP_SNAPSHOT], d_snapshots=d_snapshots_ok
        )
        assert event is not None


class TestStudyBRegistration:
    def test_study_b_is_registered_under_id_b(self) -> None:
        study = studies_registry.get_study("B")
        assert study is not None
        assert study.family == "B"
        assert study.min_n == 50


class TestOpeningContextMapsToOutcomeCells:
    """spec.md 'Study B' Scenario: 'Opening context maps to outcome cells'."""

    def _above_vah_break_only_one_event_and_labels(self, i: int):
        d_snapshots = [
            _bar(_D + i * _DAY_MS + 5 * 60_000, open_=105.0, high=106.0, low=104.5, close=105.5),
        ]
        event = detect_day_event(
            date=f"day-{i}", d_minus_1_snapshots=[_PRIOR_VP_SNAPSHOT], d_snapshots=d_snapshots
        )
        assert event is not None
        labels = label_day_event(event, d_snapshots)
        return event, labels

    def test_sufficient_sample_renders_full_stats(self) -> None:
        events_and_labels = []
        for i in range(60):  # >= default min_n=50
            event, labels = self._above_vah_break_only_one_event_and_labels(i)
            events_and_labels.append((event, labels, {"volume_z_bucket": None}))

        cells = aggregate_cells(events_and_labels, min_n=50)
        cell_key = "ABOVE_PRIOR_VAH::break_only_one_va_extreme"
        matching = [c for c in cells if c.cell_key == cell_key]
        assert len(matching) == 1
        cell = matching[0]
        assert cell.status == "OK"
        assert cell.n == 60
        assert cell.outcomes.p_hat == 1.0
        assert cell.outcomes.method == "wilson"
        assert cell.outcomes.ci_low is not None and cell.outcomes.ci_high is not None

    def test_below_min_n_cell_is_insufficient_data(self) -> None:
        events_and_labels = []
        for i in range(5):  # well under min_n=50
            event, labels = self._above_vah_break_only_one_event_and_labels(i)
            events_and_labels.append((event, labels, {"volume_z_bucket": None}))

        cells = aggregate_cells(events_and_labels, min_n=50)
        cell_key = "ABOVE_PRIOR_VAH::break_only_one_va_extreme"
        matching = [c for c in cells if c.cell_key == cell_key]
        assert len(matching) == 1
        cell = matching[0]
        assert cell.status == "INSUFFICIENT_DATA"
        assert cell.outcomes.p_hat is None
        assert cell.n == 5

    def test_below_min_n_cell_never_publishes_descriptives(self) -> None:
        """JD Round 1 FIX 5: a sub-threshold cell must null descriptives
        too, not just the Wilson stats — false precision either way."""
        events_and_labels = []
        for i in range(5):  # well under min_n=50
            event, labels = self._above_vah_break_only_one_event_and_labels(i)
            events_and_labels.append((event, labels, {"volume_z_bucket": None}))

        cells = aggregate_cells(events_and_labels, min_n=50)
        cell = next(c for c in cells if c.cell_key == "ABOVE_PRIOR_VAH::break_only_one_va_extreme")
        assert cell.descriptives.mfe_bps is None
        assert cell.descriptives.mae_bps is None
        assert cell.descriptives.time_to_touch_min is None

    def test_coverage_not_ok_downgrades_ok_cell_to_degraded(self) -> None:
        """JD Round 1 FIX 4: `coverage_ok=False` (gappy/skipped date-range
        coverage) downgrades an otherwise-OK cell to DEGRADED, never a
        confident OK over a gappy slice of the requested range."""
        events_and_labels = []
        for i in range(60):  # >= default min_n=50
            event, labels = self._above_vah_break_only_one_event_and_labels(i)
            events_and_labels.append((event, labels, {"volume_z_bucket": None}))

        cells = aggregate_cells(events_and_labels, min_n=50, coverage_ok=False)
        cell = next(c for c in cells if c.cell_key == "ABOVE_PRIOR_VAH::break_only_one_va_extreme")
        assert cell.status == "DEGRADED"
        assert cell.outcomes.p_hat == 1.0  # stats still computed, just flagged


class TestConfirmationStratumNarrowsTheCell:
    """spec.md 'Study B' Scenario: 'Confirmation stratum narrows the cell'."""

    def test_volume_z_bucket_creates_a_separate_cell(self) -> None:
        d_snapshots = [
            _bar(_D + 5 * 60_000, open_=105.0, high=106.0, low=104.5, close=105.5),
        ]
        event = detect_day_event(
            date="day-x", d_minus_1_snapshots=[_PRIOR_VP_SNAPSHOT], d_snapshots=d_snapshots
        )
        assert event is not None
        labels = label_day_event(event, d_snapshots)

        events_and_labels = [
            (event, labels, {"volume_z_bucket": "high"}) for _ in range(50)
        ] + [
            (event, labels, {"volume_z_bucket": None}) for _ in range(50)
        ]

        cells = aggregate_cells(events_and_labels, min_n=50)
        cell_keys = {c.cell_key for c in cells}

        # Base (unstratified) cell always present...
        assert "ABOVE_PRIOR_VAH::break_only_one_va_extreme" in cell_keys
        # ...PLUS a separate, narrower cell for the volume_z="high" stratum.
        assert "ABOVE_PRIOR_VAH::break_only_one_va_extreme::volume_z=high" in cell_keys

        base_cell = next(
            c for c in cells if c.cell_key == "ABOVE_PRIOR_VAH::break_only_one_va_extreme"
        )
        strat_cell = next(
            c
            for c in cells
            if c.cell_key == "ABOVE_PRIOR_VAH::break_only_one_va_extreme::volume_z=high"
        )
        # Base cell aggregates ALL 100 events; the stratum only its 50.
        assert base_cell.n == 100
        assert strat_cell.n == 50
        assert strat_cell.filters["volume_z_bucket"] == "high"


class TestCoverageOkHelper:
    """JD Round 1 FIX 4 — `runner._coverage_ok`: the skip-ratio signal that
    downgrades a book's OK cells to DEGRADED when a large fraction of the
    requested date range had to be skipped for INSUFFICIENT_DATA."""

    def test_ok_when_no_dates(self) -> None:
        assert runner._coverage_ok([], []) is True

    def test_ok_when_no_skips(self) -> None:
        assert runner._coverage_ok([], ["2026-01-01", "2026-01-02"]) is True

    def test_ok_at_exactly_the_threshold(self) -> None:
        dates = [f"2026-01-{d:02d}" for d in range(1, 11)]  # 10 dates
        assert runner._coverage_ok(dates[:2], dates) is True  # 20% == threshold

    def test_degraded_above_the_threshold(self) -> None:
        dates = [f"2026-01-{d:02d}" for d in range(1, 11)]  # 10 dates
        assert runner._coverage_ok(dates[:3], dates) is False  # 30% > threshold


class TestResolveLivePriorDayVp:
    """JD Round 1 CRITICAL FIX 1 — `runner._resolve_live_prior_day_vp`
    (wired into `build_book()`'s `ProbabilityBook.live_prior_day_vp`)."""

    def test_resolves_finalized_va_of_date_to(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def _fake_load_day_snapshots(date_str, *, symbol, cache_dir):
            if date_str == "2026-03-05":
                day_start = date_str_to_day_start_ms("2026-03-05")
                return [(day_start + 23 * 60 * 60_000, {"vah_1D": 100.0, "val_1D": 90.0, "vpoc_1D": 95.0})]
            return []

        monkeypatch.setattr(runner, "_load_day_snapshots", _fake_load_day_snapshots)
        live_vp = runner._resolve_live_prior_day_vp(
            "2026-03-05", symbol="btcusdt", cache_dir=None, data_dir="__nonexistent_data_dir__"
        )
        assert live_vp is not None
        assert live_vp.vah == 100.0
        assert live_vp.val == 90.0
        assert live_vp.vpoc == 95.0
        assert live_vp.source_date == "2026-03-05"


class TestFeatureHashIsSourceAware:
    """JD Round 2 FIX R2-7: `source="klines"` structurally never touches
    the Cribado cache — Study B's `feature_hash` must not claim the
    order-flow confirmation keys (`volume_5m_zscore`/`delta_history_5m`)
    that mode can never satisfy."""

    def test_klines_mode_excludes_order_flow_keys(self) -> None:
        klines_hash = runner._compute_feature_hash("B", "klines")
        cache_hash = runner._compute_feature_hash("B", "cache")
        flow_hash = runner._compute_feature_hash("B", "klines+flow")
        assert klines_hash != cache_hash
        # "klines+flow" MAY include the order-flow keys (optional enrichment
        # when a day is also cached) — same feature contract as "cache".
        assert flow_hash == cache_hash

    def test_non_b_studies_are_unaffected_by_source(self) -> None:
        for study_id in ("A", "C", "D", "E"):
            assert runner._compute_feature_hash(study_id, "klines") == runner._compute_feature_hash(
                study_id, "cache"
            )

    def test_none_without_data(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from backend.probability.features import volume_profile

        monkeypatch.setattr(runner, "_load_day_snapshots", lambda *a, **k: [])
        # `_resolve_d_minus_1_snapshots`'s klines-fallback path
        # (`resolve_prior_day_vp_levels`) does its OWN independent cache
        # lookup (bypasses `runner._load_day_snapshots`) — force it
        # unavailable too so this test genuinely exercises "no data at all",
        # regardless of whatever real Cribado cache the test venv has.
        monkeypatch.setattr(
            volume_profile, "resolve_prior_day_vp_levels",
            lambda *a, **k: volume_profile.FeatureResult.unavailable(),
        )
        live_vp = runner._resolve_live_prior_day_vp(
            "2026-03-05", symbol="btcusdt", cache_dir=None, data_dir="__nonexistent_data_dir__"
        )
        assert live_vp is None

    def test_build_book_stores_live_prior_day_vp(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """End-to-end: `build_book()` wires `_resolve_live_prior_day_vp`
        into the returned `ProbabilityBook`, and it round-trips through
        `to_dict()`/`from_dict()`."""
        _D_STR = "2026-03-05"

        def _fake_load_day_snapshots(date_str, *, symbol, cache_dir):
            day_start = date_str_to_day_start_ms(_D_STR)
            if date_str == _D_STR:
                return [
                    (day_start + 23 * 60 * 60_000, {"vah_1D": 100.0, "val_1D": 90.0, "vpoc_1D": 95.0}),
                ]
            return []

        monkeypatch.setattr(runner, "_load_day_snapshots", _fake_load_day_snapshots)
        book = runner.build_book(
            study_id="B", date_from=_D_STR, date_to=_D_STR, seed=1, min_n=1,
            data_dir="__nonexistent_data_dir__", source="cache",
        )
        assert book.live_prior_day_vp is not None
        assert book.live_prior_day_vp.source_date == _D_STR
        assert book.live_prior_day_vp.vah == 100.0

        round_tripped = ProbabilityBook.from_dict(book.to_dict())
        assert round_tripped.live_prior_day_vp == book.live_prior_day_vp
