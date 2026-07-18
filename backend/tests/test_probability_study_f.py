"""Study F (Seasonal Template — Extensibility Proof) — Batch 5 tests.

Covers spec.md "Study F — Seasonal Template (Extensibility Proof)":
correct daily/hourly resampling from klines (not the cache), honest
INSUFFICIENT_DATA under thin per-year/per-weekday history, the hour bucket
reaching OK status once enough calendar days accumulate (proving the study
"must compute correctly as history accumulates, without code changes"),
deterministic rebuild. Monkeypatches `seasonal.load_klines_1m_fn` — the
default-venv suite never touches real Parquet files on disk (Batch 5 hard
constraint).
"""
from __future__ import annotations

import pandas as pd
import pytest

from backend.probability import runner
from backend.probability.studies import registry as studies_registry
from backend.probability.studies import seasonal
import backend.probability.studies  # noqa: F401 — registers Study F

_DAY_MS = 86_400_000


def _klines_df(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=["open_time", "close_time", "open", "high", "low", "close", "volume"])


class TestKlinesToDailyReturns:
    def test_resamples_open_first_close_last_per_utc_date(self) -> None:
        day0 = pd.Timestamp("2026-01-01", tz="UTC").value // 1_000_000
        df = _klines_df([
            {"open_time": day0, "close_time": day0 + 60_000, "open": 100.0, "high": 100.5,
             "low": 99.5, "close": 100.2, "volume": 1.0},
            {"open_time": day0 + 60_000, "close_time": day0 + 120_000, "open": 100.2, "high": 100.8,
             "low": 100.0, "close": 100.5, "volume": 1.0},
        ])
        daily = seasonal.klines_to_daily_returns(df)
        assert len(daily) == 1
        d = daily[0]
        assert d.date == "2026-01-01"
        assert d.open == 100.0
        assert d.close == 100.5
        assert d.return_bps == pytest.approx((100.5 - 100.0) / 100.0 * 10_000.0)
        assert d.month == 1
        assert d.weekday == pd.Timestamp("2026-01-01").weekday()

    def test_empty_klines_yields_no_returns(self) -> None:
        assert seasonal.klines_to_daily_returns(pd.DataFrame()) == []
        assert seasonal.klines_to_daily_returns(None) == []


class TestKlinesToHourlyReturns:
    def test_same_hour_of_day_on_different_dates_yields_separate_entries(self) -> None:
        h1 = pd.Timestamp("2026-01-01 10:00", tz="UTC").value // 1_000_000
        h2 = pd.Timestamp("2026-01-02 10:00", tz="UTC").value // 1_000_000
        df = _klines_df([
            {"open_time": h1, "close_time": h1 + 60_000, "open": 100.0, "high": 100.5,
             "low": 99.5, "close": 100.5, "volume": 1.0},
            {"open_time": h2, "close_time": h2 + 60_000, "open": 200.0, "high": 200.5,
             "low": 199.5, "close": 199.0, "volume": 1.0},
        ])
        hourly = seasonal.klines_to_hourly_returns(df)
        assert len(hourly) == 2
        assert all(h.hour == 10 for h in hourly)
        # Downstream aggregation (runner._mine_study_f) POOLS these two into
        # the SAME hour=10 bucket — this function itself returns one entry
        # per actual calendar hour.
        assert hourly[0].return_bps > 0  # 100.0 -> 100.5
        assert hourly[1].return_bps < 0  # 200.0 -> 199.0


class TestStudyFRegistration:
    def test_study_f_is_registered_under_id_f(self) -> None:
        study = studies_registry.get_study("F")
        assert study is not None
        assert study.family == "F"
        assert study.strata == ("year",)
        assert study.min_n == 50


class TestStudyFThinHistoryHonesty:
    """spec.md 'Thin history yields honest INSUFFICIENT_DATA' — with a
    handful of days on disk, month/weekday cells (daily granularity, <50
    samples) MUST report INSUFFICIENT_DATA, never a fabricated P̂."""

    def test_few_days_yields_insufficient_data_month_cells(self, monkeypatch: pytest.MonkeyPatch) -> None:
        rows = []
        for i in range(5):  # well under min_n=50
            day0 = pd.Timestamp("2026-10-01", tz="UTC").value // 1_000_000 + i * _DAY_MS
            rows.append({
                "open_time": day0, "close_time": day0 + 60_000, "open": 100.0, "high": 100.5,
                "low": 99.5, "close": 100.5, "volume": 1.0,
            })
        df = _klines_df(rows)
        monkeypatch.setattr(seasonal, "load_klines_1m_fn", lambda *a, **k: df)

        book = runner.build_book(
            study_id="F", date_from="2026-10-01", date_to="2026-10-05", seed=1, min_n=50
        )
        month_cells = [c for c in book.cells if c.cell_key == "month::10::hit_rate_positive"]
        assert len(month_cells) == 1
        assert month_cells[0].status == "INSUFFICIENT_DATA"
        assert month_cells[0].outcomes.p_hat is None

        year_cells = [c for c in book.cells if "year=2026" in c.cell_key and "month::10" in c.cell_key]
        assert len(year_cells) == 1
        assert year_cells[0].status == "INSUFFICIENT_DATA"


class TestStudyFHourBucketReachesOkAsHistoryAccumulates:
    """spec.md 'the study MUST compute correctly as history accumulates,
    without code changes' — with 60 distinct calendar days all sampled at
    the SAME hour-of-day, the `hour` bucket legitimately reaches n>=min_n
    while month/weekday buckets (thin, <50 samples each) stay honestly
    INSUFFICIENT_DATA — same code, same run, different N per bucket type."""

    def test_hour_bucket_ok_month_still_insufficient(self, monkeypatch: pytest.MonkeyPatch) -> None:
        rows = []
        base = pd.Timestamp("2026-01-01 10:00", tz="UTC").value // 1_000_000
        for i in range(60):
            ts = base + i * _DAY_MS
            rows.append({
                "open_time": ts, "close_time": ts + 60_000, "open": 100.0, "high": 100.5,
                "low": 99.5, "close": 100.5, "volume": 1.0,  # always positive
            })
        df = _klines_df(rows)
        monkeypatch.setattr(seasonal, "load_klines_1m_fn", lambda *a, **k: df)

        book = runner.build_book(
            study_id="F", date_from="2026-01-01", date_to="2026-03-01", seed=1, min_n=50
        )

        hour_cells = [c for c in book.cells if c.cell_key == "hour::10::hit_rate_positive"]
        assert len(hour_cells) == 1
        assert hour_cells[0].status == "OK"
        assert hour_cells[0].n == 60
        assert hour_cells[0].outcomes.p_hat == 1.0

        month_cells = [c for c in book.cells if c.cell_key.startswith("month::") and c.cell_key.endswith("::hit_rate_positive")]
        assert month_cells  # at least one month appears
        assert all(c.status == "INSUFFICIENT_DATA" for c in month_cells)


class TestStudyFDeterministicBuild:
    def test_two_rebuilds_are_byte_identical(self, monkeypatch: pytest.MonkeyPatch) -> None:
        day0 = pd.Timestamp("2026-05-01", tz="UTC").value // 1_000_000
        df = _klines_df([
            {"open_time": day0, "close_time": day0 + 60_000, "open": 100.0, "high": 100.5,
             "low": 99.5, "close": 100.5, "volume": 1.0},
        ])
        monkeypatch.setattr(seasonal, "load_klines_1m_fn", lambda *a, **k: df)

        kwargs = dict(study_id="F", date_from="2026-05-01", date_to="2026-05-01", seed=1, min_n=1)
        book_a = runner.build_book(**kwargs)
        book_b = runner.build_book(**kwargs)

        assert book_a.to_dict() == book_b.to_dict()
        assert book_a.book_id == book_b.book_id
