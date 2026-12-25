"""Synthetic, causal tests for the V12 trade-management rules (no real data, no model).

Every rule is checked by hand calculation on short synthetic decision paths, plus
reopening, the 100% cap, extra-turnover costs, causality, selection eligibility and
tie boundaries, gate and verdict boundaries, and enforced order.
"""

from pathlib import Path
import json
import sys

import numpy as np
import pandas as pd
import pytest

_ROOT = Path(__file__).resolve().parents[3]
_MGMT = _ROOT / "scripts" / "research" / "btc_multi_signal" / "management"
if str(_MGMT) not in sys.path:
    sys.path.insert(0, str(_MGMT))

import mgmt_core as mc  # noqa: E402


def _apply(rule, q, closes, entry_fills, d, factor=1.0):
    q = np.asarray(q, dtype=float)
    closes = np.asarray(closes, dtype=float)
    entry_fills = np.asarray(entry_fills, dtype=float)
    d = np.asarray(d, dtype=float)
    m, trades = mc.apply_rule(q, closes, entry_fills, d, rule, factor=factor)
    return np.asarray(m), trades


def _const(n, v):
    return np.full(n, float(v))


# --------------------------------------------------------------- episodes / vol


def test_episodes_zero_own_sign_and_sign_change():
    q = np.array([0.4, 0.4, 0.4, 0.0, 0.0, -0.2, -0.2, 0.3])
    eps = mc.trade_episodes(q)
    assert eps == [(0, 3, 1), (5, 7, -1), (7, 8, 1)]
    # A same-sign run split by a zero run is two trades; direct sign flip is two trades.
    assert mc.trade_episodes(np.array([0.1, 0.1, 0.1])) == [(0, 3, 1)]
    assert mc.trade_episodes(np.array([0.0, 0.0])) == []


def test_daily_vol_hand_example():
    # 720 alternating hourly log returns of +/-a: variance with ddof=1 is 720/719 * a**2.
    a = 0.001
    n = 720
    rets = np.where(np.arange(n) % 2 == 0, a, -a)
    lp = np.concatenate([[0.0], np.cumsum(rets)])
    pc = 100.0 * np.exp(lp)
    vol = mc.daily_vol(pc)
    expected_std = a * np.sqrt(n / (n - 1))
    expected = expected_std * np.sqrt(24)
    assert np.isclose(vol[n], expected, rtol=1e-12)
    # Row n uses exactly the trailing 720 returns (n-720+1 .. n); earlier rows warm-up NaN.
    assert np.isnan(vol[n - 1])
    # Constant price gives zero volatility, not NaN.
    assert np.isclose(mc.daily_vol(np.full(800, 50.0))[-1], 0.0)


# ------------------------------------------------------------------------ R1


def test_r1_exit_threshold_inclusive_and_entry_not_evaluated():
    q = [0.4, 0.4, 0.4, 0.4]
    # Decision 1 close 99.0: move = -1.0% == -1.0 d (d=1%) -> exit inclusive.
    m, trades = _apply("R1", q, [100, 99.0, 105, 105], _const(4, 100), _const(4, 0.01))
    assert np.allclose(m, [0.4, 0.0, 0.0, 0.0])
    assert trades[0]["exited_at"] == 1
    # Slightly inside the threshold: no exit.
    m, _ = _apply("R1", q, [100, 99.1, 105, 105], _const(4, 100), _const(4, 0.01))
    assert np.allclose(m, [0.4, 0.4, 0.4, 0.4])
    # The entry close may precede the entry fill; at the entry decision no move is
    # evaluated (close 50 would be -50% if wrongly used), the first check is index 1.
    m, trades = _apply("R1", q, [50, 50, 50, 50], _const(4, 100), _const(4, 0.01))
    assert np.allclose(m, [0.4, 0.0, 0.0, 0.0])
    assert trades[0]["exited_at"] == 1
    # Move is measured from the entry fill, never from the entry-decision close.
    m, _ = _apply("R1", q[:2], [80, 98.5], _const(2, 100), _const(2, 0.01))
    assert np.allclose(m, [0.4, 0.0])  # -1.5% from fill 100; from close 80 it would be +23%
    # d is fixed at the trade entry: later d values are ignored.
    m, _ = _apply("R1", q, [100, 99.0, 99.0, 99.0], _const(4, 100),
                  [0.01, 0.50, 0.50, 0.50])
    assert np.allclose(m, [0.4, 0.0, 0.0, 0.0])
    # Frozen size changes while the trade is stopped do not reopen it.
    m, _ = _apply("R1", [0.4, 0.9, 0.2, 0.7],
                  [100, 99.0, 130, 140], _const(4, 100), _const(4, 0.01))
    assert np.allclose(m, [0.4, 0.0, 0.0, 0.0])


# ------------------------------------------------------------------------ R2


def test_r2_exit_threshold_inclusive():
    q = [0.4, 0.4, 0.4]
    m, trades = _apply("R2", q, [100, 98.0, 120], _const(3, 100), _const(3, 0.01))
    assert np.allclose(m, [0.4, 0.0, 0.0])
    assert trades[0]["exited_at"] == 1
    m, _ = _apply("R2", q, [100, 98.1, 120], _const(3, 100), _const(3, 0.01))
    assert np.allclose(m, [0.4, 0.4, 0.4])  # -1.9% > -2.0%


# ------------------------------------------------------------------------ R3


def test_r3_grow_threshold_running_best_and_cap():
    q = [0.4, 0.4, 0.4, 0.8]
    # best at idx1 = 1.9% < 2% -> 1.0; at idx2 = 2.0% inclusive -> 1.5;
    # at idx3 best 2.5% persists (running max) -> 1.5 * 0.8 = 1.2 capped to 1.0.
    m, _ = _apply("R3", q, [100, 101.9, 102.0, 102.5], _const(4, 100), _const(4, 0.01))
    assert np.allclose(m, [0.4, 0.4, 0.6, 1.0])
    # The entry-decision close is not a move; best from the entry fill only.
    m, _ = _apply("R3", q[:2], [80, 101.5], _const(2, 100), _const(2, 0.01))
    assert np.allclose(m, [0.4, 0.4])  # best 1.5% from fill 100; close 80 would give 26.9%
    # Short side symmetric; a negative 1.0 base stays at 1.0.
    m, _ = _apply("R3", [-0.4, -0.4, -0.8], [100, 99.0, 98.0],
                  _const(3, 100), _const(3, 0.01))
    assert np.allclose(m, [-0.4, -0.4, -1.0])


# ------------------------------------------------------------------------ R4


def test_r4_protect_activation_and_running_best_giveback_boundary():
    q = [0.4] * 6
    # idx1 best 2.9% (<3) not armed; idx2 best 3.0% armed (move 3% > 1.5%);
    # idx3 best 4.0%; idx4 move 1.9% <= 0.5*4.0% -> exit; idx5 stays closed.
    m, trades = _apply("R4", q, [100, 102.9, 103.0, 104.0, 101.9, 100.0],
                       _const(6, 100), _const(6, 0.01))
    assert np.allclose(m, [0.4, 0.4, 0.4, 0.4, 0.0, 0.0])
    assert trades[0]["exited_at"] == 4
    # Exactly half of the best is given back: close 101.5 after best 103.0 -> exit.
    m, _ = _apply("R4", q[:3], [100, 103.0, 101.5], _const(3, 100), _const(3, 0.01))
    assert np.allclose(m, [0.4, 0.4, 0.0])
    # Just above half given back: 101.6 -> 1.6% > 1.5% -> no exit.
    m, _ = _apply("R4", q[:3], [100, 103.0, 101.6], _const(3, 100), _const(3, 0.01))
    assert np.allclose(m, [0.4, 0.4, 0.4])
    # Not armed before 3d: a deep retracement without ever reaching 3d does not exit.
    m, _ = _apply("R4", q[:3], [100, 102.9, 100.0], _const(3, 100), _const(3, 0.01))
    assert np.allclose(m, [0.4, 0.4, 0.4])
    # Running best keeps updating after activation: armed at 3%, peak 4%, exit at 1.9%.
    m, _ = _apply("R4", q[:4], [100, 103.0, 104.0, 101.9],
                  _const(4, 100), _const(4, 0.01))
    assert np.allclose(m, [0.4, 0.4, 0.4, 0.0])


# ------------------------------------------------------------------------ R5


def test_r5_prove_first_half_then_grow_and_cap():
    q = [0.4, 0.4, 0.4, 0.4, 0.8]
    # entry: half size; best 0.9% <1% -> half; best 1.0% inclusive -> 1.5x;
    # best 2% persists -> 1.5x; q=0.8 -> 1.2 capped to 1.0; no exit even on a crash.
    m, _ = _apply("R5", q, [100, 100.9, 101.0, 102.0, 90.0],
                  _const(5, 100), _const(5, 0.01))
    assert np.allclose(m, [0.2, 0.2, 0.6, 0.6, 1.0])
    # Short side: negative half then negative capped grow.
    m, _ = _apply("R5", [-0.4, -0.4, -0.8], [100, 100.0, 98.0],
                  _const(3, 100), _const(3, 0.01))
    assert np.allclose(m, [-0.2, -0.2, -1.0])


# ------------------------------------------------------------------------ R6


def test_r6_r1_plus_r3_hand():
    q = [0.4, 0.4, 0.4, 0.4]
    # idx1 best 2.1% >=2 -> grow 1.5; idx2 move -1.1% <= -1% -> exit; idx3 closed.
    m, trades = _apply("R6", q, [100, 102.1, 98.9, 95.0], _const(4, 100),
                       _const(4, 0.01))
    assert np.allclose(m, [0.4, 0.6, 0.0, 0.0])
    assert trades[0]["exited_at"] == 2
    # Without the stop, growth persists.
    m, _ = _apply("R6", q[:3], [100, 102.1, 100.5], _const(3, 100), _const(3, 0.01))
    assert np.allclose(m, [0.4, 0.6, 0.6])
    # R6 cap when grown above 100%.
    m, _ = _apply("R6", [0.8, 0.8], [100, 103.0], _const(2, 100), _const(2, 0.01))
    assert np.allclose(m, [0.8, 1.0])


# ------------------------------------------------------ reopening / cap / costs


def test_reopening_only_after_sign_change_or_zero_and_best_resets():
    q = [0.4, 0.4, 0.4, 0.0, 0.4, 0.4, 0.4, -0.4, -0.4]
    closes = [100, 99.0, 150, 200, 200, 197.9, 150, 300, 297.0]
    fills = [100, 100, 100, 200, 200, 200, 200, 300, 300]
    d = [0.01] * 9
    m, trades = _apply("R1", q, closes, fills, d)
    # ep1 [0,3): exit idx1; stays 0 at idx2 despite frozen 0.4.
    # zero idx3: 0. ep2 [4,7): entry idx4 full size, exit idx5 (-1.05%), 0 at idx6.
    # ep3 [7,9): sign flip, new trade opens at idx7 with its own fill 300 and d.
    assert np.allclose(m, [0.4, 0.0, 0.0, 0.0, 0.4, 0.0, 0.0, -0.4, -0.4])
    assert [t["exited_at"] for t in trades] == [1, 5, None]
    # New trade uses its own fixed d: ep2 d=5% survives -1.05% at idx5 and
    # stops only on the -25% close at idx6.
    d2 = [0.01] * 9
    d2[4] = 0.05
    m2, _ = _apply("R1", q, closes, fills, d2)
    assert np.allclose(m2[4:7], [0.4, 0.4, 0.0])
    # R3 best resets between episodes (previous episode best 3% does not leak).
    q3 = [0.4, 0.4, 0.0, 0.4, 0.4]
    m3, _ = _apply("R3", q3, [100, 103.0, 150, 100, 101.9],
                   [100, 100, 150, 100, 100], _const(5, 0.01))
    assert np.allclose(m3, [0.4, 0.6, 0.0, 0.4, 0.4])


def test_never_above_100_percent_exposure_all_rules():
    q = [0.99, 0.99]
    closes = [100, 110.0]  # +10% best: triggers every grow threshold
    for rule in mc.RULES:
        m, _ = _apply(rule, q, closes, _const(2, 100), _const(2, 0.01))
        assert np.all(np.abs(m) <= 1.0 + 1e-15), rule
        assert np.allclose(np.sign(m), 1)
    # Half-size rule at entry stays below; grown part capped at 1.
    m, _ = _apply("R5", q, closes, _const(2, 100), _const(2, 0.01))
    assert np.allclose(m, [0.495, 1.0])


def test_extra_turnover_costs_are_charged():
    # R3 grow 0.4 -> 0.6 at idx1: entry cost 6.5*0.4, extra change cost 6.5*0.2.
    m, _ = _apply("R3", [0.4, 0.4, 0.4, 0.4], [100, 102.0, 102.0, 102.0],
                  _const(4, 100), _const(4, 0.01))
    assert np.allclose(m, [0.4, 0.6, 0.6, 0.6])
    x = mc.pnl_series(m, np.zeros(4), np.zeros(4), cost_bps=6.5)
    assert np.allclose(x, [-2.6, -1.3, 0.0, 0.0])
    frozen = mc.pnl_series(np.full(4, 0.4), np.zeros(4), np.zeros(4), cost_bps=6.5)
    assert np.allclose(frozen, [-2.6, 0.0, 0.0, 0.0])
    # R1 early exit: pays the exit 6.5*0.4 at the decision index.
    m, _ = _apply("R1", [0.4, 0.4, 0.4, 0.4], [100, 99.0, 99.0, 99.0],
                  _const(4, 100), _const(4, 0.01))
    x = mc.pnl_series(m, np.zeros(4), np.zeros(4), cost_bps=6.5)
    assert np.allclose(x, [-2.6, -2.6, 0.0, 0.0])
    # R5: entry half 0.2 then grow to 0.6 -> entry 1.3, extra 0.4*6.5=2.6.
    m, _ = _apply("R5", [0.4, 0.4, 0.4], [100, 101.0, 101.0],
                  _const(3, 100), _const(3, 0.01))
    assert np.allclose(m, [0.2, 0.6, 0.6])
    x = mc.pnl_series(m, np.zeros(3), np.zeros(3), cost_bps=6.5)
    assert np.allclose(x, [-6.5 * 0.2, -6.5 * 0.4, 0.0])


# ------------------------------------------------------------------ causality


def test_causality_future_changes_do_not_affect_past_positions():
    rng = np.random.default_rng(7)
    n = 24
    q = np.array([0.4] * 6 + [0.0] + [-0.4] * 8 + [0.3] * 9)
    closes = 100.0 * np.cumprod(np.r_[1.0, 1.0 + rng.normal(0, 0.004, n - 1)])
    fills = closes * 1.0005
    d = np.full(n, 0.01)
    for rule in mc.RULES:
        m1, _ = mc.apply_rule(q, closes, fills, d, rule)
        for k in (2, 5, 7, 13, 20):
            closes2 = closes.copy()
            fills2 = fills.copy()
            d2 = d.copy()
            closes2[k:] *= 0.3
            fills2[k:] *= 1.7
            d2[k:] *= 3.0
            m2, _ = mc.apply_rule(q, closes2, fills2, d2, rule)
            assert np.array_equal(m1[:k], m2[:k]), (rule, k)
        # Changing future frozen magnitudes (same signs) must not alter past sizes.
        q2 = q.copy()
        q2[13:] = 0.9
        m3, _ = mc.apply_rule(q2, closes, fills, d, rule)
        assert np.array_equal(m1[:13], m3[:13]), rule
    # Growth cannot be triggered by a future close: without the spike, no growth yet.
    qa = [0.4, 0.4, 0.4]
    m_before, _ = _apply("R3", qa, [100, 101.5, 101.5], _const(3, 100), _const(3, 0.01))
    m_after, _ = _apply("R3", qa, [100, 101.5, 110.0], _const(3, 100), _const(3, 0.01))
    assert np.allclose(m_before, [0.4, 0.4, 0.4])
    assert np.allclose(m_after[:2], m_before[:2])
    assert np.allclose(m_after, [0.4, 0.4, 0.6])


# --------------------------------------------- stats, stagnation, trades, top10


def test_stagnation_days_daily_underwater_run():
    days = pd.date_range("2020-01-01", periods=6, freq="D")
    t_dec = pd.DatetimeIndex([d + pd.Timedelta(hours=h)
                              for d in days for h in (0, 4)])
    # daily sums: +1, -2, -1, +3, +3, -1 -> cum 1,-1,-2,1,4,3
    # peak 1,1,1,1,4,4 -> under F,T,T,F,F,T -> longest run 2.
    per_day = [1.0, -2.0, -1.0, 3.0, 3.0, -1.0]
    x = np.repeat(np.array(per_day) / 2.0, 2)
    assert mc.stagnation_days(x, t_dec) == 2
    # All positive: never under water.
    assert mc.stagnation_days(np.ones(12), t_dec) == 0
    # Under water at the end counts its full trailing run.
    x2 = np.repeat(np.array([1.0, -1.0, -1.0, -1.0]) / 2.0, 2)
    t4 = pd.DatetimeIndex([d + pd.Timedelta(hours=h)
                           for d in days[:4] for h in (0, 4)])
    assert mc.stagnation_days(x2, t4) == 3


def test_trade_records_wr_pf_metrics_hand():
    q = np.array([0.5, 0.5, 0.0, 0.5, 0.5])
    m = q.copy()
    R = np.array([0.0, 100.0, 0.0, 0.0, -100.0])
    fu = np.zeros(5)
    t_dec = pd.date_range("2020-01-01 00:00", periods=5, freq="4h")
    recs = mc.trade_records(q, m, R, fu, t_dec, cost_bps=6.5)
    assert [(r["a"], r["b"], r["side"]) for r in recs] == [(0, 2, 1), (3, 5, 1)]
    # ep1: gross (0 + 0.5*100)/100 = 0.5; cost 6.5*(0.5+0+0.5)/100 = 0.065 -> 0.435
    # ep2: gross (0 - 0.5*100)/100 = -0.5; cost 0.065 -> -0.565
    assert np.isclose(recs[0]["pnl"], 0.435)
    assert np.isclose(recs[1]["pnl"], -0.565)
    assert recs[0]["open"] == t_dec[0] and recs[1]["open"] == t_dec[3]
    st = mc.trade_stats(recs)
    assert st["trades"] == 2
    assert np.isclose(st["win_rate"], 50.0)
    assert np.isclose(st["profit_factor"], 0.435 / 0.565)
    # Break-even counts as a loss; no losing trades gives profit_factor None/inf.
    st2 = mc.trade_stats([{"pnl": 0.0}, {"pnl": 1.0}])
    assert np.isclose(st2["win_rate"], 50.0)
    st3 = mc.trade_stats([{"pnl": 1.0}, {"pnl": 2.0}])
    assert st3["win_rate"] == 100.0
    assert st3["profit_factor"] is None or np.isinf(st3["profit_factor"])


def test_summary_metrics_keys_and_ratio():
    m = np.array([0.5, 0.5, 0.5, 0.5])
    q = m.copy()
    R = np.array([10.0, -5.0, 20.0, 0.0])
    fu = np.zeros(4)
    t_dec = pd.date_range("2020-01-01 00:00", periods=4, freq="4h")
    out = mc.summary_metrics(m, q, R, fu, t_dec)
    x = mc.pnl_series(m, R, fu, 6.5)
    annual, sharpe, dd = mc.ev.stats(x)
    assert np.isclose(out["annual"], annual)
    assert np.isclose(out["sharpe"], sharpe)
    assert np.isclose(out["drawdown"], dd)
    assert np.isclose(out["annual_over_dd"], annual / dd)
    assert out["trades"] == 1
    for key in ("annual", "sharpe", "drawdown", "annual_over_dd", "stagnation_days",
                "trades", "win_rate", "profit_factor"):
        assert key in out


def test_top_trades_frozen_order_and_identity():
    recs = [
        {"a": 0, "pnl": 1.0, "open": "d0"},
        {"a": 5, "pnl": 3.0, "open": "d5"},
        {"a": 9, "pnl": 3.0, "open": "d9"},
        {"a": 12, "pnl": -2.0, "open": "d12"},
    ]
    top = mc.top_trades(recs, n=2)
    assert [r["a"] for r in top] == [5, 9]  # ties keep chronological order
    assert [r["open"] for r in top] == ["d5", "d9"]


# ---------------------------------------- placebos / neighbours / scaling


def test_multiplier_series_and_shifted_placebo_cap_and_costs():
    q = np.array([0.5, 0.5, 0.0, 0.5])
    m = np.array([0.5, 0.75, 0.0, 0.25])
    f = mc.multiplier_series(q, m)
    assert np.allclose(f, [1.0, 1.5, 1.0, 0.5])  # zero q -> neutral 1.0
    q6 = np.full(6, 0.5)
    f6 = np.array([1.0, 1.5, 1.0, 1.0, 1.0, 1.0])
    mp = mc.placebo_positions(q6, f6, shift_dec=1)
    assert np.allclose(mp, [0.5, 0.5, 0.75, 0.5, 0.5, 0.5])
    # Cap applies after shifting; zero frozen position stays zero.
    qc = np.array([0.8, 0.0, 0.8])
    fc = np.array([1.5, 1.5, 1.0])
    mp2 = mc.placebo_positions(qc, fc, shift_dec=0)
    assert np.allclose(mp2, [1.0, 0.0, 0.8])
    # placebo_sharpes charges turnover costs and uses 6 decisions per day.
    n = 12
    q12 = np.full(n, 0.5)
    f12 = np.ones(n)
    f12[0] = 1.5
    R = np.zeros(n)
    fu = np.zeros(n)
    obs = mc.placebo_sharpes(q12, f12, R, fu, shifts_days=[1], cost_bps=6.5)
    manual_m = mc.placebo_positions(q12, f12, shift_dec=6)
    manual_x = mc.pnl_series(manual_m, R, fu, 6.5)
    assert np.isclose(obs[0], mc.ev.stats(manual_x)[1])


def test_neighbour_scaling_scales_all_thresholds_together():
    assert mc.scaled_params("R1", 0.5) == {"stop_d": 0.5}
    assert mc.scaled_params("R2", 1.5) == {"stop_d": 3.0}
    assert mc.scaled_params("R3", 0.75) == {"grow_d": 1.5}
    assert mc.scaled_params("R4", 1.25) == {"arm_d": 3.75, "giveback": 0.625}
    assert mc.scaled_params("R4", 0.5) == {"arm_d": 1.5, "giveback": 0.25}
    assert mc.scaled_params("R5", 1.5) == {"prove_d": 1.5}
    assert mc.scaled_params("R6", 0.5) == {"stop_d": 0.5, "grow_d": 1.0}
    # Factor actually modulates the rule: R1 threshold 0.5d exits at -0.5%.
    q = [0.4, 0.4]
    m_def, _ = _apply("R1", q, [100, 99.5], _const(2, 100), _const(2, 0.01))
    m_nb, _ = _apply("R1", q, [100, 99.5], _const(2, 100), _const(2, 0.01),
                     factor=0.5)
    assert np.allclose(m_def, [0.4, 0.4])
    assert np.allclose(m_nb, [0.4, 0.0])


# ------------------------------------------------- selection, gates, verdict


def _met(annual, sharpe, drawdown):
    return {"annual": float(annual), "sharpe": float(sharpe),
            "drawdown": float(drawdown)}


def _insample(frozen_p1, frozen_p2, rules_p1, rules_p2):
    return {
        "P1": {"frozen": frozen_p1, "rules": rules_p1},
        "P2": {"frozen": frozen_p2, "rules": rules_p2},
    }


def test_selection_eligibility_boundaries_ties_and_none():
    f1 = _met(20.0, 1.5, 10.0)  # annual/dd = 2.0
    f2 = _met(20.0, 1.5, 10.0)
    # R1: Sharpe equal (allowed, not lower), ratio strictly higher in both -> eligible.
    r1 = _met(18.2, 1.5, 9.0)  # 2.022 > 2.0
    # R2: Sharpe lower in one period -> not eligible.
    r2a = _met(25.0, 1.49, 8.0)
    # R3: higher Sharpe in both, ratio higher in both -> eligible, gain 0.1.
    r3 = _met(22.0, 1.6, 10.0)  # 2.2 > 2.0
    # R4: tied with R3 within 1e-12 -> R3 wins by fixed order.
    r4 = _met(22.0, 1.6 + 5e-13, 10.0)
    # R5: ratio exactly equal in P1 (18/9 = 2.0) -> not eligible despite Sharpe up.
    r5 = _met(18.0, 1.7, 9.0)
    ins = _insample(f1, f2,
                    {"R1": r1, "R2": r2a, "R3": r3, "R4": r4, "R5": r5},
                    {"R1": r1, "R2": r1, "R3": r3, "R4": r4, "R5": _met(30.0, 1.9, 9.0)})
    sel = mc.select_rule(ins)
    assert sel["eligible"]["R1"] is True
    assert sel["eligible"]["R2"] is False
    assert sel["eligible"]["R3"] is True
    assert sel["eligible"]["R4"] is True
    assert sel["eligible"]["R5"] is False
    assert sel["chosen"] == "R3"
    assert np.isclose(sel["mean_sharpe_gain"]["R3"], 0.1)
    assert np.isclose(sel["mean_sharpe_gain"]["R1"], 0.0)
    # R1 eligible only because Sharpe equal is permitted and ratio strictly higher.
    ins_r1 = _insample(f1, f2, {"R1": r1}, {"R1": r1})
    sel_r1 = mc.select_rule(ins_r1)
    assert sel_r1["chosen"] == "R1"
    # None eligible -> chosen None (verdict NO IMPROVEMENT).
    ins_none = _insample(f1, f2, {"R1": _met(18.0, 1.5, 9.0),
                                  "R2": _met(30.0, 1.4, 5.0)},
                         {"R1": _met(18.0, 1.5, 9.0),
                          "R2": _met(30.0, 1.4, 5.0)})
    sel_none = mc.select_rule(ins_none)
    assert sel_none["chosen"] is None
    assert not any(sel_none["eligible"].values())
    # Rule with higher Sharpe in both but lower/equal ratio in one is not eligible.
    ins_ratio = _insample(_met(20, 1.5, 10), _met(20, 1.5, 10),
                          {"R1": _met(20, 1.6, 10.5)},
                          {"R1": _met(25, 1.6, 10)})
    assert mc.select_rule(ins_ratio)["chosen"] is None


def test_gate_g1_g2_g3_boundaries():
    base = _met(20.0, 1.5, 10.0)
    # G1: Sharpe strictly above and annual >= 95% of frozen (inclusive).
    assert mc.gate_g1(_met(19.0, 1.5000001, 10.0), base) is True
    assert mc.gate_g1(_met(18.999, 1.6, 10.0), base) is False
    assert mc.gate_g1(_met(25.0, 1.5, 10.0), base) is False  # equal Sharpe not above
    # G2: drawdown at least 10% smaller (<= 0.90 * frozen, inclusive).
    assert mc.gate_g2(_met(20.0, 1.5, 9.0), base) is True
    assert mc.gate_g2(_met(20.0, 1.5, 9.0001), base) is False
    # G3: net strictly above frozen.
    assert mc.gate_g3(1.0, 0.999999) is True
    assert mc.gate_g3(1.0, 1.0) is False


def test_gate_g4_placebo_pvalue_boundary():
    null = np.full(1000, 1.0)
    p0 = mc.dc.p_value_one_sided(2.0, null)
    assert np.isclose(p0, 1.0 / 1001.0)
    assert mc.gate_g4(p0) is True
    null99 = np.full(1000, 1.0)
    null99[:99] = 2.0
    p99 = mc.dc.p_value_one_sided(2.0, null99)
    assert np.isclose(p99, 100.0 / 1001.0)
    assert p99 <= 0.10 and mc.gate_g4(p99) is True
    null100 = np.full(1000, 1.0)
    null100[:100] = 2.0
    p100 = mc.dc.p_value_one_sided(2.0, null100)
    assert np.isclose(p100, 101.0 / 1001.0)
    assert p100 > 0.10 and mc.gate_g4(p100) is False
    # Inclusive boundary 0.10 itself passes.
    assert mc.gate_g4(0.10) is True
    assert mc.gate_g4(0.1000001) is False


def test_gate_g5_neighbours_and_verdict_boundaries():
    fs, fd = 1.5, 10.0
    three = [(1.6, 9.0), (1.6, 9.0), (1.6, 9.0), (1.4, 9.0)]
    assert mc.gate_g5(three, fs, fd) is True
    two = [(1.6, 9.0), (1.6, 9.0), (1.6, 10.0), (1.5, 9.0)]
    assert mc.gate_g5(two, fs, fd) is False  # equal dd and equal Sharpe do not count
    assert mc.gate_g5([(1.6, 9.0), (1.6, 9.0), (1.6, 10.5), (1.5, 9.0)],
                      fs, fd) is False
    all5 = {"G1": True, "G2": True, "G3": True, "G4": True, "G5": True}
    assert mc.verdict("R1", all5) == "IMPROVES"
    prom = {"G1": True, "G2": True, "G3": False, "G4": True, "G5": False}
    assert mc.verdict("R1", prom) == "PROMISING"
    not_conf = {"G1": True, "G2": True, "G3": True, "G4": False, "G5": True}
    assert mc.verdict("R1", not_conf) == "NOT CONFIRMED"
    not_conf2 = {"G1": False, "G2": True, "G3": True, "G4": True, "G5": True}
    assert mc.verdict("R1", not_conf2) == "NOT CONFIRMED"
    prom2 = {"G1": True, "G2": True, "G3": True, "G4": True, "G5": False}
    assert mc.verdict("R1", prom2) == "PROMISING"
    assert mc.verdict(None, None) == "NO IMPROVEMENT"


# ------------------------------------------------------------ order / reproduce


def test_reproduction_tolerance_and_trade_count_boundaries():
    exp = {"annual": 20.68, "sharpe": 1.265, "drawdown": 11.32}
    obs = {"annual": 20.68, "sharpe": 1.265, "drawdown": 11.32, "trades": 192}
    assert mc.check_reproduction_metrics(obs, exp, expected_trades=192, tol=0.02)
    ok_edge = dict(obs, annual=20.68 + 0.02)
    assert mc.check_reproduction_metrics(ok_edge, exp, expected_trades=192, tol=0.02)
    bad = dict(obs, annual=20.68 + 0.0200001)
    with pytest.raises(mc.ReproductionError):
        mc.check_reproduction_metrics(bad, exp, expected_trades=192, tol=0.02)
    bad_tr = dict(obs, trades=193)
    with pytest.raises(mc.ReproductionError):
        mc.check_reproduction_metrics(bad_tr, exp, expected_trades=192, tol=0.02)


def test_enforced_order_and_selection_file_required_before_oos(tmp_path):
    f = _met(20.0, 1.5, 10.0)
    r = _met(22.0, 1.6, 10.0)
    ins = _insample(f, f, {"R1": r}, {"R1": r})
    sel_path = tmp_path / "selection.json"
    events = []

    def reproduce():
        events.append("reproduce")

    def insample_fn():
        events.append("insample")
        return ins

    def oos_fn(payload):
        events.append("oos")
        assert sel_path.exists()
        data = json.loads(sel_path.read_text(encoding="utf-8"))
        assert data["chosen"] == payload["chosen"] == "R1"
        assert isinstance(data["timestamp"], str) and data["timestamp"].strip()
        return {"ok": True}

    out = mc.run_ordered(sel_path, reproduce, insample_fn, oos_fn,
                         timestamp="2026-12-25T15:00:00Z")
    assert events == ["reproduce", "insample", "oos"]
    assert out["oos"] == {"ok": True}
    saved = json.loads(sel_path.read_text(encoding="utf-8"))
    assert saved["chosen"] == "R1"
    assert saved["timestamp"] == "2026-12-25T15:00:00Z"

    # Reproduction failure stops before in-sample, selection file and OOS.
    sel2 = tmp_path / "selection2.json"
    called = []

    def bad_reproduce():
        raise mc.ReproductionError("outside tolerance")

    with pytest.raises(mc.ReproductionError):
        mc.run_ordered(sel2, bad_reproduce,
                       lambda: called.append("insample"),
                       lambda p: called.append("oos"))
    assert not sel2.exists()
    assert called == []

    # No rule selected: file records chosen None and OOS still cannot start without it.
    ins_none = _insample(f, f, {"R1": _met(10.0, 1.0, 12.0)},
                         {"R1": _met(10.0, 1.0, 12.0)})
    sel3 = tmp_path / "selection3.json"
    seen = {}
    mc.run_ordered(sel3, lambda: None, lambda: ins_none,
                   lambda p: seen.setdefault("payload", p))
    assert seen["payload"]["chosen"] is None
    assert json.loads(sel3.read_text(encoding="utf-8"))["chosen"] is None

    # OOS stage refuses without a valid timestamped selection file.
    with pytest.raises(mc.OrderViolation):
        mc.load_selection_for_oos(tmp_path / "missing.json")
    untimed = tmp_path / "untimed.json"
    untimed.write_text(json.dumps({"chosen": "R1"}), encoding="utf-8")
    with pytest.raises(mc.OrderViolation):
        mc.load_selection_for_oos(untimed)
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not json", encoding="utf-8")
    with pytest.raises(mc.OrderViolation):
        mc.load_selection_for_oos(bad_json)
    good = tmp_path / "good.json"
    good.write_text(json.dumps({"chosen": "R2",
                                "timestamp": "2026-12-25T15:00:00Z"}),
                    encoding="utf-8")
    assert mc.load_selection_for_oos(good)["chosen"] == "R2"
