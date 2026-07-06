"""cvd_percentile_{tf} — rank-based normalization of the raw cumulative CVD.

Delta/CVD audit follow-up (shared z-score/percentile backlog): CVD is a raw
cumulative level that drifts with volatility/session, so a threshold on it is not
regime-invariant. `cvd_percentile_{tf}` ranks the last closed bar's CVD against
the PRIOR closed bars in the deque window — regime-adaptive, rank-based (the
codebase convention), and look-ahead-free.
"""
from __future__ import annotations

import os

import pytest

from backend_nautilus.indicators.orderflow.cvd import CVDCalculator

TF = "5m"


def _seed_closed_bars(calc: CVDCalculator, cvd_values: list[float]) -> None:
    """Append closed bars with the given cumulative CVD levels (in order)."""
    for i, v in enumerate(cvd_values):
        calc._cvd[TF] = v
        calc._current_price = 68_000.0 + i
        calc.close_period(TF, float(i))


def test_cvd_percentile_ranks_last_bar_vs_prior() -> None:
    calc = CVDCalculator()
    _seed_closed_bars(calc, [10.0, 20.0, 30.0, 40.0, 50.0, 80.0])
    # last=80 vs prior [10,20,30,40,50] → all below → P100.
    assert calc.get_all_indicators(TF)[f"cvd_percentile_{TF}"] == 100.0


def test_cvd_percentile_low_value_ranks_low() -> None:
    calc = CVDCalculator()
    _seed_closed_bars(calc, [10.0, 20.0, 30.0, 40.0, 50.0, 5.0])
    # last=5 vs prior [10,20,30,40,50] → none below → P0.
    assert calc.get_all_indicators(TF)[f"cvd_percentile_{TF}"] == 0.0


def test_cvd_percentile_ties_use_strict_less_than() -> None:
    calc = CVDCalculator()
    # last=30 vs prior [10,20,30,40,50,80]: strictly-below = {10,20} → 2/6 = 33.3.
    _seed_closed_bars(calc, [10.0, 20.0, 30.0, 40.0, 50.0, 80.0, 30.0])
    assert calc.get_all_indicators(TF)[f"cvd_percentile_{TF}"] == pytest.approx(33.3, abs=0.05)


def test_cvd_percentile_none_until_five_prior_bars() -> None:
    calc = CVDCalculator()
    _seed_closed_bars(calc, [10.0, 20.0, 30.0, 40.0])  # 4 bars → 3 prior
    assert calc.get_all_indicators(TF)[f"cvd_percentile_{TF}"] is None

    _seed_closed_bars(calc, [50.0, 60.0])  # now 6 bars → 5 prior
    assert calc.get_all_indicators(TF)[f"cvd_percentile_{TF}"] is not None


def test_cvd_percentile_excludes_current_bar_no_lookahead() -> None:
    # The current bar must NOT be in its own ranking population. If it were, a
    # bar equal to the running max could never reach P100.
    calc = CVDCalculator()
    _seed_closed_bars(calc, [10.0, 20.0, 30.0, 40.0, 50.0, 50.0])
    # last=50 vs prior [10,20,30,40,50]: strictly-below = 4 → 4/5 = 80.0 (the
    # equal prior 50 is not counted; the current 50 is excluded from the pop).
    assert calc.get_all_indicators(TF)[f"cvd_percentile_{TF}"] == 80.0


def test_cvd_percentile_none_at_exactly_four_prior() -> None:
    calc = CVDCalculator()
    _seed_closed_bars(calc, [10.0, 20.0, 30.0, 40.0, 50.0])  # 5 bars → 4 prior
    assert calc.get_all_indicators(TF)[f"cvd_percentile_{TF}"] is None


def test_cvd_percentile_all_equal_ranks_zero() -> None:
    calc = CVDCalculator()
    _seed_closed_bars(calc, [50.0] * 7)
    # strict `<` → nothing below the equal current value → 0.0 (documented convention).
    assert calc.get_all_indicators(TF)[f"cvd_percentile_{TF}"] == 0.0


def test_cvd_percentile_negative_values_rank_correctly() -> None:
    calc = CVDCalculator()
    _seed_closed_bars(calc, [-10.0, -20.0, -30.0, -40.0, -50.0, -5.0])
    # last=-5 (least negative) vs all-more-negative prior → P100.
    assert calc.get_all_indicators(TF)[f"cvd_percentile_{TF}"] == 100.0


def test_cvd_percentile_ranks_only_within_current_reset_cycle() -> None:
    """After a CVD reset the percentile must rank ONLY within the new cycle — not
    against retained pre-reset highs (which would spuriously read P0 post-reset).
    """
    calc = CVDCalculator()
    _seed_closed_bars(calc, [100.0, 200.0, 300.0, 400.0, 500.0, 600.0])
    assert calc.get_all_indicators(TF)[f"cvd_percentile_{TF}"] == 100.0

    calc.reset_daily()  # 5m/15m: cvd→0, bars_since_reset→0; history retains highs

    # First 5 post-reset bars → <5 prior IN CYCLE → None (post-reset warmup),
    # even though the deque still holds the 100..600 pre-reset values.
    for i, v in enumerate([1.0, 2.0, 3.0, 4.0, 5.0]):
        calc._cvd[TF] = v
        calc._current_price = 68_000.0
        calc.close_period(TF, float(100 + i))
        assert calc.get_all_indicators(TF)[f"cvd_percentile_{TF}"] is None

    # 6th post-reset bar: 5 prior IN CYCLE [1,2,3,4,5]; cvd=6 tops the CURRENT
    # cycle → P100, NOT dragged down by the pre-reset 100..600 (which would give
    # 5/11 ≈ 45.5 without cycle-awareness).
    calc._cvd[TF] = 6.0
    calc.close_period(TF, 106.0)
    assert calc.get_all_indicators(TF)[f"cvd_percentile_{TF}"] == 100.0


def test_cvd_percentile_legacy_nautilus_byte_identical() -> None:
    os.environ.setdefault("BINANCE_API_KEY", "test")
    os.environ.setdefault("BINANCE_API_SECRET", "test")
    from backend.indicators.orderflow.cvd import CVDCalculator as LegacyCVD

    values = [3.0, -5.0, 12.0, 7.0, -2.0, 20.0, 15.0, -8.0]
    nauti = CVDCalculator()
    leg = LegacyCVD()
    _seed_closed_bars(nauti, values)
    for i, v in enumerate(values):
        leg._cvd[TF] = v
        leg._current_price = 68_000.0 + i
        leg.close_period(TF, float(i))

    assert (
        nauti.get_all_indicators(TF)[f"cvd_percentile_{TF}"]
        == leg.get_all_indicators(TF)[f"cvd_percentile_{TF}"]
    )
