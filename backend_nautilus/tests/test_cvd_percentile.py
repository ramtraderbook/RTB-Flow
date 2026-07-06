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
