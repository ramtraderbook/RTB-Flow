"""Synthetic tests for the V5 stress-test evaluation primitives.

Pure numpy/pandas logic only: does not require LightGBM or scikit-learn.
"""

from pathlib import Path
import sys

import numpy as np

_ROOT = Path(__file__).resolve().parents[3]
_STRESS_DIR = _ROOT / "scripts" / "research" / "btc_multi_signal" / "stress"
if str(_STRESS_DIR) not in sys.path:
    sys.path.insert(0, str(_STRESS_DIR))

import evaluate as ev  # noqa: E402
import gates as gt  # noqa: E402


def test_late_execution_pnl_and_funding_by_hand():
    # o5[i] = open at minute 5 of hour i; hourly funding F in bps.
    n = 20
    o5 = np.arange(1, n + 1, dtype=float)
    F = np.zeros(n)
    F[4] = 10.0
    F[6] = -3.0
    F[8] = 5.0
    F[10] = 7.0
    F[13] = 2.0
    F[16] = 4.0
    F[18] = 1.0
    idx = np.array([2, 6])
    nx = np.array([6, 10])
    position = np.array([0.5, 0.5])

    # Frozen offset 1 (executed 5 minutes after the decision hour).
    R, fu = ev.period_returns_funding(o5, F, idx, nx, offset=1)
    assert np.allclose(R, [1e4 * (8 / 4 - 1), 1e4 * (12 / 8 - 1)])  # 10000, 5000
    # funding hours: cf[nx+2]-cf[idx+2] -> F[4..7] and F[8..11]
    assert np.allclose(fu, [10 - 3, 5 + 7])  # 7, 12
    x = ev.pnl_series(position, R, fu, cost_bps=6.5)
    assert np.allclose(x, [0.5 * 10000 - 0.5 * 7 - 6.5 * 0.5,
                          0.5 * 5000 - 0.5 * 12 - 0.0])
    assert np.allclose(x, [4993.25, 2494.0])

    # 1 h late: offset 2, funding range shifted by the same hour.
    R, fu = ev.period_returns_funding(o5, F, idx, nx, offset=2)
    assert np.allclose(R, [1e4 * (9 / 5 - 1), 1e4 * (13 / 9 - 1)])
    # cf[nx+3]-cf[idx+3] -> F[5..8] = -3+5=2, F[9..12] = 7
    assert np.allclose(fu, [2.0, 7.0])
    x = ev.pnl_series(position, R, fu, cost_bps=6.5)
    assert np.allclose(x, [0.5 * 1e4 * (9 / 5 - 1) - 1.0 - 3.25,
                          0.5 * 1e4 * (13 / 9 - 1) - 3.5])

    # 4 h late: offset 5.
    R, fu = ev.period_returns_funding(o5, F, idx, nx, offset=5)
    assert np.allclose(R, [1e4 * (12 / 8 - 1), 1e4 * (16 / 12 - 1)])
    # cf[nx+6]-cf[idx+6] -> F[8..11] = 5+7=12, F[12..15] = 2
    assert np.allclose(fu, [12.0, 2.0])
    x = ev.pnl_series(position, R, fu, cost_bps=13.0)
    assert np.allclose(x, [0.5 * 5000 - 6.0 - 13.0 * 0.5,
                          0.5 * 1e4 * (16 / 12 - 1) - 1.0])

    # stats: simple annualization, Sharpe and drawdown of the cumulative sum.
    annual, sharpe, dd = ev.stats(np.array([1.0, -2.0, 3.0]))
    assert np.isclose(annual, np.mean([1.0, -2.0, 3.0]) * 2190.0 / 100.0)
    assert np.isclose(sharpe, np.mean([1.0, -2.0, 3.0]) / np.std([1.0, -2.0, 3.0]) * np.sqrt(2190.0))
    assert np.isclose(dd, 2.0 / 100.0)


def test_episode_splitting_and_removal():
    p = np.array([0.5, 0.5, 0.0, -0.3, -0.3, 0.2, 0.2, 0.7])
    assert ev.episode_slices(p) == [(0, 2), (2, 3), (3, 5), (5, 8)]

    x = np.array([10.0, 10.0, 5.0, -2.0, -2.0, 1.0, 1.0, 1.0])
    # episode totals: [20, 5, -4, 3]
    out = ev.remove_episodes(x, p, n_best=1, n_worst=0)
    assert np.allclose(out, [0.0, 0.0, 5.0, -2.0, -2.0, 1.0, 1.0, 1.0])
    out = ev.remove_episodes(x, p, n_best=0, n_worst=1)
    assert np.allclose(out, [10.0, 10.0, 5.0, 0.0, 0.0, 1.0, 1.0, 1.0])
    out = ev.remove_episodes(x, p, n_best=2, n_worst=1)
    # best two: [20, 3] -> episodes 0 and 3; worst: [-4] -> episode 2
    assert np.allclose(out, [0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 1.0, 1.0])
    out = ev.remove_episodes(x, p, n_best=1, n_worst=1)
    assert np.allclose(out, [0.0, 0.0, 5.0, 0.0, 0.0, 1.0, 1.0, 1.0])


def test_causal_state_labels():
    lb = 1440
    n = 3 * lb + 10
    close = np.full(n, 100.0)
    # decisions at lb, lb+1, lb+2, lb+3 -> returns +15%, +16%, -15%, -16%
    idx = np.array([lb, lb + 1, lb + 2, lb + 3])
    close[lb] = 114.0
    close[lb + 1] = 117.0
    close[lb + 2] = 86.0
    close[lb + 3] = 82.0
    labels, rets = ev.market_state_labels(close, idx)
    assert labels.tolist() == ["sideways", "up", "sideways", "down"]
    assert np.allclose(rets, [0.14, 0.17, -0.14, -0.18])

    # Changing any future price must not change earlier labels.
    close2 = close.copy()
    close2[lb + 3:] = 1e6
    labels2, _ = ev.market_state_labels(close2, idx[:3])
    assert labels2.tolist() == labels[:3].tolist()


def test_gate_and_verdict_boundaries():
    # G1: 1h late >= 70% of frozen annual and 4h late > 0.
    assert gt.gate_late(19.3, 0.7 * 19.3, 0.001) is True
    assert gt.gate_late(19.3, 0.7 * 19.3 - 1e-9, 1.0) is False
    assert gt.gate_late(19.3, 100.0, 0.0) is False

    # G2: annual >= 8 and Sharpe >= 0.5.
    assert gt.gate_cost(8.0, 0.5) is True
    assert gt.gate_cost(8.0 - 1e-9, 0.5) is False
    assert gt.gate_cost(8.0, 0.5 - 1e-9) is False

    # G3: annual > 0 in both concentration checks.
    assert gt.gate_concentration(0.001, 0.001) is True
    assert gt.gate_concentration(0.0, 1.0) is False
    assert gt.gate_concentration(1.0, 0.0) is False
    assert gt.gate_concentration(-0.1, 1.0) is False

    # G4: >= 8 of 10 Sharpe >= 0.5 and median >= 0.8.
    assert gt.gate_nearby([0.5, 0.5, 0.5, 0.5, 0.8, 0.8, 0.8, 0.8, 0.9, 0.9]) is True
    assert gt.gate_nearby([0.4, 0.4, 0.4, 0.5, 0.8, 0.8, 0.8, 0.8, 0.9, 0.9]) is False  # 7 >= 0.5
    assert gt.gate_nearby([0.5, 0.5, 0.5, 0.5, 0.5, 0.9, 0.9, 0.9, 0.9, 0.9]) is False  # median 0.7
    assert gt.gate_nearby([0.5, 0.5, 0.5, 0.5, 0.8, 0.8, 0.9, 0.9, 0.9, 0.9]) is True  # median exactly 0.8

    # G5: >= 2 states positive and no populated state < -10.
    assert gt.gate_market_state({"up": 10.0, "down": 0.1, "sideways": -9.9},
                                {"up": 10, "down": 10, "sideways": 10}) is True
    assert gt.gate_market_state({"up": -10.0, "down": 5.0, "sideways": 5.0},
                                {"up": 10, "down": 10, "sideways": 10}) is True
    assert gt.gate_market_state({"up": -10.0001, "down": 5.0, "sideways": 5.0},
                                {"up": 10, "down": 10, "sideways": 10}) is False
    assert gt.gate_market_state({"up": 0.0, "down": 0.0, "sideways": 0.0},
                                {"up": 10, "down": 10, "sideways": 10}) is False
    assert gt.gate_market_state({"up": 10.0, "down": -50.0, "sideways": 5.0},
                                {"up": 10, "down": 0, "sideways": 10}) is True
    assert gt.gate_market_state({"up": 10.0, "down": -5.0, "sideways": 0.0},
                                {"up": 10, "down": 10, "sideways": 0}) is False

    # G6: strategy Sharpe strictly above BTC and alpha t >= 1.65.
    assert gt.gate_vs_btc(1.32, 1.0, 1.65) is True
    assert gt.gate_vs_btc(1.32, 1.0, 1.6499) is False
    assert gt.gate_vs_btc(1.0, 1.0, 2.0) is False
    assert gt.gate_vs_btc(0.9, 1.0, 2.0) is False

    # Verdict.
    assert gt.verdict(6) == "HOLDS"
    assert gt.verdict(5) == "MIXED"
    assert gt.verdict(4) == "FAILS"
    assert gt.verdict(0) == "FAILS"


def test_percentile_window_causality():
    rng = np.random.default_rng(7)
    values = rng.normal(size=400)
    values[120] = np.nan
    pc = ev.causal_percentile(values, window=100, min_obs=50)

    # Unchanged by future data: modifying values after k cannot alter pc[:k+1].
    k = 200
    values2 = values.copy()
    values2[k + 1:] = values2[k + 1:] * -1000.0 + 5.0
    pc2 = ev.causal_percentile(values2, window=100, min_obs=50)
    assert np.allclose(pc[:k + 1], pc2[:k + 1], equal_nan=True)

    # Hand check at i=60: window covers values[0:60] minus the NaN at 120 (not yet).
    w = values[0:60]
    w = w[np.isfinite(w)]
    assert len(w) >= 50
    assert np.isclose(pc[60], (w < values[60]).mean())

    # Hand check at i=160: window=100 uses values[60:160] only.
    w = values[60:160]
    w = w[np.isfinite(w)]
    assert np.isclose(pc[160], (w < values[160]).mean())

    # Different window changes the result where the old window included older data.
    values3 = np.arange(300, dtype=float)
    pc_short = ev.causal_percentile(values3, window=50, min_obs=50)
    assert np.isnan(pc_short[49])  # only 49 prior observations
    assert np.isclose(pc_short[60], 1.0)  # strictly increasing: all prior smaller

    # Minimum observations and non-finite current value.
    assert np.isnan(ev.causal_percentile(np.arange(10, dtype=float), window=100, min_obs=10)[5])
    assert np.isnan(pc[120])
