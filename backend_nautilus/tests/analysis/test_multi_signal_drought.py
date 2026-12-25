"""Synthetic, causal tests for the V6 drought overlays (no real data, no model imports)."""

from pathlib import Path
import json
import sys

import numpy as np
import pandas as pd
import pytest

_ROOT = Path(__file__).resolve().parents[3]
_DROUGHT_DIR = _ROOT / "scripts" / "research" / "btc_multi_signal" / "drought"
if str(_DROUGHT_DIR) not in sys.path:
    sys.path.insert(0, str(_DROUGHT_DIR))

import drought_core as dc  # noqa: E402


def _times(n_days, start="2020-01-01"):
    """Hourly timestamp index ending at each hour (row 0 = 01:00)."""
    return pd.date_range(start, periods=n_days * 24, freq="h") + pd.Timedelta(hours=1)


def test_o1_er_hand_example_and_daily_multiplier_turnover():
    # 240 flat hours then +10% log move over the last hour; 10-day ER = |log(110/100)| / |log(110/100)| = 1.
    pc = np.array([100.0] * 240 + [110.0])
    # row 240 is the close; 10-day lookback = 240 hours.
    assert np.isclose(dc.er_at(pc, 240, lookback_days=10), 1.0)
    # Up and back down over the 240 returns: net 10-day log return is 0 -> ER = 0.
    a = np.log(110.0 / 100.0) / 60.0
    up = 100.0 * np.exp(a * np.arange(0, 61))
    down = 100.0 * np.exp(a * (60 - np.arange(1, 61)))
    pc2 = np.concatenate([np.full(121, 100.0), up[1:], down])
    assert len(pc2) == 241
    assert np.isclose(dc.er_at(pc2, 240, lookback_days=10), 0.0, atol=1e-10)

    # Daily multiplier: quiet day gets 0.5, other day 1.0; extra turnover is charged.
    t_dec = pd.to_datetime(["2021-01-01 00:00", "2021-01-01 04:00",
                            "2021-01-02 00:00", "2021-01-02 04:00"])
    base_pos = np.array([1.0, 1.0, 1.0, 1.0])
    mult = dc.o1_multiplier(t_dec, {pd.Timestamp("2021-01-01").date(): True})
    assert mult.tolist() == [0.5, 0.5, 1.0, 1.0]
    pos = mult * base_pos
    assert pos.tolist() == [0.5, 0.5, 1.0, 1.0]
    R = np.zeros(4)
    fu = np.zeros(4)
    x = dc.ev.pnl_series(pos, R, fu, cost_bps=6.5)
    # entry 0.5, no change, up 0.5 (cost 3.25), no change
    assert np.allclose(x, [-3.25, 0.0, -3.25, 0.0])


def test_quiet_flag_bottom_third_hand_and_warmup():
    # Previous 180 values 1..180; current 50 -> 49 values strictly below -> 49/180 < 1/3 -> quiet.
    prev = list(range(1, 181))
    assert dc.is_bottom_fraction(prev, 50, cut=1 / 3) is True
    # current 60 -> 59/180 < 1/3 -> quiet; current 61 -> 60/180 == 1/3 -> not quiet (strict).
    assert dc.is_bottom_fraction(prev, 60, cut=1 / 3) is True
    assert dc.is_bottom_fraction(prev, 61, cut=1 / 3) is False
    # Ties are not counted strictly below (current equals 40: 39/180 < 1/3 actually quiet;
    # use current=61 vs prev including 61? Check a tie at rank exactly 1/3 boundary.)
    prev2 = [1] * 60 + [100] * 120  # 60 of 180 are strictly below 100 -> 1/3, not quiet
    assert dc.is_bottom_fraction(prev2, 100, cut=1 / 3) is False
    # Warm-up: fewer than 180 previous days -> no action (not quiet).
    assert dc.is_bottom_fraction([1] * 179, 0, cut=1 / 3) is False


def test_o2_blocked_entry_and_open_position_untouched_by_hand():
    # One rule: entry 0.8, exit 0.4. av=1 -> size a=0.2.
    pc = np.array([0.9, 0.9, 0.1, 0.1, 0.9])
    av = np.ones(5)
    quiet = np.array([True, False, False, False, True])
    # i0: wants long, blocked -> flat 0
    # i1: wants long, allowed -> +0.2
    # i2: u=0.1 <= 1-0.4 -> wants short from long; allowed -> -0.2 (reversal)
    # i3: u=0.1 wants short while already short? c<=0 and u<=0.6 -> c=-a no change
    # i4: u=0.9 wants long from short, quiet -> open short untouched (-0.2)
    q = dc.rule_position_o2(pc, av, 0.8, 0.4, quiet)
    assert np.allclose(q, [0.0, 0.2, -0.2, -0.2, -0.2])

    # Quiet day and flat rule: stays flat until non-quiet entry.
    q2 = dc.rule_position_o2(np.array([0.9, 0.9]), np.ones(2), 0.8, 0.4,
                             np.array([True, False]))
    assert np.allclose(q2, [0.0, 0.2])

    # twelve_rule_position_o2 with no quiet equals the frozen 12-rule average.
    rng = np.random.default_rng(3)
    pc3 = rng.uniform(0, 1, 40)
    pc3[5] = np.nan
    av3 = rng.uniform(0.1, 1.0, 40)
    base = dc.ev.twelve_rule_position(pc3, av3)
    o2 = dc.twelve_rule_position_o2(pc3, av3, np.zeros(40, dtype=bool))
    assert np.allclose(base, o2)


def test_o3_band_hand_example():
    target = np.array([0.05, 0.12, 0.15, 0.0, -0.2, -0.15, 0.2, 0.25, 0.12])
    # q starts 0: 0.05 <=0.10 stays 0
    # 0.12 >0.10 -> 0.12
    # 0.15 diff 0.03 <=0.10 -> stays 0.12
    # target 0 -> forced to 0
    # -0.2 from 0: |diff| 0.2>0.10 -> -0.2 (opposite too)
    # -0.15 diff 0.05 -> -0.2
    # 0.2 opposite sign -> 0.2 (forced)
    # 0.25 diff 0.05 -> 0.2
    # 0.12 diff 0.08 <=0.10 -> 0.2
    q = dc.overlay_o3(target, band=0.10)
    assert np.allclose(q, [0.0, 0.12, 0.12, 0.0, -0.2, -0.2, 0.2, 0.2, 0.2])

    # Initial small opposite/sign entry rule and zero exact.
    assert np.allclose(dc.overlay_o3(np.array([-0.09, -0.1000001])),
                       [0.0, -0.1000001])


def test_spearman_hand_and_o4_skill_brake_availability():
    # Perfect decreasing rank relation -> -1.
    assert np.isclose(dc.spearman(np.array([1, 2, 3, 4]), np.array([4, 3, 2, 1])), -1.0)
    # Ties average ranks: x ranks [1.5,1.5,4,3], y [1,4,2,3]
    # Pearson of ranks = -0.2? compute by hand separately:
    x = np.array([1.0, 1.0, 5.0, 3.0])
    y = np.array([1.0, 6.0, 2.0, 4.0])
    rx = np.array([1.5, 1.5, 4.0, 3.0])
    ry = np.array([1.0, 4.0, 2.0, 3.0])
    expected = np.corrcoef(rx, ry)[0, 1]
    assert np.isclose(dc.spearman(x, y), expected)

    # Four decisions; correlation is negative (scores up, returns down).
    t_all = pd.date_range("2021-01-01 01:00", periods=120, freq="h")
    # Decisions at 04, 08, 12, 16 (hour % 4 == 0). Build o5 so forward 24h returns
    # are decreasing while scores increase.
    scores = {pd.Timestamp("2021-01-01 04:00"): 1.0,
              pd.Timestamp("2021-01-01 08:00"): 2.0,
              pd.Timestamp("2021-01-01 12:00"): 3.0,
              pd.Timestamp("2021-01-01 16:00"): 4.0}
    dec_t = pd.Series(t_all[t_all.hour % 4 == 0].to_numpy())
    dec_s = pd.Series([scores.get(pd.Timestamp(x), np.nan) for x in dec_t])
    # o5 indexed by t_all row; execution price for decision row i is o5[i+1].
    o5 = np.ones(len(t_all)) * 100.0
    # Make 24h forward return for the 4 score decisions decreasing.
    for ts, val in zip(dec_t, [1.04, 1.03, 1.02, 1.01]):
        row = int(np.flatnonzero(t_all == ts)[0])
        o5[row + 1 + 24] = 100.0 * val
    # Update at 2021-01-03 00:00: all four completed? 16:00 + 24h + 5m = next day 16:05,
    # by 2021-01-03 00:00 yes. Use min_obs=4 for the hand test.
    corr = dc.o4_correlation(dec_t.to_numpy(), dec_s.to_numpy(), t_all.to_numpy(),
                             o5, pd.Timestamp("2021-01-03 00:00"),
                             lookback_days=90, ret_hours=24, min_obs=4)
    assert corr < 0.0
    mult = dc.o4_multiplier_from_corr(corr)
    assert mult == 0.5
    assert dc.o4_multiplier_from_corr(0.0) == 0.5
    assert dc.o4_multiplier_from_corr(0.01) == 1.0
    assert dc.o4_multiplier_from_corr(np.nan) == 1.0

    # Availability: at 2021-01-02 16:00 the 04:00 decision's 24h return completes at
    # 2021-01-02 04:05 and is available, but the 08:00 decision completes at 08:05,
    # and the 16:00 decision's own return is not completed. Check with a deliberately
    # future-corrupted return that must not enter the earlier correlation.
    corr_early = dc.o4_correlation(dec_t.to_numpy(), dec_s.to_numpy(), t_all.to_numpy(),
                                   o5, pd.Timestamp("2021-01-02 04:00"),
                                   lookback_days=90, ret_hours=24, min_obs=1)
    # At 04:00 on Jan 2, the Jan 1 04:00 decision's return completes 04:05 > 04:00,
    # so no completed pair exists yet.
    assert np.isnan(corr_early)


def test_o5_loss_brake_completion_and_peak_at_window_start():
    # Base pnl per decision in bps; peak starts at 0 at window start.
    x = np.array([-600.0, -600.0, -200.0, 0.0, 100.0])  # points: -6, -6, -2, 0, 1
    t_dec = pd.date_range("2021-01-01 00:00", periods=5, freq="4h")
    m = dc.o5_multiplier(x, t_dec, threshold_pts=10.0)
    # j=0,1: no completed periods -> 0 drawdown -> 1.0
    # j=2: completed i<=0 -> -6 pts, peak 0, dd 6 <=10 -> 1.0
    # j=3: completed i<=1 -> -12 pts, dd 12 >10 -> 0.5
    # j=4: completed i<=2 -> -14 pts, dd 14 >10 -> 0.5
    assert m.tolist() == [1.0, 1.0, 1.0, 0.5, 0.5]
    # Peak starts at window start: a loss already before window doesn't count.
    x2 = np.array([-600.0, -600.0, -200.0])
    m2 = dc.o5_multiplier(x2, t_dec[:3], threshold_pts=10.0)
    assert m2.tolist() == [1.0, 1.0, 1.0]
    # Boundary: exactly 10 points below peak does not brake (strict > 10).
    xb = np.array([-1000.0, 0.0, 0.0])
    assert dc.o5_multiplier(xb, t_dec[:3], threshold_pts=10.0).tolist() == [1.0, 1.0, 1.0]
    xb2 = np.array([-1000.1, 0.0, 0.0])
    assert dc.o5_multiplier(xb2, t_dec[:3], threshold_pts=10.0).tolist() == [1.0, 1.0, 0.5]


def test_o6_is_o1_then_o3():
    base = np.array([0.02, 0.25, 0.25, 0.0, 0.15])
    t_dec = pd.to_datetime(["2021-01-01 00:00", "2021-01-01 04:00",
                            "2021-01-01 08:00", "2021-01-02 00:00",
                            "2021-01-02 04:00"])
    quiet = {pd.Timestamp("2021-01-01").date(): True}
    m = dc.o1_multiplier(t_dec, quiet)
    target = m * base  # [0.01, 0.125, 0.125, 0.0, 0.15]
    pos = dc.overlay_o6(base, t_dec, quiet, band=0.10)
    # O3 on target: 0.01<=0.10 ->0; 0.125>0.10 ->0.125; 0.125 stays;
    # 0 -> 0; 0.15 diff 0.15>0.10 -> 0.15.
    assert np.allclose(pos, [0.0, 0.125, 0.125, 0.0, 0.15])


def test_causality_each_overlay_future_changes_do_not_affect_past():
    rng = np.random.default_rng(11)
    n_days = 200
    t = _times(n_days)
    pc = 100.0 * np.exp(np.cumsum(rng.normal(0, 0.002, len(t))))
    # O1: future pc change must not change quiet flags for earlier days.
    dates = pd.date_range(t[0].normalize(), t[-1].normalize(), freq="D")
    q0 = dc.quiet_map(pc, t, dates)
    pc2 = pc.copy()
    pc2[-24 * 20:] *= np.exp(0.5)
    q1 = dc.quiet_map(pc2, t, dates)
    cutoff = dates[-25]
    assert all(q0[d] == q1[d] for d in dates if d <= cutoff)

    # O2: future quiet flags do not change earlier positions; changing future pc
    # does not change earlier quiet flags/positions.
    pc_dec = np.array([0.9, 0.85, 0.5, 0.1])
    av = np.ones(4)
    quiet_future_a = {pd.Timestamp("2021-01-01").date(): False}
    quiet_future_b = {pd.Timestamp("2021-01-01").date(): False,
                      pd.Timestamp("2021-01-02").date(): True}
    p_a = dc.twelve_rule_position_o2(pc_dec, av,
                                     np.array([False, False, False, False]))
    p_b = dc.twelve_rule_position_o2(pc_dec, av,
                                     np.array([False, False, False, True]))
    assert np.allclose(p_a[:3], p_b[:3])

    # O3: changing a later target does not change earlier positions.
    target = np.array([0.2, 0.21, 0.22, 0.25, -0.2])
    target2 = target.copy()
    target2[-1] = 0.9
    assert np.allclose(dc.overlay_o3(target)[:-1], dc.overlay_o3(target2)[:-1])

    # O5: changing a later base pnl does not change earlier multipliers.
    x = np.array([-300.0, -300.0, -300.0, -500.0, 100.0, 100.0])
    t_dec = pd.date_range("2021-01-01 00:00", periods=6, freq="4h")
    m0 = dc.o5_multiplier(x, t_dec)
    x2 = x.copy()
    x2[-1] = 1e9
    m1 = dc.o5_multiplier(x2, t_dec)
    assert np.allclose(m0[:-2], m1[:-2])

    # O4: changing returns/scores after an update time does not change earlier
    # daily multipliers.
    dates_dec = pd.date_range("2021-01-01", periods=30, freq="D")
    dec_rows = np.flatnonzero(t.hour % 4 == 0)
    sig_full = np.full(len(t), np.nan)
    sig_full[dec_rows] = (np.linspace(-1, 1, len(dec_rows))
                          + rng.normal(0, 0.01, len(dec_rows)))
    o5 = 100.0 * np.exp(np.cumsum(rng.normal(0, 0.001, len(t))))
    m_a = dc.o4_daily_multipliers(t, sig_full, o5, dates_dec,
                                  lookback_days=10, ret_hours=24, min_obs=5)
    sig_b = sig_full.copy()
    o5_b = o5.copy()
    cut_date = dates_dec[20]
    cut_pos = int(np.searchsorted(t, np.datetime64(cut_date)))
    sig_b[cut_pos:] += 100.0
    o5_b[cut_pos:] *= 2.0
    m_b = dc.o4_daily_multipliers(t, sig_b, o5_b, dates_dec,
                                  lookback_days=10, ret_hours=24, min_obs=5)
    for i, d in enumerate(dates_dec):
        if d <= cut_date:
            assert (np.isnan(m_a[i]) and np.isnan(m_b[i])) or m_a[i] == m_b[i]

    # O6: future base target/quiet changes do not change earlier positions.
    base_t = rng.uniform(-0.3, 0.3, 12)
    t6 = pd.date_range("2021-01-01 00:00", periods=12, freq="4h")
    quiet6 = {pd.Timestamp("2021-01-01").date(): True}
    p6 = dc.overlay_o6(base_t, t6, quiet6)
    base_t2 = base_t.copy()
    base_t2[-2:] = 0.9
    p6b = dc.overlay_o6(base_t2, t6, quiet6)
    assert np.allclose(p6[:-2], p6b[:-2])


def _m(annual, sharpe, dd, turnover=1.0):
    return dict(annual=annual, sharpe=sharpe, drawdown=dd, turnover=turnover)


def test_selection_rule_eligibility_boundaries_none_and_ties():
    base = _m(20.0, 1.5, 10.0)
    # Exactly at boundaries: Sharpe == base, dd == 0.85*base, annual == 0.8*base -> eligible.
    metrics = {"O1": _m(16.0, 1.5, 8.5), "O2": _m(15.99, 1.5, 8.5)}
    sel = dc.select_overlay(metrics, base)
    assert sel["chosen"] == "O1"
    assert sel["eligible"]["O1"] is True and sel["eligible"]["O2"] is False

    # None eligible.
    metrics_none = {"O1": _m(10.0, 2.0, 10.0),  # dd not 15% smaller
                    "O2": _m(20.0, 1.49, 5.0),  # Sharpe lower
                    "O3": _m(15.0, 2.0, 5.0)}  # annual < 80%
    sel_none = dc.select_overlay(metrics_none, base)
    assert sel_none["chosen"] is None
    assert not any(sel_none["eligible"].values())

    # Highest Sharpe among eligible, ties broken by dd then turnover then fixed order.
    metrics_tie = {
        "O1": _m(18.0, 2.0, 7.0, turnover=2.0),
        "O2": _m(18.0, 2.0, 7.0, turnover=1.0),
        "O3": _m(18.0, 2.0, 6.0, turnover=5.0),
        "O4": _m(18.0, 2.0, 7.0, turnover=1.0),
        "O5": _m(18.0, 1.9, 5.0, turnover=0.5),
        "O6": _m(18.0, 2.0, 6.0, turnover=5.0),
    }
    sel_tie = dc.select_overlay(metrics_tie, base)
    # Best dd 6.0 shared O3/O6, then lower turnover O3 (5.0 == O6) -> fixed order O3.
    assert sel_tie["chosen"] == "O3"
    metrics_tie2 = {
        "O1": _m(18.0, 2.0, 7.0, turnover=1.0),
        "O4": _m(18.0, 2.0, 7.0, turnover=1.0),
    }
    assert dc.select_overlay(metrics_tie2, base)["chosen"] == "O1"


def test_gate_boundaries_and_verdict():
    assert dc.gate_d1(-4.4) is True
    assert dc.gate_d1(-4.400001) is False
    assert dc.gate_d2(1.5, 1.49, 0.85 * 19.0, 19.0) is True
    assert dc.gate_d2(1.49, 1.49, 0.90 * 19.0, 19.0) is False  # strictly above
    assert dc.gate_d2(1.5, 1.49, 0.85 * 19.0 - 1e-9, 19.0) is False
    assert dc.gate_d3(0.85 * 26.0, 26.0) is True
    assert dc.gate_d3(0.85 * 26.0 + 1e-9, 26.0) is False
    assert dc.gate_d4(0.10) is True
    assert dc.gate_d4(0.100001) is False
    # p-value formula with +1 correction.
    assert np.isclose(dc.p_value_one_sided(1.0, np.zeros(1999)), 1.0 / 2000.0)
    assert np.isclose(dc.p_value_one_sided(1.0, np.ones(2000)), 1.0)
    # D5: at least 3 of 4 improve both strictly.
    base_sh, base_dd = 1.5, 10.0
    good = [(1.6, 9.9), (1.51, 9.99), (2.0, 1.0)]
    bad = [(1.5, 9.0), (1.6, 10.0), (1.7, 11.0)]  # equal is not improvement
    assert dc.gate_d5(good + [bad[0]], base_sh, base_dd) is True
    assert dc.gate_d5(good[:2] + [bad[1], bad[0]], base_sh, base_dd) is False
    assert dc.gate_d5(good[:2] + [bad[2], bad[0]], base_sh, base_dd) is False
    all_pass = {k: True for k in ("D1", "D2", "D3", "D4", "D5")}
    assert dc.verdict_gates(all_pass) == "IMPROVES"
    one_fail = dict(all_pass, D5=False)
    assert dc.verdict_gates(one_fail) == "NOT CONFIRMED"
    assert dc.verdict_gates(None) == "NO IMPROVEMENT"


def test_reproduction_stops_on_boundary():
    expected = dict(annual=21.837, sharpe=1.469, drawdown=15.276)
    dc.check_reproduction(dict(expected), expected, tol=0.01)
    dc.check_reproduction(dict(annual=21.846, sharpe=1.469, drawdown=15.276),
                          expected, tol=0.01)
    with pytest.raises(dc.ReproductionError):
        dc.check_reproduction(dict(annual=21.848, sharpe=1.469, drawdown=15.276),
                              expected, tol=0.01)


def test_enforced_order_selection_file_required_before_b(tmp_path):
    sel_path = tmp_path / "selection.json"
    called = {"n": 0}

    def compute_b():
        called["n"] += 1
        return "ok"

    with pytest.raises(dc.OrderViolation):
        dc.compute_b_after_selection(sel_path, compute_b)
    assert called["n"] == 0

    # A selection file without a timestamp is refused.
    sel_path.write_text(json.dumps({"chosen": "O1"}), encoding="utf-8")
    with pytest.raises(dc.OrderViolation):
        dc.compute_b_after_selection(sel_path, compute_b)
    assert called["n"] == 0

    dc.write_selection(sel_path, {"chosen": "O1", "base_metrics": {}},
                       timestamp="2026-12-24T23:50:00Z")
    payload = json.loads(sel_path.read_text(encoding="utf-8"))
    assert payload["timestamp"] == "2026-12-24T23:50:00Z"
    assert dc.compute_b_after_selection(sel_path, compute_b) == "ok"
    assert called["n"] == 1
