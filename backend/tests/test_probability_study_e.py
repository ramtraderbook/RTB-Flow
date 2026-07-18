"""Study E (14-session volatility-normality baseline) — Batch 5 tests.

Covers spec.md "Secondary Study Pack (A, C, D, E)" — Study E: z-score
classification (normal/abnormal), warmup/degenerate-baseline honesty,
`session_avg_bar_range_bps` no-look-ahead-friendly scoping, deterministic
end-to-end mining (Study E stratifies Study A's overnight-break pipeline by
`vol_regime` — spec.md 'Study E filters A-D cells').
"""
from __future__ import annotations

import pytest

from backend.probability import runner
from backend.probability.calendar import date_str_to_day_start_ms
from backend.probability.features.session_structure import session_avg_bar_range_bps
from backend.probability.studies import registry as studies_registry
from backend.probability.studies.volatility_regime import (
    ABNORMAL_Z_THRESHOLD,
    MIN_PRIOR_SESSIONS,
    REGIME_ABNORMAL,
    REGIME_NORMAL,
    classify_volatility_regime,
)
import backend.probability.studies  # noqa: F401 — registers Study E

_DAY_MS = 86_400_000


class TestSessionAvgBarRangeBps:
    def test_computes_mean_range_bps(self) -> None:
        snapshots = [
            (0, {"ohlcv_5m_high": 101.0, "ohlcv_5m_low": 100.0, "ohlcv_5m_close": 100.0}),
            (1, {"ohlcv_5m_high": 103.0, "ohlcv_5m_low": 100.0, "ohlcv_5m_close": 100.0}),
        ]
        # ranges: (1/100*10000)=100bps, (3/100*10000)=300bps -> mean=200bps
        assert session_avg_bar_range_bps(snapshots) == pytest.approx(200.0)

    def test_none_without_coverage(self) -> None:
        assert session_avg_bar_range_bps([]) is None

    def test_skips_bars_missing_close(self) -> None:
        snapshots = [(0, {"ohlcv_5m_high": 101.0, "ohlcv_5m_low": 100.0})]
        assert session_avg_bar_range_bps(snapshots) is None


class TestClassifyVolatilityRegime:
    def test_none_below_warmup(self) -> None:
        bucket, z = classify_volatility_regime(500.0, [100.0, 110.0])
        assert bucket is None
        assert z is None

    def test_none_when_current_value_missing(self) -> None:
        bucket, z = classify_volatility_regime(None, [100.0] * MIN_PRIOR_SESSIONS)
        assert bucket is None

    def test_none_on_degenerate_zero_variance_baseline(self) -> None:
        bucket, z = classify_volatility_regime(500.0, [100.0] * MIN_PRIOR_SESSIONS)
        assert bucket is None

    def test_normal_within_threshold(self) -> None:
        baseline = [148.0, 150.0, 152.0, 149.0, 151.0]
        bucket, z = classify_volatility_regime(150.0, baseline)
        assert bucket == REGIME_NORMAL
        assert z is not None and abs(z) <= ABNORMAL_Z_THRESHOLD

    def test_abnormal_far_outside_threshold(self) -> None:
        baseline = [140.0, 150.0, 160.0, 145.0, 155.0]
        bucket, z = classify_volatility_regime(10_000.0, baseline)
        assert bucket == REGIME_ABNORMAL
        assert z is not None and abs(z) > ABNORMAL_Z_THRESHOLD


class TestStudyERegistration:
    def test_study_e_is_registered_under_id_e(self) -> None:
        study = studies_registry.get_study("E")
        assert study is not None
        assert study.family == "E"
        assert study.strata == ("vol_regime",)
        assert study.min_n == 50


class TestStudyEDeterministicBuild:
    """End-to-end: Study E reuses Study A's overnight-break pipeline
    (`runner._build_overnight_event`) and adds a `vol_regime` stratum from a
    5-session baseline (>= MIN_PRIOR_SESSIONS). Monkeypatches
    `_load_day_snapshots` directly — no lazy nautilus cache import touched."""

    _DATES = ["2026-03-20", "2026-03-19", "2026-03-18", "2026-03-17",
              "2026-03-16", "2026-03-15", "2026-03-14"]
    _D_STR, _D1, _D2, _D3, _D4, _D5, _D6 = _DATES

    def _fake_load_day_snapshots(self, date_str: str, *, symbol: str, cache_dir) -> list:
        day_start_ms = date_str_to_day_start_ms(self._D_STR)
        if date_str == self._D_STR:
            return [(day_start_ms + 5 * 60_000, {
                "ohlcv_5m_open": 150.0, "ohlcv_5m_high": 160.0,
                "ohlcv_5m_low": 140.0, "ohlcv_5m_close": 150.0,
            })]
        if date_str == self._D1:
            d1_start = date_str_to_day_start_ms(self._D1)
            # Within the overnight window (last 8h of D-1) AND is D-1's
            # WHOLE snapshot list -> also Study E's "current" vol measure.
            return [(d1_start + 22 * 60 * 60_000, {
                "ohlcv_5m_high": 200.0, "ohlcv_5m_low": 100.0, "ohlcv_5m_close": 100.0,
            })]
        baseline_ranges = {
            self._D2: (101.5, 100.0),  # 150 bps
            self._D3: (101.6, 100.0),  # 160 bps
            self._D4: (101.4, 100.0),  # 140 bps
            self._D5: (101.55, 100.0),  # 155 bps
            self._D6: (101.45, 100.0),  # 145 bps
        }
        if date_str in baseline_ranges:
            high, low = baseline_ranges[date_str]
            return [(0, {"ohlcv_5m_high": high, "ohlcv_5m_low": low, "ohlcv_5m_close": 100.0})]
        return []

    def test_two_rebuilds_are_byte_identical_and_vol_regime_stratifies(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(runner, "_load_day_snapshots", self._fake_load_day_snapshots)
        kwargs = dict(
            study_id="E", date_from=self._D_STR, date_to=self._D_STR, seed=1, min_n=1,
            source="cache",
        )

        book_a = runner.build_book(**kwargs)
        book_b = runner.build_book(**kwargs)

        assert book_a.to_dict() == book_b.to_dict()
        assert book_a.book_id == book_b.book_id

        # Current (D-1) range = 10_000 bps vs a ~150 bps baseline -> abnormal.
        stratified = [c for c in book_a.cells if c.cell_key.endswith("::vol_regime=abnormal")]
        assert len(stratified) >= 1
