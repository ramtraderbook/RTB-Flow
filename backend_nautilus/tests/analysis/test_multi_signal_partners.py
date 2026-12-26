"""Synthetic tests for the V14 partner strategies study (pure primitives).

Runs with the Nautilus venv without LightGBM or scikit-learn:
  .venv-nautilus/Scripts/python.exe -B -m pytest -p no:cacheprovider \
      backend_nautilus/tests/analysis/test_multi_signal_partners.py
Every expected value here is a hand calculation on synthetic inputs.
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

_ROOT = Path(__file__).resolve().parents[3]
_PARTNERS = _ROOT / "scripts" / "research" / "btc_multi_signal" / "partners"
if str(_PARTNERS) not in sys.path:
    sys.path.insert(0, str(_PARTNERS))

import partners_core as pc  # noqa: E402


# --------------------------------------------------------------------- P1
def test_p1_lookback_entry_and_mid_channel_trailing_exit_hand_calc():
    close = np.array([10.0, 11.0, 12.0, 11.0, 10.0, 13.0, 14.0, 13.0, 15.0])
    pos, mid = pc.p1_lookback_position(close, 3)
    # j2 entry at 12 (mid 11); j3 close 11 <= trail 11 exit; j5 entry 13 (mid 11.5);
    # j6 new high 14 resets stop to mid 12; j7 close 13 > trail 12 stays; j8 high 15.
    assert pos.tolist() == [0, 0, 1, 0, 0, 1, 1, 1, 1]
    assert math.isnan(mid[0]) and mid[2] == pytest.approx(11.0)
    assert mid[3] == pytest.approx(11.5) and mid[5] == pytest.approx(11.5)


def test_p1_trailing_stop_never_moves_down_and_entry_takes_precedence():
    close = np.array([10.0, 12.0, 15.0, 14.0, 13.0, 14.0, 14.5, 15.5])
    pos, mid = pc.p1_lookback_position(close, 2)
    # j1: up 12 entry, mid 11; j2: new high 15 entry, mid 12.5; j3 close 14 <= trail 12.5? no,
    # continues with stop max(12.5, mid(15,14)=14.5); j4 close 13 <= 14.5 exit; j5 close 14 no
    # entry (up 14, close 14 -> wait donchian up at j5 over [13,14]=14 -> entry at 14!)
    assert pos.tolist() == [0, 1, 1, 1, 0, 1, 1, 1]


def test_p1_size_cap_and_vol_hand_calc():
    assert pc.p1_size_from_sigma(0.40) == pytest.approx(0.5)
    assert pc.p1_size_from_sigma(0.10) == pytest.approx(1.0)  # 2.0 capped at 1
    assert pc.p1_size_from_sigma(0.20) == pytest.approx(1.0)
    assert pc.p1_size_from_sigma(float("nan")) == 0.0
    assert pc.p1_size_from_sigma(0.0) == 0.0
    # two returns +/- 0.01: sample std = 0.01*sqrt(2), annualised by sqrt(365)
    a = 0.01
    close = 100.0 * np.exp(np.array([0.0, a, 0.0, a, 0.0]))
    sig = pc.p1_vol(close, window=2)
    expected_sig = a * math.sqrt(2.0) * math.sqrt(365.0)
    assert sig[2] == pytest.approx(expected_sig, rel=1e-12)
    assert math.isnan(sig[0]) and math.isnan(sig[1])


def test_p1_rebalance_threshold_relative_and_signal_change_immediate():
    target = np.array([0.50, 0.50, 0.55, 0.60, 0.70, 0.40])
    states = np.array([[1, 0], [1, 0], [1, 0], [1, 0], [1, 0], [0, 0]])
    w = pc.p1_apply_rebalance(target, states, threshold=0.20)
    # i0 signal change (from no state) -> 0.50; i1 diff 0; i2 diff .05 <= .10 keep;
    # i3 diff .10 <= .10 (strict >) keep; i4 state same diff .20 > .14 -> 0.70;
    # i5 signal change -> immediate 0.40
    assert w.tolist() == pytest.approx([0.50, 0.50, 0.50, 0.50, 0.70, 0.40])


def test_p1_weights_warmup_and_fraction_hand_calc():
    # monotone rising closes: all lookbacks (2,3) long; sigma tiny -> size 1
    close = np.array([100.0, 101.0, 102.0, 103.0, 104.0, 105.0, 106.0])
    w = pc.p1_weights(close, lookbacks=(2, 3), vol_window=2)
    assert w[0] == 0 and w[1] == 0
    assert w[3] == pytest.approx(1.0)  # both lookbacks long, 20%/vol capped at 1
    assert w[6] == pytest.approx(1.0)


def test_p1_causality_future_garbage_does_not_change_past_weights():
    close = np.array([100.0, 101.0, 99.0, 103.0, 104.0, 102.0, 106.0, 107.0, 108.0])
    w1 = pc.p1_weights(close, lookbacks=(2, 3), vol_window=2)
    close2 = close.copy()
    close2[6:] = close2[6:] * 3.7
    w2 = pc.p1_weights(close2, lookbacks=(2, 3), vol_window=2)
    assert np.array_equal(w1[:6], w2[:6])


# --------------------------------------------------------------------- P3
def test_p3_trigger_and_four_hour_hold_one_at_a_time_hand_calc():
    r4 = np.array([0.0, 0.0, 0.0, 0.0, 0.10, 0.01, -0.08, 0.0, 0.0])
    sigma = np.array([1.0] * 4 + [0.04, 0.04, 0.03, 0.04, 0.04])
    idx = np.arange(len(r4))
    pos = pc.p3_positions_from_signal(r4, sigma, idx, hold=4, threshold=2.0)
    # i4: |0.10| > 2*0.04 -> short for i4..i7; i6 -0.08 > 2*0.03 ignored (active);
    # i8 flat, r4 0 no trigger.
    assert pos.tolist() == [0, 0, 0, 0, -1, -1, -1, -1, 0]


def test_p3_exact_boundary_is_not_a_trigger_and_negative_takes_long():
    r4 = np.array([0.08, -0.10, 0.081])
    sigma = np.array([0.04, 0.05, 0.04])
    pos = pc.p3_positions_from_signal(r4, sigma, np.arange(3), hold=1, threshold=2.0)
    # i0 equal 2 sigma -> no; i1 -0.10 > 0.10? no (equal); i2 0.081 > 0.08 -> short
    assert pos.tolist() == [0, 0, -1]
    pos2 = pc.p3_positions_from_signal(np.array([-0.2, 0.0]), np.array([0.05, 0.05]),
                                       np.arange(2), hold=2, threshold=2.0)
    assert pos2.tolist() == [1, 1]


def test_p3_rolling_sigma_uses_previous_hours_only_and_past_signal():
    pc_arr = np.concatenate([np.full(14, 100.0), [150.0, 150.0, 150.0]])
    r4, sig = pc.p3_signal_inputs(pc_arr, window_hours=10)
    assert r4[14] == pytest.approx(0.50)
    assert r4[13] == pytest.approx(0.0)
    assert math.isnan(r4[3])
    # sigma at i=14 uses the last 10 r4 values (up to and including i=14):
    # nine zeros and 0.5 -> sample std = 0.5/sqrt(10)
    assert sig[14] == pytest.approx(0.5 / math.sqrt(10.0))
    full = pc.p3_position(pc_arr, np.arange(17), window_hours=10, hold=2, threshold=2.0)
    # i=14: |0.50| > 2*0.1581 -> short at i=14 and i=15
    assert full[14] == -1.0 and full[15] == -1.0
    pc2 = pc_arr.copy()
    pc2[15:] *= 1.5
    cut = pc.p3_position(pc2, np.arange(17), window_hours=10, hold=2, threshold=2.0)
    # positions decided at i<15 depend only on rows <=14
    assert np.array_equal(full[:15], cut[:15])


# --------------------------------------------------------------------- P4
def test_p4_night_window_hours_21_and_22_utc():
    t = pd.date_range("2024-01-01 00:00", periods=48, freq="h")
    pos = pc.p4_position(t)
    assert pos.sum() == 4.0  # two hours per day over two days
    h = t.hour.to_numpy()
    assert np.all(pos[(h == 21) | (h == 22)] == 1.0)
    assert np.all(pos[(h != 21) & (h != 22)] == 0.0)
    # appending future timestamps never changes earlier values (causality)
    t2 = pd.date_range("2024-01-01 00:00", periods=72, freq="h")
    assert np.array_equal(pc.p4_position(t2)[:48], pos)


# --------------------------------------------------------------------- P5
def test_p5_efficiency_ratio_hand_calc():
    pc_arr = np.array([100.0, 102.0, 101.0, 103.0, 102.0])
    er = pc.efficiency_ratio(pc_arr, lookback_hours=4)
    assert math.isnan(er[3])
    num = abs(math.log(102.0 / 100.0))
    den = sum(abs(math.log(x)) for x in (102 / 100, 101 / 102, 103 / 101, 102 / 103))
    assert er[4] == pytest.approx(num / den, rel=1e-12)
    up = np.array([100.0, 100.0, 100.0, 100.0, 110.0])
    assert pc.efficiency_ratio(up, lookback_hours=4)[4] == pytest.approx(1.0)


def test_p5_bottom_third_flag_strict_and_full_window_required():
    er = np.array([0.1, 0.2, 0.3, 0.15, 0.05, 0.40, np.nan, 0.01])
    f = pc.bottom_third_flags(er, window_hours=3, cut=1.0 / 3.0)
    # i3: 1/3 < 1/3 false; i4: 0 < 1/3 true; i5: 3/3 false;
    # i6 current NaN false; i7 previous window has NaN -> false
    assert f.tolist() == [False, False, False, False, True, False, False, False]
    # equality boundary: current equals one of previous -> 1/3 not < 1/3
    f2 = pc.bottom_third_flags(np.array([0.1, 0.2, 0.3, 0.2]), window_hours=3)
    assert f2.tolist() == [False, False, False, False]
    assert pc.PERCENTILE_WINDOW_HOURS == 4320
    assert pc.FORCED_EXIT_HOURS == 24


def test_p5_sideways_flag_causality():
    rng = np.random.default_rng(1)
    prices = 100.0 * np.exp(np.cumsum(rng.normal(0, 0.002, 80)))
    f1 = pc.sideways_flag(prices, lookback_hours=4, window_hours=10)
    p2 = prices.copy()
    p2[60:] *= 2.0
    f2 = pc.sideways_flag(p2, lookback_hours=4, window_hours=10)
    assert np.array_equal(f1[:55], f2[:55])


# --------------------------------------------------------------- P2 / P5 rules
def test_percentile_window_is_hourly_and_strict_previous():
    sig = np.array([1.0, 2.0, 3.0, 4.0, 0.5])
    pct = pc.percentile_hourly(sig, window=2, min_obs=2)
    assert math.isnan(pct[0]) and math.isnan(pct[1])
    assert pct[2] == pytest.approx(1.0)  # 3 > [1,2]
    assert pct[3] == pytest.approx(1.0)
    assert pct[4] == pytest.approx(0.0)  # 0.5 < [3,4]
    # default window is 180 days of hourly scores, 4320
    assert pc.PERCENTILE_MIN_OBS == 180


def test_hourly_rule_entry_exit_and_sizing_hand_calc():
    pct = np.array([0.10, 0.10, 0.95, 0.95, 0.30, 0.50])
    av = np.array([0.40, 0.40, 0.10, 0.10, 0.10, 0.10])
    pos = pc.hourly_rule_position(pct, av, entry=0.80, exit_=0.40,
                                  forced_exit_hours=24)
    # i0 u<=0.2 -> short with a=min(1,.2/.4)=0.5; i1 stay -0.5; i2 u>=0.8 & c<=0 -> long
    # a=min(1,.2/.1)=1; i3 long; i4 0.30<0.40 exit -> 0; i5 0.50 no entry.
    assert pos.tolist() == pytest.approx([-0.5, -0.5, 1.0, 1.0, 0.0, 0.0])


def test_hourly_rule_forced_exit_24h_without_new_entry_signal():
    pct = np.array([0.85, 0.5, 0.5, 0.5, 0.9, 0.9, 0.9])
    av = np.full(7, 0.1)
    pos = pc.hourly_rule_position(pct, av, entry=0.80, exit_=0.40,
                                  forced_exit_hours=2)
    # i0 entry long (a=1); i1 no new >=.8, elapsed 1 <2 stay; i2 elapsed 2 -> 0;
    # i3 flat no entry; i4 .9 entry long; i5 .9 new signal resets; i6 .9 stays
    assert pos.tolist() == [1.0, 1.0, 0.0, 0.0, 1.0, 1.0, 1.0]
    # new entry signal at i2 keeps it alive: reset timer at i1 (elapsed 0)
    pct2 = np.array([0.85, 0.5, 0.86, 0.5])
    av4 = np.full(4, 0.2)
    pos2 = pc.hourly_rule_position(pct2, av4, entry=0.80, exit_=0.40,
                                   forced_exit_hours=2)
    assert pos2.tolist() == [1.0, 1.0, 1.0, 1.0]


def test_hourly_twelve_rules_is_mean_and_allowed_mask_blocks_outside_hours():
    pct = np.array([0.95, 0.60, 0.50, 0.10, 0.05, 0.50, 0.95, 0.95])
    av = np.array([0.10, 0.10, 0.10, 0.10, 0.10, 0.10, 0.10, 0.10])
    pos = pc.hourly_twelve_rule_position(pct, av, forced_exit_hours=24)
    single = [pc.hourly_rule_position(pct, av, e, x, forced_exit_hours=24)
              for e in (0.80, 0.85, 0.90, 0.95) for x in (0.40, 0.50, 0.60)]
    assert pos.tolist() == pytest.approx(np.mean(single, axis=0).tolist())
    # after i0 all 12 rules are long -> mean 1.0
    assert pos[0] == pytest.approx(1.0)
    allowed = np.array([True, False, False, False, False, False, True, True])
    masked = pc.hourly_twelve_rule_position(pct, av, forced_exit_hours=24,
                                            allowed_mask=allowed)
    assert masked[1] == 0.0 and masked[2] == 0.0 and masked[5] == 0.0
    assert masked[6] > 0.0  # can enter in allowed hour 6


def test_combine_hourly_predictions_hand_calc():
    t = pd.date_range("2024-01-01 00:00", periods=4, freq="h")
    Q = pd.DataFrame({
        "ridge_8": [1.0, 2.0, 3.0, 4.0],
        "gbm0_8": [2.0, 4.0, 6.0, 8.0],
        "gbm1_8": [0.0, 0.0, 2.0, 4.0],
    }, index=t)
    sig = pc.combine_hourly_predictions(Q, horizons=(8,), n_seeds=2, window=2,
                                        min_periods=2)
    # each component is scaled by its own rolling(2).std() (pandas ddof=1)
    std_r = Q["ridge_8"].rolling(2).std()
    gmean = (Q["gbm0_8"] + Q["gbm1_8"]) / 2.0
    std_g = gmean.rolling(2).std()
    expected = np.mean([Q["ridge_8"] / std_r, gmean / std_g], axis=0)
    assert np.isnan(sig.to_numpy()[0])
    assert sig.to_numpy()[1:] == pytest.approx(expected[1:])


def test_training_mask_purge_and_parity_and_forward_target_no_end_crossing():
    t = pd.date_range("2024-01-01 00:00", periods=30, freq="h")
    ok = np.ones(30, dtype=bool)
    m = pd.Timestamp("2024-01-02 00:00")
    mask = pc.training_mask(ok, t, m, purge_hours=5)
    expected = (t <= m - pd.Timedelta(hours=5)) & (np.arange(30) % 2 == 0)
    assert np.array_equal(mask, expected)
    # forward target: ent=o5.shift(-1); h=2 uses o5[i+1+2]
    o5 = np.array([1.0, 2.0, 3.0, 4.0, 5.0, 6.0])
    vol = np.full(6, 0.1)
    y = pc.forward_target(o5, vol, 2)
    assert y[0] == pytest.approx(math.log(4.0 / 2.0) / (0.1 * math.sqrt(2.0)))
    assert np.isnan(y[3]) and np.isnan(y[4]) and np.isnan(y[5])
    # future garbage after cutoff leaves target rows whose exit is before cutoff
    o5b = o5.copy()
    o5b[4:] *= 10.0
    yb = pc.forward_target(o5b, vol, 2)
    assert (not np.isnan(y[2])) and y[0] == pytest.approx(yb[0])
    # row 0 exit fill index 1+2=3 < 4 unchanged; row 1 exit index 4 changed
    assert y[1] != pytest.approx(yb[1])


# --------------------------------------------------------------------- P6
def test_p6_basis_funding_sign_and_round_trip_cost_hand_calc():
    spot_ret = np.array([100.0, -50.0])
    perp_ret = np.array([60.0, -20.0])
    fu = np.array([10.0, 20.0])
    unit = pc.p6_unit_returns(spot_ret, perp_ret, fu)
    assert unit.tolist() == pytest.approx([50.0, -10.0])
    net = pc.p6_net_series(spot_ret, perp_ret, fu, size=0.4,
                           entry_bps=15.0, exit_bps=15.0)
    # 0.4*50=20 minus 6 entry; 0.4*(-10)=-4 minus 6 exit
    assert net.tolist() == pytest.approx([14.0, -10.0])
    # positive funding is received by the short perp; negative funding costs it
    u_pos = pc.p6_unit_returns(np.array([0.0]), np.array([0.0]), np.array([10.0]))
    u_neg = pc.p6_unit_returns(np.array([0.0]), np.array([0.0]), np.array([-10.0]))
    assert u_pos[0] == 10.0 and u_neg[0] == -10.0


def test_p6_both_legs_same_timestamp_and_causality():
    spot = np.array([100.0, 110.0, 110.0])
    perp = np.array([100.0, 105.0, 110.0])
    idx = np.array([0, 1])
    nx = np.array([1, 2])
    unit = pc.p6_hourly_unit(spot, perp, idx, nx, np.array([0.0, 0.0]))
    assert unit[0] == pytest.approx(500.0)
    assert unit[1] == pytest.approx(-(110.0 / 105.0 - 1.0) * 1e4)
    spot2 = spot.copy()
    perp2 = perp.copy()
    spot2[2] *= 3.0
    perp2[2] *= 0.5
    unit2 = pc.p6_hourly_unit(spot2, perp2, idx, nx, np.array([0.0, 0.0]))
    assert unit2[0] == pytest.approx(unit[0])  # period 0 ends at row 1, future row 2 unused


# ------------------------------------------------------- scaling / cap / margin
def test_scale_uses_only_prior_days_ratio_cap_and_warmup():
    v1 = np.array([1.0, -1.0, 1.0, -1.0, -1.0, 1.0])
    partner = np.array([2.0, -2.0, 2.0, -2.0, -2.0, 2.0])
    s = pc.trailing_vol_scale(v1, partner, window=2, min_days=2)
    # days 0,1 insufficient -> 0; day 2 uses days 0,1: std(1,-1)=sqrt2, std(2,-2)=2sqrt2
    assert s[0] == 0.0 and s[1] == 0.0
    assert s[2] == pytest.approx(0.25)
    assert s[3] == pytest.approx(0.25)
    assert s[4] == pytest.approx(0.25)
    assert s[5] == 0.0  # prior two v1 days are both -1 -> zero std -> no scale
    # ratio > 2 clipped to 2
    small = pc.trailing_vol_scale(v1, np.array([0.01, -0.01, 0.0, 0.0, 0.0, 0.0]),
                                  window=2, min_days=2)
    assert small[2] == pytest.approx(2.0)
    # zeros std -> 0
    zero = pc.trailing_vol_scale(np.array([1.0, 1.0, 1.0]), np.array([1.0, -1.0, 1.0]),
                                 window=2, min_days=2)
    assert zero[2] == 0.0
    # causality: changing future partner day 5 leaves scales through day 4 unchanged
    p2 = partner.copy()
    p2[5] = 100.0
    s2 = pc.trailing_vol_scale(v1, p2, window=2, min_days=2)
    assert np.array_equal(s[:5], s2[:5])


def test_net_exposure_cap_boundaries_and_scale_down():
    v1 = np.array([0.6, 0.8, -0.8, 0.5, 0.5])
    p1 = np.array([0.6, 0.5, -0.5, 0.5, 0.0])
    p2 = np.array([-0.3, 0.0, 0.0, 0.0, 0.0])
    finals, lam = pc.apply_net_cap(v1, [p1, p2], cap=1.0)
    # i0 net 0.9 <=1 no cap; i1 net 1.3>1 -> target 1 -> lam=(1-.8)/.5=.4;
    # i2 net -1.3 -> target -1 -> lam=(-1+.8)/(-.5)=.4; i3 net 1.0 exactly -> no cap;
    # i4 net 0.5 -> no cap
    assert lam.tolist() == pytest.approx([1.0, 0.4, 0.4, 1.0, 1.0])
    assert finals[0].tolist() == pytest.approx([0.6, 0.2, -0.2, 0.5, 0.0])
    assert finals[1].tolist() == pytest.approx([-0.3, 0.0, 0.0, 0.0, 0.0])
    assert np.all(np.abs(v1 + finals[0] + finals[1]) <= 1.0 + 1e-12)


def test_p6_margin_size_and_20pct_buffer_boundary():
    s = pc.p6_margin_size(np.array([0.0, 0.2, 0.5, 0.8, 1.0, 1.4]))
    assert s.tolist() == pytest.approx([0.4, 0.3, 0.15, 0.0, 0.0, 0.0])
    gross = np.array([0.0, 0.2, 0.5, 0.8])
    s2 = pc.p6_margin_size(gross)
    # requirement: spot s + margin (gross + s) <= 0.80 (20% buffer)
    assert np.all(2.0 * s2 + gross <= 0.8 + 1e-12)
    assert pc.p6_margin_size(np.array([0.0]), margin_rate=2.0)[0] == pytest.approx((0.8 - 0.0) / 3.0)


# ---------------------------------------------------------- metrics/stagnation
def test_stagnation_days_hand_calc_and_peak_equality_boundary():
    t = pd.date_range("2024-01-01", periods=5, freq="D")
    x = np.array([10.0, -5.0, -5.0, -5.0, 10.0])
    # cum 10,5,0,-5,5; peak 10 -> days 1..4 under water -> 4
    assert pc.stagnation_days(x, t) == 4
    x2 = np.array([10.0, -5.0, 5.0, -5.0, 5.0])
    # cum 10,5,10,5,10 -> underwater days 1 and 3 -> longest 1
    assert pc.stagnation_days(x2, t) == 1
    # equality with peak (within 1e-9) is not under water
    x3 = np.array([10.0, -1e-10])
    assert pc.stagnation_days(x3, pd.date_range("2024-01-01", periods=2, freq="D")) == 0


def test_underwater_stats_average_and_fraction():
    t = pd.date_range("2024-01-01", periods=6, freq="D")
    x = np.array([10.0, -5.0, -5.0, 15.0, -5.0, 10.0])
    # cum 10,5,0,15,10,20; peak 10,10,10,15,15,20
    # underwater days: 1,2 (spell 2), 4 (spell 1) -> avg 1.5, fraction 3/6=0.5, max 2
    st = pc.underwater_stats(x, t)
    assert st["max_days"] == 2
    assert st["avg_days"] == pytest.approx(1.5)
    assert st["fraction_under_water"] == pytest.approx(0.5)


def test_daily_correlation_alignment_and_pearson_hand_calc():
    ta = pd.to_datetime(["2024-01-01", "2024-01-02", "2024-01-03"])
    tb = pd.to_datetime(["2024-01-02", "2024-01-03", "2024-01-04"])
    xa = np.array([1.0, 2.0, 3.0])
    xb = np.array([4.0, 6.0, 7.0])
    # common dates Jan2,Jan3: a=[2,3], b=[4,6] -> perfect +1
    assert pc.daily_correlation(xa, ta, xb, tb) == pytest.approx(1.0)
    assert math.isnan(pc.daily_correlation(np.ones(3), ta, np.array([1.0, 2.0, 3.0]), ta))


def test_aggregate_blocks_hand_calc():
    x4 = np.array([10.0, -5.0])
    hourly = np.array([1.0, 2.0, 3.0, 4.0, -1.0, -2.0, -3.0, -4.0])
    out = pc.aggregate_blocks(x4, hourly, block=4)
    assert out.tolist() == pytest.approx([20.0, -15.0])


def test_volatility_matched_stagnation_is_scale_invariant():
    t = pd.date_range("2024-01-01", periods=5, freq="D")
    port = np.array([2.0, -4.0, 2.0, -4.0, 2.0])
    v1 = np.array([1.0, -2.0, 1.0, -2.0, 1.0])
    res = pc.drift_vol_match_stagnation(port, t, v1, t)
    assert res["factor"] == pytest.approx(0.5)
    assert res["stagnation_port"] == res["stagnation_port_scaled"]
    assert res["invariant"] is True


# ---------------------------------------------------- eligibility/gates/verdict
def test_directional_eligibility_boundaries_inclusive_and_nan_fails():
    assert pc.directional_eligible(0.5, 0.0, 0.3) is True
    assert pc.directional_eligible(0.4999, 1.0, 0.0) is False
    assert pc.directional_eligible(1.0, -1e-9, 0.0) is False
    assert pc.directional_eligible(1.0, 1.0, 0.3001) is False
    assert pc.directional_eligible(float("nan"), 1.0, 0.0) is False
    assert pc.directional_eligible(1.0, float("nan"), 0.0) is False
    assert pc.directional_eligible(1.0, 1.0, float("nan")) is False


def test_p6_eligibility_positive_each_year_strict():
    assert pc.p6_eligible({2021: 1e-9, 2022: 2.0, 2023: 3.0}) is True
    assert pc.p6_eligible({2021: 0.0, 2022: 2.0, 2023: 3.0}) is False
    assert pc.p6_eligible({2021: 1.0, 2022: -0.01, 2023: 3.0}) is False
    assert pc.p6_eligible({2021: 1.0, 2022: 2.0}) is False


def test_gates_at_exact_boundaries():
    assert pc.gate_g1(20.0, 20.0) is True
    assert pc.gate_g1(19.9999, 20.0) is False
    assert pc.gate_g2(1.4663, 1.3163) is True
    assert pc.gate_g2(1.46629, 1.3163) is False
    assert pc.gate_g3(423, 564) is True  # 0.75*564 = 423 exactly
    assert pc.gate_g3(424, 564) is False
    assert pc.gate_g4(26.2906, 26.2906) is True
    assert pc.gate_g4(26.2907, 26.2906) is False
    assert pc.gate_g5_p(0.05) is True
    assert pc.gate_g5_p(0.050001) is False
    assert pc.gate_g5_p(float("nan")) is False
    assert pc.gate_g5_p6({2024: 0.1, 2025: 1.0, 2026: 2.0}) is True
    assert pc.gate_g5_p6({2024: 0.0, 2025: 1.0, 2026: 2.0}) is False
    assert pc.gate_g5_p6({2024: 0.1, 2025: -0.001, 2026: 2.0}) is False
    assert pc.gate_g5_p6({2024: 0.1, 2025: 1.0}) is False
    assert pc.gate_g6(1.8, 1.7, 1.4, 1.4) is False  # second half equal is not better
    assert pc.gate_g6(1.7, 1.7, 1.5, 1.4) is False  # first half equal is not better
    assert pc.gate_g6(1.8, 1.7, 1.41, 1.4) is True
    assert pc.gate_g7(1.32, 1.3163) is True
    assert pc.gate_g7(1.3163, 1.3163) is False


def test_verdicts_boundaries():
    all_g = {k: True for k in ("G1", "G2", "G3", "G4", "G5", "G6", "G7")}
    assert pc.verdict(False, None) == "NO PARTNER FOUND"
    assert pc.verdict(False, all_g) == "NO PARTNER FOUND"
    assert pc.verdict(True, all_g) == "IMPROVES"
    promising = {k: False for k in all_g}
    promising.update({"G2": True, "G3": True, "G5": True})
    assert pc.verdict(True, promising) == "PROMISING"
    not_conf = dict(promising, G5=False)
    assert pc.verdict(True, not_conf) == "NOT CONFIRMED"
    almost = dict(all_g, G4=False)
    assert pc.verdict(True, almost) == "PROMISING"  # G2,G3,G5 pass, not all seven
    assert pc.verdict(True, dict(all_g, G6=False)) == "PROMISING"


def test_reproduction_tolerance_and_order_guards(tmp_path):
    pc.check_reproduction({"annual": 21.837, "sharpe": 1.469},
                          {"annual": 21.837, "sharpe": 1.469}, tol=0.02)
    with pytest.raises(Exception):
        pc.check_reproduction({"annual": 21.837, "sharpe": 1.469},
                              {"annual": 21.860, "sharpe": 1.469}, tol=0.02)
    # selection file must carry a timestamp; missing file violates order
    sel_path = tmp_path / "selection.json"
    with pytest.raises(Exception):
        pc.run_after_selection(sel_path, lambda: "should_not_run")
    payload = {"chosen": ["P3"], "eligible": {"P3": True},
               "directional": ["P3"], "p6": False}
    written = pc.write_selection(sel_path, payload)
    assert isinstance(written["timestamp"], str) and written["timestamp"]
    loaded = pc.load_selection_checked(sel_path)
    assert loaded["chosen"] == ["P3"]
    assert pc.run_after_selection(sel_path, lambda: "ok") == "ok"
    sel_path.write_text('{"chosen": ["P3"]}', encoding="utf-8")
    with pytest.raises(Exception):
        pc.load_selection_checked(sel_path)


def test_p2_p5_garbage_future_leaves_past_positions_and_net_unchanged():
    # synthetic percentile-driven rules: perturb late scores; positions before cutoff equal
    rng = np.random.default_rng(7)
    pct = rng.uniform(0, 1, 120)
    pct[:10] = [0.95] + [0.5] * 9
    av = np.full(120, 0.1)
    cut = 60
    pct2 = pct.copy()
    pct2[cut:] = rng.uniform(0, 1, 60)
    pos1 = pc.hourly_twelve_rule_position(pct, av, forced_exit_hours=24)
    pos2 = pc.hourly_twelve_rule_position(pct2, av, forced_exit_hours=24)
    assert np.array_equal(pos1[:cut], pos2[:cut])
    # percentile computed from future scores does not change earlier percentile values
    sig = rng.normal(0, 1, 200)
    sig2 = sig.copy()
    sig2[120:] *= 5.0
    pc1 = pc.percentile_hourly(sig, window=30, min_obs=10)
    pc2 = pc.percentile_hourly(sig2, window=30, min_obs=10)
    assert np.array_equal(pc1[:120], pc2[:120], equal_nan=True)
