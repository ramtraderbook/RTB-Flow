"""Wilson score confidence interval — known-value regression test.

Requirement "Wilson Score Confidence Intervals" (spec.md): the stats module
MUST compute Wilson score intervals net-new via stdlib normal helpers (no
scipy). RED until Batch 1 creates `backend/probability/stats/proportion.py`.
"""
from __future__ import annotations

import math

import pytest

from backend.probability.stats.proportion import wilson_interval

# Hand-computed reference for n_success=30, n=50 (95% Wilson score interval),
# independent of the module under test — derived from the textbook formula:
#   p = x/n = 0.6
#   z = Phi^-1(0.975) = 1.9599639845400536
#   center = (p + z^2/(2n)) / (1 + z^2/n)
#   margin = (z / (1 + z^2/n)) * sqrt(p(1-p)/n + z^2/(4n^2))
# via `statistics.NormalDist().inv_cdf(0.975)` (stdlib, no scipy).
_EXPECTED_P_HAT = 0.6
_EXPECTED_CI_LOW = 0.46181437747589366
_EXPECTED_CI_HIGH = 0.7239161026974346


def test_wilson_interval_matches_hand_computed_reference() -> None:
    result = wilson_interval(n_success=30, n=50)

    assert result.method == "wilson"
    assert result.n == 50
    assert result.n_success == 30
    assert math.isclose(result.p_hat, _EXPECTED_P_HAT, rel_tol=1e-9)
    assert math.isclose(result.ci_low, _EXPECTED_CI_LOW, rel_tol=1e-6)
    assert math.isclose(result.ci_high, _EXPECTED_CI_HIGH, rel_tol=1e-6)


def test_wilson_interval_rejects_n_success_greater_than_n() -> None:
    with pytest.raises(ValueError):
        wilson_interval(n_success=51, n=50)


def test_wilson_interval_rejects_non_positive_n() -> None:
    with pytest.raises(ValueError):
        wilson_interval(n_success=0, n=0)
