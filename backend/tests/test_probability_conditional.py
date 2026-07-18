"""Dynamic/sequential (CONDITIONAL) probabilities — change:
spe-dynamic-conditional-probabilities.

Covers: `outcomes/conditional_labels.py::resolve_two_extreme_conditional`
(no-look-ahead + tie/no-event honesty), `stats/conditional.py::
aggregate_conditional_cells` (Wilson-CI aggregation, min_n gate,
determinism, cell_key convention), Study A/B/C's conditional-cell mining
wired into `runner.py`, the crafted-fixture proof that the ONL-first->ONH
conditional P̂ is LOWER than the unconditional touch-ONH rate, and
`live_context.py`'s live conditional-cell selection hook.

Synthetic dict-shaped snapshot fixtures throughout — same
`(timestamp_ms, values)` shape as every other probability test file,
WITHOUT importing `nautilus_trader`.
"""
from __future__ import annotations

import pytest

from backend.probability import runner
from backend.probability.calendar import date_str_to_day_start_ms
from backend.probability.events import specs_phase1
from backend.probability.events.detector import (
    detect_day_event,
    detect_initial_balance_event,
    detect_overnight_event,
)
from backend.probability.live_context import (
    LiveContext,
    classify_live_context,
    match_conditional_scenarios,
)
from backend.probability.outcomes.conditional_labels import (
    ConditionalTouch,
    resolve_two_extreme_conditional,
)
from backend.probability.outcomes.labels import (
    label_day_event,
    label_initial_balance_event,
    label_overnight_event,
)
from backend.probability.stats.conditional import (
    ConditionalRecord,
    UnconditionalRecord,
    aggregate_conditional_cells,
    aggregate_unconditional_same_outcome,
)
from backend.probability.types import (
    Cell,
    CellDescriptives,
    OutcomeStats,
    PriorDayVP,
    ProbabilityBook,
)
import backend.probability.studies  # noqa: F401 — registers every study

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


# ── resolve_two_extreme_conditional — no-look-ahead + honesty ───────────

class TestResolveTwoExtremeConditional:
    def test_a_first_then_b_touched_later(self) -> None:
        touch = resolve_two_extreme_conditional(
            ts_a=1_000, ts_b=5_000,
            precondition_a_first="a_first", precondition_b_first="b_first",
            outcome_touch_b="touch_b", outcome_touch_a="touch_a",
        )
        assert touch == ConditionalTouch(
            precondition="a_first", outcome_key="touch_b", success=True,
            time_to_touch_min=(5_000 - 1_000) / 60_000.0,
        )
        # No-look-ahead: the outcome ts is STRICTLY after the precondition ts.
        assert touch.time_to_touch_min is not None and touch.time_to_touch_min > 0

    def test_a_first_b_never_touched_never_fabricates_a_touch(self) -> None:
        touch = resolve_two_extreme_conditional(
            ts_a=1_000, ts_b=None,
            precondition_a_first="a_first", precondition_b_first="b_first",
            outcome_touch_b="touch_b", outcome_touch_a="touch_a",
        )
        assert touch == ConditionalTouch(
            precondition="a_first", outcome_key="touch_b", success=False,
            time_to_touch_min=None,
        )

    def test_b_first_then_a_touched_later(self) -> None:
        touch = resolve_two_extreme_conditional(
            ts_a=9_000, ts_b=2_000,
            precondition_a_first="a_first", precondition_b_first="b_first",
            outcome_touch_b="touch_b", outcome_touch_a="touch_a",
        )
        assert touch is not None
        assert touch.precondition == "b_first"
        assert touch.outcome_key == "touch_a"
        assert touch.success is True
        assert touch.time_to_touch_min == pytest.approx((9_000 - 2_000) / 60_000.0)

    def test_neither_touched_is_no_event_not_missing_data(self) -> None:
        """Neither extreme fired -> no precondition -> `None` (a
        `no_event_day` for the conditional cell, callers must never
        contribute this to `n`)."""
        touch = resolve_two_extreme_conditional(
            ts_a=None, ts_b=None,
            precondition_a_first="a_first", precondition_b_first="b_first",
            outcome_touch_b="touch_b", outcome_touch_a="touch_a",
        )
        assert touch is None

    def test_same_bar_tie_is_ambiguous_never_guessed(self) -> None:
        touch = resolve_two_extreme_conditional(
            ts_a=5_000, ts_b=5_000,
            precondition_a_first="a_first", precondition_b_first="b_first",
            outcome_touch_b="touch_b", outcome_touch_a="touch_a",
        )
        assert touch is None


# ── aggregate_conditional_cells — Wilson-CI, min_n gate, determinism ────

class TestAggregateConditionalCells:
    def test_cell_key_uses_the_pipe_convention(self) -> None:
        records: list[ConditionalRecord] = [
            ("on", "onl_first", "touch_onh", True, 30.0),
        ]
        cells = aggregate_conditional_cells(records, min_n=1)
        assert len(cells) == 1
        assert cells[0].cell_key == "on|onl_first::touch_onh"
        assert cells[0].filters == {
            "context": "on", "precondition": "onl_first", "outcome_key": "touch_onh",
            "conditional": True,
        }

    def test_sufficient_sample_renders_full_stats(self) -> None:
        records: list[ConditionalRecord] = [
            ("on", "onl_first", "touch_onh", True, 30.0) for _ in range(60)
        ]
        cells = aggregate_conditional_cells(records, min_n=50)
        assert len(cells) == 1
        cell = cells[0]
        assert cell.status == "OK"
        assert cell.n == 60
        assert cell.outcomes.p_hat == 1.0
        assert cell.outcomes.method == "wilson"
        assert cell.descriptives.time_to_touch_min is not None
        # A conditional cell never claims mfe/mae — different reference frame.
        assert cell.descriptives.mfe_bps is None
        assert cell.descriptives.mae_bps is None

    def test_below_min_n_is_insufficient_data(self) -> None:
        records: list[ConditionalRecord] = [
            ("on", "onl_first", "touch_onh", True, 30.0) for _ in range(5)
        ]
        cells = aggregate_conditional_cells(records, min_n=50)
        assert cells[0].status == "INSUFFICIENT_DATA"
        assert cells[0].outcomes.p_hat is None
        assert cells[0].descriptives.time_to_touch_min is None

    def test_days_without_the_precondition_never_degrade_the_cell(self) -> None:
        """A day where the precondition never fired contributes NO record —
        `n` only ever counts days where it fired (never inflated/deflated by
        `no_event` days)."""
        records: list[ConditionalRecord] = [
            ("on", "onl_first", "touch_onh", True, 10.0),
            ("on", "onl_first", "touch_onh", False, None),
        ]
        cells = aggregate_conditional_cells(records, min_n=1)
        assert cells[0].n == 2  # only the two days where the precondition fired

    def test_coverage_not_ok_downgrades_to_degraded(self) -> None:
        records: list[ConditionalRecord] = [
            ("on", "onl_first", "touch_onh", True, 10.0) for _ in range(5)
        ]
        cells = aggregate_conditional_cells(records, min_n=1, coverage_ok=False)
        assert cells[0].status == "DEGRADED"
        assert cells[0].outcomes.p_hat == 1.0  # stats still computed, just flagged

    def test_deterministic_stable_sort(self) -> None:
        records: list[ConditionalRecord] = [
            ("va", "vah_first", "walks_end_to_end", True, None),
            ("on", "onl_first", "touch_onh", True, 10.0),
            ("ib", "up_first", "extend_0_5x", False, None),
        ]
        cells_a = aggregate_conditional_cells(records, min_n=1)
        cells_b = aggregate_conditional_cells(list(reversed(records)), min_n=1)
        assert [c.cell_key for c in cells_a] == [c.cell_key for c in cells_b]
        assert [c.to_dict() for c in cells_a] == [c.to_dict() for c in cells_b]


# ── JD C3 WARNING — Study E's code_hash blind spot ──────────────────────
# `_mine_study_e` reuses `_mine_study_c`/`_mine_study_d` DIRECTLY (own
# docstring), so a change to either study's registration module OR the
# shared conditional (sequential) machinery must bump E's own code_hash —
# matches how Studies A/B/C already hash the conditional files.

class TestStudyEHashedFilesCoverReusedModules:
    def test_study_e_hashes_study_c_and_d_modules(self) -> None:
        hashed = runner._STUDY_HASHED_FILES["E"]
        names = {p.name for p in hashed}
        assert "initial_balance.py" in names  # Study C's own registration module
        assert "gap.py" in names  # Study D's own registration module

    def test_study_e_hashes_the_conditional_machinery(self) -> None:
        hashed = runner._STUDY_HASHED_FILES["E"]
        assert runner._CONDITIONAL_LABELS_FILE in hashed
        assert runner._CONDITIONAL_STATS_FILE in hashed


# ── aggregate_unconditional_same_outcome + attach — JD C1 CRITICAL FIX ──
# The honest base for a conditional cell's "dynamic shift": SAME
# (context, outcome_key), ALL qualifying days, NO precondition filter. Never
# a cross-outcome/cross-population pairing (architecture/spe-dynamic-
# conditional-jd).

class TestAggregateUnconditionalSameOutcome:
    def test_basic_wilson_aggregation(self) -> None:
        records: list[UnconditionalRecord] = (
            [("on", "touch_onh", True) for _ in range(15)]
            + [("on", "touch_onh", False) for _ in range(5)]
        )
        out = aggregate_unconditional_same_outcome(records, min_n=1)
        summary = out[("on", "touch_onh")]
        assert summary["status"] == "OK"
        assert summary["n"] == 20
        assert summary["p_hat"] == pytest.approx(0.75)
        assert summary["ci"]["method"] == "wilson"

    def test_below_min_n_is_insufficient_data_never_fabricated(self) -> None:
        records: list[UnconditionalRecord] = [("va", "break_vah", True) for _ in range(3)]
        out = aggregate_unconditional_same_outcome(records, min_n=50)
        summary = out[("va", "break_vah")]
        assert summary["status"] == "INSUFFICIENT_DATA"
        assert summary["p_hat"] is None
        assert summary["n"] == 3

    def test_coverage_not_ok_downgrades_to_degraded(self) -> None:
        records: list[UnconditionalRecord] = [("on", "touch_onh", True) for _ in range(5)]
        out = aggregate_unconditional_same_outcome(records, min_n=1, coverage_ok=False)
        assert out[("on", "touch_onh")]["status"] == "DEGRADED"

    def test_separate_contexts_and_outcomes_never_mixed(self) -> None:
        records: list[UnconditionalRecord] = [
            ("on", "touch_onh", True),
            ("on", "touch_onl", False),
            ("va", "break_vah", True),
        ]
        out = aggregate_unconditional_same_outcome(records, min_n=1)
        assert set(out.keys()) == {("on", "touch_onh"), ("on", "touch_onl"), ("va", "break_vah")}
        assert out[("on", "touch_onh")]["n"] == 1
        assert out[("on", "touch_onl")]["n"] == 1


class TestAggregateConditionalCellsAttachesUnconditional:
    def test_matching_counterpart_is_attached_to_filters(self) -> None:
        records: list[ConditionalRecord] = [
            ("on", "onl_first", "touch_onh", True, 30.0) for _ in range(10)
        ] + [
            ("on", "onl_first", "touch_onh", False, None) for _ in range(10)
        ]
        unconditional = aggregate_unconditional_same_outcome(
            [("on", "touch_onh", True) for _ in range(30)]
            + [("on", "touch_onh", False) for _ in range(10)],
            min_n=1,
        )
        cells = aggregate_conditional_cells(records, min_n=1, unconditional=unconditional)
        cell = next(c for c in cells if c.cell_key == "on|onl_first::touch_onh")

        # Same-outcome check: the conditional (10/20 = 0.5) is a DIFFERENT
        # number from the unconditional (30/40 = 0.75) — both measure
        # `touch_onh`, never a different outcome.
        assert cell.outcomes.p_hat == pytest.approx(0.5)
        assert cell.filters["unconditional"]["p_hat"] == pytest.approx(0.75)
        assert cell.filters["unconditional"]["status"] == "OK"
        assert cell.filters["unconditional"]["n"] == 40

    def test_missing_counterpart_is_never_fabricated(self) -> None:
        records: list[ConditionalRecord] = [("on", "onl_first", "touch_onh", True, 30.0)]
        # `unconditional` map has no ("on", "touch_onh") key at all.
        cells = aggregate_conditional_cells(records, min_n=1, unconditional={})
        cell = cells[0]
        assert "unconditional" not in cell.filters

    def test_no_unconditional_kwarg_never_adds_the_key_backward_compat(self) -> None:
        records: list[ConditionalRecord] = [("on", "onl_first", "touch_onh", True, 30.0)]
        cells = aggregate_conditional_cells(records, min_n=1)
        assert "unconditional" not in cells[0].filters


# ── Study A conditional mining — end-to-end via runner.build_book ───────

_ON_BAR_1 = (_D - 60 * 60_000, {"ohlcv_5m_high": 105.5, "ohlcv_5m_low": 104.5})
_ON_BAR_2 = (_D - 30 * 60_000, {"ohlcv_5m_high": 106.0, "ohlcv_5m_low": 104.0})
_ON_SNAPSHOTS = [_ON_BAR_1, _ON_BAR_2]  # ONH=106.0, ONL=104.0


class TestStudyAConditionalCellsEndToEnd:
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
            # ONH (106.0) touched at open+5min; ONL (104.0) never touched.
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

    def test_conditional_cell_present_and_deterministic(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(runner, "_load_day_snapshots", self._fake_load_day_snapshots)
        kwargs = dict(
            study_id="A", date_from=self._D_STR, date_to=self._D_STR, seed=1, min_n=1,
            source="cache",
        )
        book_a = runner.build_book(**kwargs)
        book_b = runner.build_book(**kwargs)
        assert book_a.to_dict() == book_b.to_dict()

        cond = [c for c in book_a.cells if c.cell_key == "on|onh_first::touch_onl"]
        assert len(cond) == 1
        assert cond[0].status == "OK"
        assert cond[0].n == 1
        assert cond[0].outcomes.p_hat == 0.0  # ONL never touched
        assert cond[0].filters["conditional"] is True

        # JD C1 CRITICAL FIX — the SAME-outcome unconditional counterpart
        # (P(touch_onl) over ALL days, no precondition filter) is attached
        # onto the conditional cell's own filters, the ONLY honest base for
        # a "dynamic shift" (never a base scenario of a DIFFERENT outcome).
        assert cond[0].filters["unconditional"]["n"] == 1
        assert cond[0].filters["unconditional"]["p_hat"] == 0.0
        assert cond[0].filters["unconditional"]["status"] == "OK"

        # Base (unconditional) Study A cells are still present alongside it.
        base_keys = {c.cell_key for c in book_a.cells if not c.filters.get("conditional")}
        assert any("::" in k and "|" not in k for k in base_keys)


class TestOnlFirstConditionalIsLowerThanUnconditionalTouchRate:
    """Crafted fixture (spe-dynamic-conditional-probabilities) — the
    reference author's own example: "once ONL is touched, P(also touch ONH)
    drops because touching both same-day is rare". Proves the CONDITIONAL
    P(touch ONH | ONL-first) is strictly LOWER than the UNCONDITIONAL
    P(touch ONH at all, any order)."""

    def _event(self, i: int, *, case: str):
        day_start_ms = _D + i * _DAY_MS
        on_snapshots = [(ts + i * _DAY_MS, values) for ts, values in _ON_SNAPSHOTS]

        if case == "onh_only":
            # Breaks ONH immediately, ONL never touched.
            d_snapshots = [
                _bar(day_start_ms + 5 * 60_000, open_=107.0, high=108.0, low=106.5, close=107.5),
            ]
        elif case == "onl_first_then_onh":
            d_snapshots = [
                _bar(day_start_ms + 5 * 60_000, open_=105.0, high=105.5, low=103.5, close=104.0),
                _bar(day_start_ms + 10 * 60_000, open_=104.0, high=107.0, low=103.8, close=106.5),
            ]
        else:  # "onl_only"
            d_snapshots = [
                _bar(day_start_ms + 5 * 60_000, open_=105.0, high=105.5, low=103.5, close=104.0),
                _bar(day_start_ms + 10 * 60_000, open_=104.0, high=105.0, low=104.0, close=104.5),
            ]

        event = detect_overnight_event(
            date=f"day-{i}", day_start_ms=day_start_ms, d_minus_1_snapshots=on_snapshots,
            d_snapshots=d_snapshots,
        )
        assert event is not None
        return event

    def test_conditional_p_hat_is_lower(self) -> None:
        # 10 days: ONH only (never touches ONL).
        # 5 days: ONL first, ONH ALSO touched later.
        # 5 days: ONL first, ONH NEVER touched.
        events = (
            [self._event(i, case="onh_only") for i in range(10)]
            + [self._event(10 + i, case="onl_first_then_onh") for i in range(5)]
            + [self._event(15 + i, case="onl_only") for i in range(5)]
        )
        assert len(events) == 20

        # Unconditional "touch ONH at all, regardless of order" rate,
        # computed directly from the raw events (independent of the
        # conditional-cell machinery under test).
        unconditional_touch_onh_rate = sum(
            1 for e in events if e.break_onh_ts_ms is not None
        ) / len(events)
        assert unconditional_touch_onh_rate == pytest.approx(0.75)  # (10 + 5) / 20

        records: list[ConditionalRecord] = []
        for e in events:
            touch = resolve_two_extreme_conditional(
                ts_a=e.break_onl_ts_ms, ts_b=e.break_onh_ts_ms,
                precondition_a_first=specs_phase1.PRECONDITION_ONL_FIRST,
                precondition_b_first=specs_phase1.PRECONDITION_ONH_FIRST,
                outcome_touch_b=specs_phase1.OUTCOME_TOUCH_ONH,
                outcome_touch_a=specs_phase1.OUTCOME_TOUCH_ONL,
            )
            if touch is not None:
                records.append((
                    specs_phase1.CONDITIONAL_CONTEXT_ON, touch.precondition, touch.outcome_key,
                    touch.success, touch.time_to_touch_min,
                ))

        cells = aggregate_conditional_cells(records, min_n=1)
        cond = next(c for c in cells if c.cell_key == "on|onl_first::touch_onh")
        assert cond.n == 10  # the 10 ONL-first days
        assert cond.outcomes.p_hat == pytest.approx(0.5)  # 5/10

        assert cond.outcomes.p_hat < unconditional_touch_onh_rate


# ── Study B conditional mining — end-to-end via runner.build_book ───────

class TestStudyBConditionalCellsEndToEnd:
    _D_STR = "2026-02-02"
    _D_MINUS_1_STR = "2026-02-01"

    def _fake_load_day_snapshots(self, date_str: str, *, symbol: str, cache_dir) -> list:
        day_start_ms = date_str_to_day_start_ms(self._D_STR)
        if date_str == self._D_MINUS_1_STR:
            return [(day_start_ms - 60 * 60_000, {"vah_1D": 100.0, "val_1D": 90.0, "vpoc_1D": 95.0})]
        if date_str == self._D_STR:
            return [
                _bar(day_start_ms + 5 * 60_000, open_=95.0, high=95.5, low=94.5, close=95.0),
                _bar(day_start_ms + 10 * 60_000, open_=95.0, high=101.0, low=95.0, close=100.5),
                _bar(day_start_ms + 15 * 60_000, open_=100.5, high=101.0, low=88.0, close=88.5),
            ]
        return []

    def test_conditional_cells_present(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(runner, "_load_day_snapshots", self._fake_load_day_snapshots)
        book = runner.build_book(
            study_id="B", date_from=self._D_STR, date_to=self._D_STR, seed=1, min_n=1,
            source="cache",
        )

        break_val = next(c for c in book.cells if c.cell_key == "va|vah_first::break_val")
        assert break_val.status == "OK"
        assert break_val.outcomes.p_hat == 1.0  # VAL WAS broken after VAH
        # JD C1 CRITICAL FIX — same-outcome (break_val) unconditional
        # counterpart attached, honest base for the dynamic-shift display.
        assert break_val.filters["unconditional"]["p_hat"] == 1.0
        assert break_val.filters["unconditional"]["n"] == 1

        walks = next(c for c in book.cells if c.cell_key == "va|vah_first::walks_end_to_end")
        assert walks.status == "OK"
        assert walks.outcomes.p_hat == 1.0  # closed past VAL after breaking VAH first
        assert walks.filters["unconditional"]["p_hat"] == 1.0


# ── Study C conditional mining — end-to-end via runner.build_book ───────

class TestStudyCConditionalCellsEndToEnd:
    _D_STR = "2026-02-02"

    def _fake_load_day_snapshots(self, date_str: str, *, symbol: str, cache_dir) -> list:
        day_start_ms = date_str_to_day_start_ms(self._D_STR)
        if date_str != self._D_STR:
            return []
        return [
            _bar(day_start_ms + 5 * 60_000, open_=102.0, high=105.0, low=100.0, close=103.0),
            _bar(day_start_ms + 30 * 60_000, open_=103.0, high=106.0, low=99.0, close=101.0),
            _bar(day_start_ms + 65 * 60_000, open_=101.0, high=107.0, low=100.5, close=106.5),
            _bar(day_start_ms + 70 * 60_000, open_=106.5, high=110.0, low=106.0, close=109.5),
        ]

    def test_conditional_cells_present(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(runner, "_load_day_snapshots", self._fake_load_day_snapshots)
        book = runner.build_book(
            study_id="C", date_from=self._D_STR, date_to=self._D_STR, seed=1, min_n=1,
            source="cache",
        )

        extend_05 = next(c for c in book.cells if c.cell_key == "ib|up_first::extend_0_5x")
        assert extend_05.status == "OK"
        assert extend_05.outcomes.p_hat == 1.0
        # JD C1 CRITICAL FIX — same-outcome unconditional counterpart.
        assert extend_05.filters["unconditional"]["p_hat"] == 1.0
        assert extend_05.filters["unconditional"]["n"] == 1
        # JD C6 SUGGESTION note: a single day still renders `descriptives.
        # time_to_touch_min=None` here — `stats.descriptives.describe()`
        # honestly refuses a std/percentile over ONE sample (JD Round 1 FIX
        # 5), unrelated to this fix. The fix itself (ts no longer silently
        # discarded) is proven directly against `label_initial_balance_event`
        # in `TestInitialBalanceExtensionTouchTsPopulated` below, and via a
        # 2-day fixture in `TestStudyCConditionalTimeToTouchAcrossDays`.

        extend_10 = next(c for c in book.cells if c.cell_key == "ib|up_first::extend_1_0x")
        assert extend_10.status == "OK"
        assert extend_10.outcomes.p_hat == 0.0
        assert extend_10.filters["unconditional"]["p_hat"] == 0.0
        # Never touched -> no ts -> time_to_touch_min honestly absent.
        assert extend_10.descriptives.time_to_touch_min is None

        # `break_ib` (tautological once direction is known) is NOT among
        # the conditional outcomes.
        assert not any(
            c.filters.get("conditional") and c.filters.get("outcome_key") == "break_ib"
            for c in book.cells
        )


# ── JD C6 SUGGESTION — Study C conditional time_to_touch_min ────────────
# `label_initial_balance_event` used to compute each extension's touch ts
# via `_first_touch_of_level` and then DISCARD it (only keeping a bool).
# `runner.py`'s Study C conditional records hardcoded `time_to_touch_min=
# None` as a consequence. The fix retains the ts on `labels.
# extension_touch_ts_ms` and `runner.py` now derives `time_to_touch_min`
# from it (precondition ts -> outcome ts), consistent with Studies A/B.

class TestInitialBalanceExtensionTouchTsPopulated:
    def test_extension_touch_ts_ms_populated_when_touched(self) -> None:
        day_start_ms = date_str_to_day_start_ms("2026-03-05")
        d_snapshots = [
            _bar(day_start_ms + 5 * 60_000, open_=102.0, high=105.0, low=100.0, close=103.0),
            _bar(day_start_ms + 30 * 60_000, open_=103.0, high=106.0, low=99.0, close=101.0),
            _bar(day_start_ms + 65 * 60_000, open_=101.0, high=107.0, low=100.5, close=106.5),
            _bar(day_start_ms + 70 * 60_000, open_=106.5, high=110.0, low=106.0, close=109.5),
        ]
        event = detect_initial_balance_event(
            date="2026-03-05", day_start_ms=day_start_ms, d_snapshots=d_snapshots,
        )
        assert event is not None
        labels = label_initial_balance_event(event, d_snapshots)

        assert labels.direction == "up"
        assert labels.extend_0_5x is True
        # The level was touched at the 70min bar — the ts is retained, not
        # discarded (previously only `extend_0_5x=True` survived).
        assert labels.extension_touch_ts_ms["extend_0_5x"] == day_start_ms + 70 * 60_000

        assert labels.extend_1_0x is False
        assert labels.extension_touch_ts_ms["extend_1_0x"] is None  # never touched -> no ts

    def test_extension_touch_ts_ms_all_none_when_no_direction(self) -> None:
        day_start_ms = date_str_to_day_start_ms("2026-03-05")
        # IB never breaks either extreme after the IB window -> no direction.
        d_snapshots = [
            _bar(day_start_ms + 5 * 60_000, open_=102.0, high=105.0, low=100.0, close=103.0),
            _bar(day_start_ms + 65 * 60_000, open_=103.0, high=104.0, low=101.0, close=102.5),
        ]
        event = detect_initial_balance_event(
            date="2026-03-05", day_start_ms=day_start_ms, d_snapshots=d_snapshots,
        )
        assert event is not None
        labels = label_initial_balance_event(event, d_snapshots)
        assert labels.direction is None
        assert all(ts is None for ts in labels.extension_touch_ts_ms.values())


class TestStudyCConditionalTimeToTouchAcrossDays:
    """A 2-day fixture (both IB-up-first) so `stats.descriptives.describe()`
    has >=2 samples and actually renders a `time_to_touch_min` mean (single-
    sample days honestly render `None` — JD Round 1 FIX 5, unrelated to this
    fix; see the note in `TestStudyCConditionalCellsEndToEnd`)."""

    _D1_STR = "2026-03-05"
    _D2_STR = "2026-03-06"

    def _fake_load_day_snapshots(self, date_str: str, *, symbol: str, cache_dir) -> list:
        if date_str == self._D1_STR:
            day_start_ms = date_str_to_day_start_ms(self._D1_STR)
            return [
                _bar(day_start_ms + 5 * 60_000, open_=102.0, high=105.0, low=100.0, close=103.0),
                _bar(day_start_ms + 30 * 60_000, open_=103.0, high=106.0, low=99.0, close=101.0),
                _bar(day_start_ms + 65 * 60_000, open_=101.0, high=107.0, low=100.5, close=106.5),
                _bar(day_start_ms + 70 * 60_000, open_=106.5, high=110.0, low=106.0, close=109.5),
            ]
        if date_str == self._D2_STR:
            day_start_ms = date_str_to_day_start_ms(self._D2_STR)
            return [
                _bar(day_start_ms + 5 * 60_000, open_=102.0, high=105.0, low=100.0, close=103.0),
                _bar(day_start_ms + 30 * 60_000, open_=103.0, high=106.0, low=99.0, close=101.0),
                _bar(day_start_ms + 65 * 60_000, open_=101.0, high=107.0, low=100.5, close=106.5),
                # Touches the 0.5x extension 15min after the up-break here
                # (vs 5min on D1) -> a genuine two-sample time_to_touch_min.
                _bar(day_start_ms + 80 * 60_000, open_=106.5, high=110.0, low=106.0, close=109.5),
            ]
        return []

    def test_time_to_touch_min_reflects_two_distinct_samples(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(runner, "_load_day_snapshots", self._fake_load_day_snapshots)
        book = runner.build_book(
            study_id="C", date_from=self._D1_STR, date_to=self._D2_STR, seed=1, min_n=1,
            source="cache",
        )
        extend_05 = next(c for c in book.cells if c.cell_key == "ib|up_first::extend_0_5x")
        assert extend_05.n == 2
        assert extend_05.outcomes.p_hat == 1.0
        assert extend_05.descriptives.time_to_touch_min is not None
        # D1: touched 5min after break (70-65). D2: touched 15min after
        # break (80-65). Mean = 10.0 — proves the ts survives per-day, never
        # a fabricated/hardcoded value.
        assert extend_05.descriptives.time_to_touch_min.mean == pytest.approx(10.0)


# ── live_context.py — conditional-cell live selection hook ──────────────

def _make_book_with_cell(
    *, study_id: str, cell: Cell, live_prior_day_vp: PriorDayVP | None = None
) -> ProbabilityBook:
    return ProbabilityBook(
        book_id=f"{study_id}__test",
        study_id=study_id,
        study_version="1.0.0",
        symbol="BTCUSDT",
        built_at="2026-04-01T23:59:59+00:00",
        data_range="2026-04-01_2026-04-01",
        code_hash="deadbeef",
        feature_hash="deadbeef",
        calendar_config={},
        min_n=1,
        cells=[cell],
        live_prior_day_vp=live_prior_day_vp,
    )


def _conditional_cell(
    *, context: str, precondition: str, outcome_key: str, p_hat: float,
    unconditional: dict | None = None,
) -> Cell:
    filters = {
        "context": context, "precondition": precondition, "outcome_key": outcome_key,
        "conditional": True,
    }
    if unconditional is not None:
        filters["unconditional"] = unconditional
    return Cell(
        cell_key=f"{context}|{precondition}::{outcome_key}",
        filters=filters,
        n=10,
        outcomes=OutcomeStats(p_hat=p_hat, ci_low=0.1, ci_high=0.9, method="wilson", n_success=5),
        descriptives=CellDescriptives.empty(),
        status="OK",
    )


class TestLiveContextConditionalSelection:
    _NOW_MS = date_str_to_day_start_ms("2026-04-02") + 12 * 3_600_000  # noon UTC, D-1=04-01

    def _prior_day_book(self) -> ProbabilityBook:
        vp = PriorDayVP(vah=100.0, val=90.0, vpoc=95.0, source_date="2026-04-01")
        return _make_book_with_cell(
            study_id="B",
            cell=Cell(
                cell_key="INSIDE_PRIOR_VA::break_both", filters={"opening_context": "INSIDE_PRIOR_VA"},
                n=1, outcomes=OutcomeStats.insufficient(), descriptives=CellDescriptives.empty(),
                status="INSUFFICIENT_DATA",
            ),
            live_prior_day_vp=vp,
        )

    def _classify(self, *, today_high: float | None, today_low: float | None) -> LiveContext:
        return classify_live_context(
            symbol="BTCUSDT",
            is_stale=False,
            price=105.0,
            general_values={
                "price_prev_high_daily": 106.0,
                "price_prev_low_daily": 104.0,
                "price_high_daily": today_high,
                "price_low_daily": today_low,
            },
            orderflow_values={},
            prior_day_book=self._prior_day_book(),
            now_ms=self._NOW_MS,
        )

    def test_selects_the_matching_conditional_cell_when_onl_fired(self) -> None:
        context = self._classify(today_high=105.9, today_low=103.5)  # ONL touched, ONH not
        assert context.degraded is False
        assert context.on_precondition == "onl_first"

        unconditional_summary = {
            "p_hat": 0.75, "n": 40, "ci": {"low": 0.6, "high": 0.85, "method": "wilson"},
            "status": "OK",
        }
        book_a = _make_book_with_cell(
            study_id="A",
            cell=_conditional_cell(
                context="on", precondition="onl_first", outcome_key="touch_onh", p_hat=0.5,
                unconditional=unconditional_summary,
            ),
        )
        matched = match_conditional_scenarios(context, book_a)
        assert len(matched) == 1
        assert matched[0]["cell_key"] == "on|onl_first::touch_onh"
        assert matched[0]["p_hat"] == 0.5
        assert matched[0]["status"] == "OK"
        # JD C1 CRITICAL FIX — the same-outcome unconditional counterpart
        # flows through `_cell_summary` to the live-scenarios wire shape,
        # the ONLY honest base the frontend may pair this shift against.
        assert matched[0]["unconditional"] == unconditional_summary
        # JD C2 WARNING — the "on" family's live precondition is detected
        # against the prior FULL UTC day high/low, a documented SUPERSET of
        # the miner's configurable overnight window — disclosed here, never
        # silently presented as the same window.
        assert matched[0]["precondition_basis"] == "prior_full_utc_day"

    def test_missing_unconditional_counterpart_is_never_fabricated(self) -> None:
        context = self._classify(today_high=105.9, today_low=103.5)  # ONL touched, ONH not
        book_a = _make_book_with_cell(
            study_id="A",
            cell=_conditional_cell(
                context="on", precondition="onl_first", outcome_key="touch_onh", p_hat=0.5,
            ),
        )
        matched = match_conditional_scenarios(context, book_a)
        assert matched[0]["unconditional"] is None

    def test_va_family_precondition_basis_is_none_no_divergence(self) -> None:
        """`va` is detected against the book's OWN `live_prior_day_vp` — the
        EXACT VA the miner used (JD Round 1 FIX 1) — so, unlike `on`, there
        is no basis divergence to disclose."""
        context = self._classify(today_high=101.0, today_low=95.0)  # VAH touched, VAL not
        assert context.va_precondition == "vah_first"

        book_b = _make_book_with_cell(
            study_id="B",
            cell=_conditional_cell(
                context="va", precondition="vah_first", outcome_key="break_val", p_hat=0.3,
            ),
        )
        matched = match_conditional_scenarios(context, book_b)
        assert len(matched) == 1
        assert matched[0]["precondition_basis"] is None

    def test_degrades_honestly_when_no_precondition_fired_yet(self) -> None:
        context = self._classify(today_high=105.5, today_low=104.5)  # neither ON extreme touched
        assert context.on_precondition is None

        book_a = _make_book_with_cell(
            study_id="A",
            cell=_conditional_cell(
                context="on", precondition="onl_first", outcome_key="touch_onh", p_hat=0.5,
            ),
        )
        assert match_conditional_scenarios(context, book_a) == []

    def test_degrades_honestly_when_both_extremes_already_touched(self) -> None:
        """Both ON extremes already touched today -> ambiguous ordering
        from a single running-high/low snapshot -> honestly `None`, never
        guessed."""
        context = self._classify(today_high=106.5, today_low=103.5)
        assert context.on_precondition is None

    def test_degrades_honestly_when_book_has_no_matching_conditional_cell(self) -> None:
        context = self._classify(today_high=105.9, today_low=103.5)  # onl_first
        book_a = _make_book_with_cell(
            study_id="A",
            cell=_conditional_cell(
                context="on", precondition="onh_first", outcome_key="touch_onl", p_hat=0.2,
            ),
        )
        assert match_conditional_scenarios(context, book_a) == []

    def test_ib_family_always_degrades_no_live_ib_tracker(self) -> None:
        context = self._classify(today_high=105.9, today_low=103.5)
        book_c = _make_book_with_cell(
            study_id="C",
            cell=_conditional_cell(
                context="ib", precondition="up_first", outcome_key="extend_0_5x", p_hat=0.4,
            ),
        )
        assert match_conditional_scenarios(context, book_c) == []
