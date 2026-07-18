"""Batch 8 — klines-primary data spine (owner-approved design pivot,
design.md §2 Decision B REVISED).

Covers: a full Probability Book can be built from `klines_1m` ALONE (no
Cribado tick cache) for Study B (primary, VP-dependent) and Study C
(a "structure" study, session-window-dependent); the optional order-flow
confirmation stratum reports honestly UNAVAILABLE without `--enrich-flow`
enrichment and becomes available WITH it; determinism holds on the klines
path; no-look-ahead holds for the klines-built VP and the 5m OHLC spine.

Pure stdlib + pandas + synthetic in-memory klines fixtures throughout — NO
real Parquet files, no `.venv-nautilus`, no real Cribado cache, no
`nautilus_trader` import anywhere in this file.
"""
from __future__ import annotations

import math

import pandas as pd
import pytest

from backend.probability import runner
from backend.probability.calendar import date_str_to_day_start_ms
from backend.probability.features import klines_spine

_D_MINUS_1 = "2026-04-02"
_D = "2026-04-03"


def _make_day_klines(
    date_str: str, *, n_minutes: int, base_price: float, amplitude: float
) -> pd.DataFrame:
    """Deterministic (no RNG) 1m OHLCV fixture: smooth oscillation of
    `amplitude` around `base_price`, spanning enough $10 VP buckets
    (`VolumeProfileCalculator.TICK_SIZE`) for a non-degenerate VAH/VAL."""
    day_start_ms = date_str_to_day_start_ms(date_str)
    rows = []
    for i in range(n_minutes):
        ts = day_start_ms + i * 60_000
        phase = (i % 20) / 20.0 * 2 * math.pi
        o = base_price + amplitude * math.sin(phase)
        c = base_price + amplitude * math.sin(phase + 0.3)
        h = max(o, c) + abs(amplitude) * 0.1
        low = min(o, c) - abs(amplitude) * 0.1
        rows.append(
            {"open_time": ts, "open": o, "high": h, "low": low, "close": c, "volume": 10.0}
        )
    return pd.DataFrame(rows)


# Full UTC day (1440 distinct 1m bars) — R2-2 (JD Round 2) added a
# completeness gate to `load_day_snapshots_from_klines` requiring >=95% of
# the expected 1440 1m bars/day, so these fixtures must be full days (a
# lighter 60-minute fixture would now honestly classify as MISSING DATA).
# D-1: centered at 100_000, amplitude 150 -> spans ~$300 (30 VP buckets).
_KLINES_D_MINUS_1 = _make_day_klines(_D_MINUS_1, n_minutes=1440, base_price=100_000.0, amplitude=150.0)
# D: centered at 101_000 -> comfortably ABOVE D-1's whole range (<= 100_180ish).
_KLINES_D = _make_day_klines(_D, n_minutes=1440, base_price=101_000.0, amplitude=150.0)

_KLINES_BY_DATE: dict[str, pd.DataFrame] = {
    _D_MINUS_1: _KLINES_D_MINUS_1,
    _D: _KLINES_D,
}


def _fake_load_klines_1m(date_from: str, date_to: str, *, symbol: str, data_dir: str) -> pd.DataFrame:
    assert date_from == date_to, "klines_spine always requests ONE day at a time"
    return _KLINES_BY_DATE.get(date_from, pd.DataFrame())


@pytest.fixture(autouse=True)
def _patch_klines_loader(monkeypatch: pytest.MonkeyPatch) -> None:
    # R2-5: the per-build-run klines memo is ALSO cleared by the session-wide
    # autouse `_clear_probability_klines_memo` fixture (backend/tests/
    # conftest.py) before AND after every test — no per-file duplication
    # needed here.
    monkeypatch.setattr(klines_spine, "load_klines_1m_fn", _fake_load_klines_1m)


# ── Study B (primary, VP-dependent) builds fully from klines alone ──────────


class TestStudyBKlinesOnly:
    def test_default_source_is_klines(self) -> None:
        assert runner.SOURCE_KLINES == "klines"

    def test_builds_valid_book_without_any_cache(self) -> None:
        # Mine ONLY date_to=D — Study B's own miner resolves D's D-1
        # (=_D_MINUS_1) internally; mining FROM _D_MINUS_1 too would ALSO
        # require _D_MINUS_1's own D-1 (unprovided), which would just
        # honestly skip that extra day and needlessly trip the >20%
        # skip-ratio DEGRADED downgrade (JD Round 1 FIX 4) in this
        # single-event fixture.
        book = runner.build_book(
            study_id="B", date_from=_D, date_to=_D, seed=1, min_n=1,
            data_dir="__unused_no_real_files__",
        )
        assert book.cells, "klines-only Study B build must produce cells"
        assert any(c.status == "OK" for c in book.cells)
        # D opened well above D-1's whole price range -> ABOVE_PRIOR_VAH.
        matching = [c for c in book.cells if c.cell_key.startswith("ABOVE_PRIOR_VAH::")]
        assert matching
        assert all(c.status in ("OK", "INSUFFICIENT_DATA", "DEGRADED") for c in book.cells)
        assert "klines_1m (PRIMARY spine" in " ".join(book.global_notes)

    def test_confirmation_stratum_unavailable_without_enrichment(self) -> None:
        """No `volume_z`/`delta_z` stratified cell exists at all when
        source="klines" (default, no cache/enrichment) — the confirmation
        buckets degrade to `None` honestly (spec.md 'Honest Data-Absence
        Handling'), never a fabricated bucket."""
        book = runner.build_book(
            study_id="B", date_from=_D, date_to=_D, seed=1, min_n=1,
            data_dir="__unused_no_real_files__", source="klines",
        )
        assert book.cells
        assert not any("::volume_z=" in c.cell_key for c in book.cells)
        assert not any("::delta_z=" in c.cell_key for c in book.cells)

    def test_klines_plus_flow_enrichment_enables_confirmation_stratum(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """`source="klines+flow"`: when the day IS also Cribado-cached, the
        tick-exact order-flow confirmation stratum becomes available —
        OPTIONAL enrichment layered onto the klines spine, never required."""
        d_open_bucket_ts = date_str_to_day_start_ms(_D) + 5 * 60_000

        def _fake_cache_snapshots(date_str: str, *, symbol: str, cache_dir):
            if date_str == _D:
                return [(d_open_bucket_ts, {"volume_5m_zscore": 2.0})]
            return []

        monkeypatch.setattr(runner, "_load_day_snapshots", _fake_cache_snapshots)

        book = runner.build_book(
            study_id="B", date_from=_D, date_to=_D, seed=1, min_n=1,
            data_dir="__unused_no_real_files__", source="klines+flow",
        )
        assert any("::volume_z=high" in c.cell_key for c in book.cells)
        assert "Cribado-cache order-flow" in " ".join(book.global_notes)

    def test_source_changes_book_id_for_the_same_range(self) -> None:
        kwargs = dict(
            study_id="B", date_from=_D, date_to=_D, seed=1, min_n=1,
            data_dir="__unused_no_real_files__",
        )
        klines_book = runner.build_book(**kwargs, source="klines")
        klines_flow_book = runner.build_book(**kwargs, source="klines+flow")
        assert klines_book.book_id != klines_flow_book.book_id


# ── Study C (structure study) also builds fully from klines alone ───────────


class TestStudyCKlinesOnly:
    def test_builds_valid_book_without_any_cache(self) -> None:
        book = runner.build_book(
            study_id="C", date_from=_D, date_to=_D, seed=1, min_n=1,
            data_dir="__unused_no_real_files__", source="klines",
        )
        assert book.cells, "klines-only Study C build must produce cells"
        assert all(c.status in ("OK", "INSUFFICIENT_DATA", "DEGRADED") for c in book.cells)
        assert any(c.status == "OK" for c in book.cells)


# ── Determinism holds on the klines path ─────────────────────────────────────


class TestKlinesPrimaryDeterminism:
    def test_two_rebuilds_of_the_klines_only_path_are_byte_identical(self) -> None:
        kwargs = dict(
            study_id="B", date_from=_D, date_to=_D, seed=1, min_n=1,
            data_dir="__unused_no_real_files__",
        )
        book_a = runner.build_book(**kwargs)
        book_b = runner.build_book(**kwargs)
        assert book_a.to_dict() == book_b.to_dict()
        assert book_a.book_id == book_b.book_id


# ── No-look-ahead on the klines path ─────────────────────────────────────────


class TestKlinesNoLookAhead:
    def test_5m_snapshots_drop_an_incomplete_tail_bucket(self) -> None:
        """A partial (< 5 full 1m bars) tail bucket is NEVER fabricated
        into a snapshot — only fully-closed 5m buckets are emitted."""
        day_start_ms = date_str_to_day_start_ms(_D)
        rows = []
        for i in range(12):  # two FULL 5-bar buckets (10 bars) + 2 leftover (incomplete 3rd bucket)
            ts = day_start_ms + i * 60_000
            rows.append(
                {"open_time": ts, "open": 100.0 + i, "high": 101.0 + i, "low": 99.0 + i,
                 "close": 100.5 + i, "volume": 1.0}
            )
        df = pd.DataFrame(rows)

        snapshots = klines_spine.klines_to_5m_snapshots(df)

        assert len(snapshots) == 2  # only the two FULL buckets — never the incomplete 3rd
        for ts, _ in snapshots:
            assert ts <= day_start_ms + 10 * 60_000

    def test_resolve_vp_from_klines_only_ever_requests_the_single_day(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """`resolve_vp_levels_from_klines` structurally CANNOT leak a
        different day's bars into D-1's VP — it only ever requests
        `[date, date]` from the loader, never a range spanning D."""
        calls: list[tuple[str, str]] = []

        def _spy(date_from: str, date_to: str, *, symbol: str, data_dir: str) -> pd.DataFrame:
            calls.append((date_from, date_to))
            return _KLINES_BY_DATE.get(date_from, pd.DataFrame())

        monkeypatch.setattr(klines_spine, "load_klines_1m_fn", _spy)

        result = klines_spine.resolve_vp_levels_from_klines(
            _D_MINUS_1, symbol="btcusdt", data_dir="__unused_no_real_files__"
        )

        assert calls == [(_D_MINUS_1, _D_MINUS_1)]  # never touched D
        assert result.available
        # D-1's VP must fall within D-1's own generated price range
        # (~99,850-100,150), nowhere near D's disjoint ~100,850-101,150 band.
        assert 99_500.0 < result.values["val_1D"] < result.values["vah_1D"] < 100_500.0

    def test_prior_day_vp_never_uses_ds_own_bars(self) -> None:
        """End-to-end: Study B's `_resolve_d_minus_1_snapshots` (source=
        "klines") resolves D-1's VP strictly from D-1's own klines — the
        merged VP fields land on D-1's LAST bar, never on any of D's bars,
        and the resolved VAH/VAL fall inside D-1's disjoint price band."""
        snapshots = runner._resolve_d_minus_1_snapshots(
            _D_MINUS_1, symbol="btcusdt", cache_dir=None,
            data_dir="__unused_no_real_files__", source="klines",
        )
        assert snapshots
        last_ts, last_values = snapshots[-1]
        assert last_ts <= date_str_to_day_start_ms(_D)  # never crosses into D
        assert 99_500.0 < last_values["val_1D"] < last_values["vah_1D"] < 100_500.0


# ── R2-2: klines intraday-completeness gate (JD Round 2) ─────────────────────


class TestKlinesCompletenessGate:
    """JD Round 2 FIX R2-2 (WARNING): a day whose klines are materially
    incomplete (large mid-day gap, half-downloaded — e.g. an in-progress
    backfill) must be treated as MISSING DATA, never silently mined as if
    it were a complete, finalized day."""

    def test_klines_day_is_complete_true_for_a_full_day(self) -> None:
        assert klines_spine.klines_day_is_complete(_KLINES_D) is True

    def test_klines_day_is_complete_false_for_a_half_downloaded_day(self) -> None:
        half_day = _make_day_klines(_D, n_minutes=720, base_price=101_000.0, amplitude=150.0)
        assert klines_spine.klines_day_is_complete(half_day) is False

    def test_klines_day_is_complete_false_for_none_or_empty(self) -> None:
        assert klines_spine.klines_day_is_complete(None) is False
        assert klines_spine.klines_day_is_complete(pd.DataFrame()) is False

    def test_klines_day_is_complete_false_without_open_time_column(self) -> None:
        df = pd.DataFrame([{"open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0}])
        assert klines_spine.klines_day_is_complete(df) is False

    def test_load_day_snapshots_from_klines_treats_incomplete_day_as_missing_data(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A half-downloaded day (e.g. a backfill in progress) yields `[]`
        — the SAME "missing data" signal an entirely-absent day already
        produces — even though it DOES have some rows on disk."""
        half_day = _make_day_klines(_D, n_minutes=720, base_price=101_000.0, amplitude=150.0)
        monkeypatch.setattr(klines_spine, "load_klines_1m_fn", lambda *a, **k: half_day)

        snapshots = klines_spine.load_day_snapshots_from_klines(
            _D, symbol="btcusdt", data_dir="__unused_no_real_files__"
        )
        assert snapshots == []

    def test_incomplete_day_folds_into_missing_data_days_not_no_event_days(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """End-to-end via `build_book`: an incomplete klines day for Study D
        (gap detection) must land in `missing_data_days` (DEGRADED-gate
        eligible), never silently treated as a complete NO_GAP day."""
        half_day = _make_day_klines(_D, n_minutes=100, base_price=101_000.0, amplitude=150.0)

        def _fake(date_from: str, date_to: str, *, symbol: str, data_dir: str) -> pd.DataFrame:
            if date_from == _D:
                return half_day
            return _KLINES_BY_DATE.get(date_from, pd.DataFrame())

        monkeypatch.setattr(klines_spine, "load_klines_1m_fn", _fake)

        book = runner.build_book(
            study_id="D", date_from=_D, date_to=_D, seed=1, min_n=1,
            data_dir="__unused_no_real_files__", source="klines",
        )
        notes = " ".join(book.global_notes)
        assert "INSUFFICIENT_DATA coverage" in notes
        assert "excluded from the event population" not in notes


# ── R2-4: dedup by distinct open_time before bucketing (JD Round 2) ─────────


class TestKlinesDedupByOpenTime:
    def test_duplicate_open_time_row_does_not_pad_a_bucket_to_five(self) -> None:
        """A bucket with 5 ROWS spanning only 4 DISTINCT minutes (one
        duplicated `open_time`) must NOT be emitted — post-dedup it is
        short of the required 5 distinct-minute bars."""
        day_start_ms = date_str_to_day_start_ms(_D)
        rows = []
        for i in range(4):  # only 4 distinct minutes
            ts = day_start_ms + i * 60_000
            rows.append(
                {"open_time": ts, "open": 100.0 + i, "high": 101.0 + i, "low": 99.0 + i,
                 "close": 100.5 + i, "volume": 1.0}
            )
        # Duplicate the FIRST row's open_time (a re-download/overlap artifact).
        rows.append(dict(rows[0]))
        df = pd.DataFrame(rows)
        assert len(df) == 5  # 5 ROWS...

        snapshots = klines_spine.klines_to_5m_snapshots(df)

        assert snapshots == []  # ...but only 4 DISTINCT minutes -> incomplete bucket, dropped

    def test_duplicate_row_is_harmless_once_five_distinct_minutes_exist(self) -> None:
        """With 5 DISTINCT minutes present, an extra duplicate of one of
        them must not corrupt the emitted bar (keep-first is deterministic)."""
        day_start_ms = date_str_to_day_start_ms(_D)
        rows = []
        for i in range(5):  # 5 distinct minutes -> one full bucket
            ts = day_start_ms + i * 60_000
            rows.append(
                {"open_time": ts, "open": 100.0 + i, "high": 101.0 + i, "low": 99.0 + i,
                 "close": 100.5 + i, "volume": 1.0}
            )
        # Duplicate the LAST row with a DIFFERENT close — keep-first must
        # win, so the emitted bar's close is deterministic (the FIRST
        # occurrence's value), never the duplicate's.
        dup = dict(rows[-1])
        dup["close"] = 999.0
        rows.append(dup)
        df = pd.DataFrame(rows)
        assert len(df) == 6

        snapshots = klines_spine.klines_to_5m_snapshots(df)

        assert len(snapshots) == 1
        _, values = snapshots[0]
        assert values["ohlcv_5m_close"] == 104.5  # the FIRST occurrence's close, not 999.0


# ── R2-5: per-build-run memoization (JD Round 2) ─────────────────────────────


class TestKlinesMemoization:
    def test_clear_memo_forces_a_fresh_load_on_the_next_call(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[str] = []

        def _spy(date_from: str, date_to: str, *, symbol: str, data_dir: str) -> pd.DataFrame:
            calls.append(date_from)
            return _KLINES_BY_DATE.get(date_from, pd.DataFrame())

        monkeypatch.setattr(klines_spine, "load_klines_1m_fn", _spy)

        klines_spine.load_day_snapshots_from_klines(_D, data_dir="__unused_no_real_files__")
        klines_spine.load_day_snapshots_from_klines(_D, data_dir="__unused_no_real_files__")
        # Second call within the SAME (uncleared) memo scope hits cache —
        # the loader is invoked ONCE (for the OHLC spine load); the internal
        # VP resolution shares the SAME memoized df, so still just once.
        assert calls.count(_D) == 1

        klines_spine.clear_memo()
        klines_spine.load_day_snapshots_from_klines(_D, data_dir="__unused_no_real_files__")
        # After clear_memo(), the SAME date is genuinely reloaded.
        assert calls.count(_D) == 2

    def test_memoized_result_is_not_mutated_by_a_caller(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Two calls for the SAME day must each get an independent list
        object — mutating one must never corrupt the memoized cache."""
        klines_spine.clear_memo()
        monkeypatch.setattr(
            klines_spine, "load_klines_1m_fn",
            lambda *a, **k: _KLINES_BY_DATE.get(a[0], pd.DataFrame()),
        )

        first = klines_spine.load_day_snapshots_from_klines(_D, data_dir="__unused_no_real_files__")
        first.append((0, {"poison": True}))  # mutate the CALLER's copy

        second = klines_spine.load_day_snapshots_from_klines(_D, data_dir="__unused_no_real_files__")
        assert (0, {"poison": True}) not in second
