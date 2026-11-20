import numpy as np
import pytest

from backend_nautilus.analysis.stats.dsr import run_dsr


def test_dsr_provenance_known_series():
    returns = np.array([1., -2., 3., 4., -1.])
    result = run_dsr(returns, 5)
    assert result.n_observations == 5
    assert result.sharpe_per_observation == pytest.approx(np.mean(returns) / np.std(returns, ddof=1))
    assert result.skewness == pytest.approx(result.skew)
    assert result.raw_kurtosis == pytest.approx(result.kurtosis)
    assert result.benchmark_sharpe == result.psr_benchmark
    assert 0 <= result.psr_vs_zero <= 1
    assert result.n_trials == 5
    assert result.trial_definition == 'caller-supplied'


def test_degenerate_provenance():
    result = run_dsr(np.ones(4), 5)
    assert result.n_observations == 4
    assert result.dsr is None
    assert result.sharpe_per_observation is None
    assert result.skewness is None and result.raw_kurtosis is None
    assert result.benchmark_sharpe is None and result.psr_vs_zero is None
