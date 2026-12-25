"""Synthetic-only tests for the V11 DOM dynamics study.

No real historical outcome, LightGBM or scikit-learn is used here. Hand-computed
values follow scripts/research/btc_multi_signal/domdyn/DECISIONS.md.
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

_ROOT = Path(__file__).resolve().parents[3]
_DOMDYN_DIR = _ROOT / "scripts" / "research" / "btc_multi_signal" / "domdyn"
_RESP_DIR = _ROOT / "scripts" / "research" / "btc_multi_signal" / "response"
_IMP_DIR = _ROOT / "scripts" / "research" / "btc_multi_signal" / "improve"
for _p in (str(_DOMDYN_DIR), str(_RESP_DIR), str(_IMP_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import domdyn_core as dc  # noqa: E402
import improve_core as ic  # noqa: E402
import response_core as rc  # noqa: E402


def _t(n: int) -> pd.DatetimeIndex:
    return pd.date_range("2020-01-01", periods=n, freq="h") + pd.Timedelta(hours=1)


# ------------------------------------------------------------ hand measures

def test_bin_attack_measures_hold_pull_recover_by_hand():
    # Attack on bids (net < 0) at bin 3; attack on asks at bin 6.
    depth = np.array([100.0, 100.0, 100.0, 110.0, 110.0, 110.0,
                      100.0, 100.0, 100.0, 110.0, 110.0, 110.0])
    attack = np.zeros(12, dtype=bool)
    attack[[3, 6]] = True
    hold, pull, recover = dc.bin_attack_measures(depth, attack)
    # HOLD_t = log(d_t/d_{t-1}); PULL_t = log(d_{t-1}/d_{t-3});
    # RECOVER_t = log(d_{t+6}/d_t).
    assert math.isclose(hold[3], math.log(110.0 / 100.0), rel_tol=0, abs_tol=1e-12)
    assert math.isclose(pull[3], math.log(100.0 / 100.0), rel_tol=0, abs_tol=1e-12)
    # 3 + 6 = bin 9 has 110; 6 + 6 out of range.
    assert math.isclose(recover[3], math.log(110.0 / 110.0), rel_tol=0, abs_tol=1e-12)
    assert math.isnan(recover[6])
    assert np.isnan(hold[4]) and np.isnan(pull[4]) and np.isnan(recover[4])
    # Missing depth endpoint propagates as NaN.
    d2 = depth.copy()
    d2[2] = np.nan
    h2, p2, r2 = dc.bin_attack_measures(d2, attack)
    assert math.isnan(h2[3]) and math.isnan(p2[3])
    # A non-finite/zero depth is never treated as valid at endpoints that use it.
    d3 = depth.copy()
    d3[3] = 0.0
    h3, p3, r3 = dc.bin_attack_measures(d3, attack)
    assert np.isnan(h3[3]) and np.isnan(r3[3])
    # PULL uses d_{t-1}/d_{t-3} = d2/d0 = 1, which are valid.
    assert p3[3] == pytest.approx(0.0)


def test_hourly_attack_mean_windows_recover_delay_and_bid_minus_ask():
    n_hours = 30
    n_bins = n_hours * 12
    t = _t(n_hours)
    # Put a single bid-side HOLD attack value 1.0 in the first bin of hour 29.
    hold_b = np.full(n_bins, np.nan)
    attack_b = np.zeros(n_bins, dtype=bool)
    b29 = 29 * 12
    hold_b[b29] = 1.0
    attack_b[b29] = True
    raw = dc.hourly_attack_mean(hold_b, attack_b, t, windows=(4, 24, 72))
    assert raw["4"][29] == pytest.approx(1.0)
    assert raw["24"][29] == pytest.approx(1.0)
    assert raw["72"][29] == pytest.approx(1.0)
    assert np.isnan(raw["4"][28])  # not before the attack bin end
    # Mean over attack bins: put 3.0 in hour 28 and 1.0 in hour 29 -> mean 2.0.
    hold_b[28 * 12 + 1] = 3.0
    attack_b[28 * 12 + 1] = True
    raw2 = dc.hourly_attack_mean(hold_b, attack_b, t, windows=(4, 24, 72))
    assert raw2["4"][29] == pytest.approx(2.0)
    # Ask-side values are subtracted in the final raw column combination.
    ask = dc.hourly_attack_mean(np.zeros(n_bins) + np.nan, attack_b, t, windows=(4,))
    assert np.isnan(ask["4"][29])
    hold_a = np.full(n_bins, np.nan)
    attack_a = np.zeros(n_bins, dtype=bool)
    hold_a[29 * 12] = 0.5
    attack_a[29 * 12] = True
    raw_a = dc.hourly_attack_mean(hold_a, attack_a, t, windows=(4,))
    assert raw_a["4"][29] == pytest.approx(0.5)

    # RECOVER availability: an attack in the last 30 minutes of hour h is NOT
    # available at h's close, and appears from h+1 onward inside the window.
    rec = np.full(n_bins, np.nan)
    att = np.zeros(n_bins, dtype=bool)
    rec[28 * 12 + 6] = 0.25  # bin 6 = [h:30,h:35), availability h:35 > hour h close
    att[28 * 12 + 6] = True
    rr = dc.hourly_attack_mean(rec, att, t, windows=(4,), recover=True)
    assert np.isnan(rr["4"][28])  # not available 30 min after bin end yet
    assert rr["4"][29] == pytest.approx(0.25)  # available at hour 29 close
    # Bin 5 (ends at h:30, available h+1:00 = hour h close) IS available at h.
    rec2 = np.full(n_bins, np.nan)
    att2 = np.zeros(n_bins, dtype=bool)
    rec2[28 * 12 + 5] = 0.75
    att2[28 * 12 + 5] = True
    rr2 = dc.hourly_attack_mean(rec2, att2, t, windows=(4,), recover=True)
    assert rr2["4"][28] == pytest.approx(0.75)


def test_attack_threshold_is_previous_24h_and_strictly_above():
    n = 288 * 3
    net = np.ones(n)
    att_b, att_a, q75 = dc.attack_flags(net, window=288, quantile=0.75)
    # First 288 bins have no complete previous window; afterwards 1 is not > 1.
    assert np.isnan(q75[:288]).all()
    assert att_b.sum() == 0 and att_a.sum() == 0
    net2 = np.ones(n)
    net2[288] = 1.000001
    att_b, att_a, q75 = dc.attack_flags(net2, window=288, quantile=0.75)
    assert bool(att_a[288]) and not bool(att_b[288])
    assert q75[288] == pytest.approx(1.0)
    # Exactly at the threshold is not an attack; negative attacks bids.
    net3 = np.ones(n)
    net3[288] = -1.000001
    att_b3, att_a3, q75_3 = dc.attack_flags(net3, window=288, quantile=0.75)
    assert bool(att_b3[288]) and not bool(att_a3[288])
    # A NaN in the previous 24 h makes the threshold missing -> no attack.
    net4 = np.ones(n)
    net4[10] = np.nan
    att_b4, att_a4, q75_4 = dc.attack_flags(net4, window=288, quantile=0.75)
    assert np.isnan(q75_4[288]) and not att_b4[288] and not att_a4[288]


def test_attack_threshold_causality_garbage_future():
    rng = np.random.default_rng(11)
    n = 1000
    net = rng.normal(0, 1, n)
    att_b, att_a, q75 = dc.attack_flags(net, window=288)
    cut = 600
    net2 = net.copy()
    net2[cut + 1:] = 1e9
    att_b2, att_a2, q75_2 = dc.attack_flags(net2, window=288)
    assert np.array_equal(np.isnan(q75[:cut + 1]), np.isnan(q75_2[:cut + 1]))
    fin = np.isfinite(q75[:cut + 1])
    assert np.allclose(q75[:cut + 1][fin], q75_2[:cut + 1][fin], atol=0, rtol=0)
    assert np.array_equal(att_b[:cut + 1], att_b2[:cut + 1])
    assert np.array_equal(att_a[:cut + 1], att_a2[:cut + 1])
    # Current bin never enters its own threshold.
    net5 = np.ones(n)
    net5[300] = 100.0
    _, _, q75_5 = dc.attack_flags(net5, window=288)
    assert q75_5[300] == pytest.approx(1.0)


def test_frozen_book_stale_after_ten_minutes_and_bin_depth_missing():
    # Snapshots every 30 s for 15 minutes: value 100 for first 12 minutes, then 101.
    ts = np.arange(0, 15 * 60 + 1, 30, dtype=np.int64) * 1000
    val = np.where(ts < 12 * 60 * 1000, 100.0, 101.0)
    stale = dc.stale_flags(ts, val, window_ms=600000)
    # At t=9:30 (570s) not stale; at t=10:00 exactly 600s -> stale.
    assert not stale[np.flatnonzero(ts == 570000)[0]]
    assert stale[np.flatnonzero(ts == 600000)[0]]
    assert stale[np.flatnonzero(ts == 12 * 60 * 1000 - 30000)[0]]
    # New value resets the run.
    assert not stale[np.flatnonzero(ts == 12 * 60 * 1000)[0]]
    # Same value with a gap still counts as unchanged for 10 minutes or more.
    ts2 = np.array([0, 300000, 700000], dtype=np.int64)
    v2 = np.array([5.0, 5.0, 5.0])
    st2 = dc.stale_flags(ts2, v2, window_ms=600000)
    assert st2.tolist() == [False, False, True]
    # Missing value is not stale itself (validity handles it) and breaks the run.
    ts3 = np.array([0, 30000, 60000, 90000], dtype=np.int64)
    v3 = np.array([5.0, 5.0, np.nan, 5.0])
    assert dc.stale_flags(ts3, v3, window_ms=60000).tolist() == [False, False, False, False]


def test_bin_depths_use_last_snapshot_before_bin_end_and_stale_blocks():
    origin = dc.T0_MS
    ts = np.array([origin + 10_000, origin + 130_000, origin + 290_000,
                   origin + 300_000, origin + 310_000], dtype=np.int64)
    b1 = np.array([10.0, 11.0, 12.0, 13.0, 14.0])
    a1 = np.array([20.0, 21.0, 22.0, 23.0, 24.0])
    sb = np.array([False, False, True, False, False])
    sa = np.zeros(len(ts), dtype=bool)
    n_bins = 2
    db, da = dc.snapshot_bin_depths(ts, b1, a1, sb, sa, origin, n_bins)
    # Last snapshot in bin 0 is at 290s and is stale -> bid missing, ask 22.
    assert np.isnan(db[0]) and da[0] == 22.0
    # Snapshot at exactly bin_end=300s belongs to bin 1, not bin 0.
    assert db[1] == 14.0 and da[1] == 24.0


def test_flicker_30s_log_changes_by_hand():
    origin = dc.T0_MS
    ts = np.array([origin + 10_000 + 30_000 * k for k in range(6)], dtype=np.int64)
    # Values 100, 110, 99, 99 (stale or same), 108, 118.9 with 30 s spacing.
    vals = np.array([100.0, 110.0, 99.0, 99.0, 108.0, 118.8])
    stale = np.zeros(len(ts), dtype=bool)
    f = dc.bin_flicker(ts, vals, stale, origin, n_bins=1)
    changes = np.log(vals[1:] / vals[:-1])
    assert f[0] == pytest.approx(float(np.std(changes, ddof=1)))
    # Need at least 2 changes; one change is missing.
    f1 = dc.bin_flicker(ts[:2], vals[:2], stale[:2], origin, n_bins=1)
    assert np.isnan(f1[0])
    # A 60 s gap is not a 30-second change.
    ts_gap = np.array([origin + 10_000, origin + 40_000, origin + 100_000,
                       origin + 160_000], dtype=np.int64)
    v_gap = np.array([100.0, 110.0, 99.0, 108.0])
    fg = dc.bin_flicker(ts_gap, v_gap, np.zeros(4, dtype=bool), origin, n_bins=1)
    # only the first pair (10s->40s) is a 30 s change -> 1 change -> NaN
    assert np.isnan(fg[0])


def test_persist_share_of_imbalance_sign_by_hand():
    t = _t(6)
    # 4 h window at hour 5 (t = 06:00) uses [02:00, 06:00).
    origin = dc.T0_MS
    # timestamps in hours 2..5 (hour i interval is [i, i+1) relative to t0)
    ts = np.array([
        origin + 2 * 3600000 + 1000,
        origin + 3 * 3600000 + 1000,
        origin + 4 * 3600000 + 1000,
        origin + 5 * 3600000 + 1000,
    ], dtype=np.int64)
    # imbalances: +0.2, +0.4, -0.1, +0.1 -> mean 0.15 > 0, share pos 3/4.
    b1 = np.array([60.0, 70.0, 45.0, 55.0])
    a1 = np.array([40.0, 30.0, 55.0, 45.0])
    stale = np.zeros(4, dtype=bool)
    p = dc.hourly_persist(ts, b1, a1, stale, stale, t, windows=(4, 1))
    assert p["4"][5] == pytest.approx(0.75)
    # Mean negative -> times -1.
    b1n = np.array([40.0, 30.0, 55.0, 45.0])
    a1n = np.array([60.0, 70.0, 45.0, 55.0])
    pn = dc.hourly_persist(ts, b1n, a1n, stale, stale, t, windows=(4, 1))
    assert pn["4"][5] == pytest.approx(-0.75)
    # Stale snapshot excluded: if the -0.1 stale, remaining +0.2,+0.4,+0.1 mean >0, 3/3=1.
    st = np.array([False, False, True, False])
    ps = dc.hourly_persist(ts, b1, a1, st, stale, t, windows=(4, 1))
    assert ps["4"][5] == pytest.approx(1.0)
    # Exactly at hour close is excluded ([02:00,06:00) uses stamp < 06:00).
    ts2 = np.array([origin + 2 * 3600000, origin + 6 * 3600000], dtype=np.int64)
    b2 = np.array([60.0, 40.0])
    a2 = np.array([40.0, 60.0])
    p2 = dc.hourly_persist(ts2, b2, a2, np.zeros(2, dtype=bool),
                           np.zeros(2, dtype=bool), t, windows=(4,))
    assert p2["4"][5] == pytest.approx(1.0)  # only +0.2 at exactly 02:00; 06:00 excluded


def test_standardization_clip_and_column_contract():
    assert len(dc.DOM_COLUMNS) == 15
    assert len(dc.C2_COLUMNS) == 9
    assert dc.C2_COLUMNS == [c for c in dc.DOM_COLUMNS
                             if any(m in c for m in ("HOLD", "PULL", "RECOVER"))]
    assert len(set(dc.DOM_COLUMNS)) == 15
    t = _t(8)
    raw = pd.DataFrame({c: np.arange(8, dtype=float) + (j + 1) * 0.1
                        for j, c in enumerate(dc.DOM_COLUMNS)}, index=t)
    raw.iloc[3, 0] = np.nan
    z = dc.standardize_features(raw, W=4, min_periods=3)
    assert list(z.columns) == dc.DOM_COLUMNS
    # hand Z on a simple column
    x = raw.iloc[:, 1]
    expected = ((x - x.rolling(4, min_periods=3).mean())
                / x.rolling(4, min_periods=3).std()).clip(-4, 4)
    got = z.iloc[:, 1]
    assert np.allclose(got.iloc[3:], expected.iloc[3:])
    assert np.isnan(z.iloc[3, 0])
    # clip at +/-4 is applied (W=25, 24 zeros then one outlier -> z > 4)
    t26 = _t(26)
    raw2 = pd.DataFrame({c: np.r_[np.zeros(25), 1000.0]
                         for c in dc.DOM_COLUMNS}, index=t26)
    z2 = dc.standardize_features(raw2, W=25, min_periods=25)
    assert np.isfinite(z2.iloc[25]).all()
    assert np.allclose(z2.iloc[25].to_numpy(), 4.0)


def test_end_to_end_garbage_future_causality():
    n_hours = 80
    t = _t(n_hours)
    origin = dc.T0_MS
    # snapshots every 30 s for 79 hours; deterministic varying book
    n_snap = (n_hours - 1) * 120
    ts = origin + np.arange(n_snap, dtype=np.int64) * 30_000 + 10_000
    rng = np.random.default_rng(3)
    b1 = 100.0 + np.cumsum(rng.normal(0, 0.5, n_snap))
    a1 = 100.0 + np.cumsum(rng.normal(0, 0.5, n_snap))
    b1 = np.maximum(b1, 1.0)
    a1 = np.maximum(a1, 1.0)
    # flow bins: put large attacks periodically after the first 24 h
    n_bins = n_hours * 12
    net = rng.normal(0, 1, n_bins)
    net[:288] = 0.1
    net[600::37] = 50.0
    net[601::41] = -50.0
    raw = dc.build_domdyn_features(t, ts, b1, a1, net, W=48, min_periods=24)
    assert list(raw.columns) == dc.DOM_COLUMNS
    cut_hour = 60
    cut_ms = origin + (cut_hour + 1) * 3600000  # close of hour 60
    # corrupt snapshots stamped at or after cutoff, and flow bins ending after cutoff
    ts2 = ts.copy()
    b1_2 = b1.copy()
    a1_2 = a1.copy()
    future = ts2 >= cut_ms
    b1_2[future] = 1e9
    a1_2[future] = 1e-9
    net2 = net.copy()
    cut_bin = (cut_hour + 1) * 12
    net2[cut_bin:] = -1e9
    raw2 = dc.build_domdyn_features(t, ts2, b1_2, a1_2, net2, W=48, min_periods=24)
    a = raw.iloc[:cut_hour + 1].to_numpy(dtype=float)
    b = raw2.iloc[:cut_hour + 1].to_numpy(dtype=float)
    assert np.array_equal(np.isnan(a), np.isnan(b))
    fin = np.isfinite(a)
    assert np.max(np.abs(a[fin] - b[fin])) <= 1e-12


def test_dom_daily_rebuild_matches_dom_rules():
    origin = dc.T0_MS
    # two days: one duplicate timestamp (keep first), one bad row, one normal hour
    day_ms = 24 * 3600000
    d0 = origin + 26304 * 3600000  # 2023-01-01 00:00
    ts = np.array([d0 + 10_000, d0 + 40_000, d0 + 10_000,
                   d0 + day_ms + 10_000, d0 + day_ms + 40_000], dtype=np.int64)
    df = pd.DataFrame({
        "ts": ts,
        "b5": [10., 11., 99., 12., 13.],
        "b4": [9., 10., 99., 11., 12.],
        "b3": [8., 9., 99., 10., 11.],
        "b2": [7., 8., 99., 9., 10.],
        "b1": [6., 7., 99., 8., 9.],
        "a1": [5., 6., 99., 7., 8.],
        "a2": [6., 7., 99., 8., 9.],
        "a3": [7., 8., 99., 9., 10.],
        "a4": [8., 9., 99., 10., 11.],
        "a5": [9., 10., 99., 11., 12.],
    })
    H = dc.dom_daily_to_hourly([df])
    h0 = (d0 - dc.T0_MS) // 3600000
    assert H.loc[h0, "n"] == 2
    assert H.loc[h0, "b1"] == pytest.approx((6.0 + 7.0) / 2)
    # bad row (threshold 99 on b1 etc.) would have been included above only if
    # not negative/zero; check explicit bad row drop:
    df_bad = df.copy()
    df_bad.loc[1, "b1"] = 0.0
    Hb = dc.dom_daily_to_hourly([df_bad])
    assert Hb.loc[h0, "n"] == 1
    assert Hb.loc[h0, "b1"] == pytest.approx(6.0)


# ------------------------------------------------- selection / gates / order

def _m(annual, sharpe, dd=10.0):
    return {"annual": annual, "sharpe": sharpe, "drawdown": dd}


def test_in_sample_selection_boundaries_and_tie_order():
    base = _m(10.0, 1.00)
    # exactly +0.05 Sharpe and same annual is eligible
    r = dc.select_in_sample(base, {"C1": _m(10.0, 1.05), "C2": _m(9.99, 2.0)})
    assert r["chosen"] == "C1" and r["eligible"]["C1"] and not r["eligible"]["C2"]
    # higher Sharpe wins if both eligible
    r = dc.select_in_sample(base, {"C1": _m(11.0, 1.20), "C2": _m(10.0, 1.30)})
    assert r["chosen"] == "C2"
    # none when annual lower even with high Sharpe, or Sharpe below +0.05
    r = dc.select_in_sample(base, {"C1": _m(9.999, 2.0), "C2": _m(10.0, 1.049999)})
    assert r["chosen"] is None
    # exact tie -> fixed C1 then C2
    r = dc.select_in_sample(base, {"C1": _m(11.0, 1.20), "C2": _m(11.0, 1.20)})
    assert r["chosen"] == "C1"


def test_gates_and_verdict_boundaries():
    # G1
    assert dc.gate_g1(1.10, 1.00, 10.0, 10.0) is True
    assert dc.gate_g1(1.099999, 1.00, 10.0, 10.0) is False
    assert dc.gate_g1(1.20, 1.00, 9.999, 10.0) is False
    # G2
    assert dc.gate_g2(10.0, 10.0) is True
    assert dc.gate_g2(10.000001, 10.0) is False
    # G3 p boundary
    assert dc.gate_g3(0.05) is True
    assert dc.gate_g3(0.0500001) is False
    # G4 strict
    assert dc.gate_g4(5.0, 4.999) is True
    assert dc.gate_g4(5.0, 5.0) is False
    # G5 strict positive gain
    assert dc.gate_g5(1.0001, 1.0) is True
    assert dc.gate_g5(1.0, 1.0) is False
    all_true = {"G1": True, "G2": True, "G3": True, "G4": True, "G5": True}
    assert dc.verdict_v11(all_true, chosen="C1") == "IMPROVES"
    assert dc.verdict_v11({**all_true, "G5": False}, chosen="C1") == "PROMISING"
    assert dc.verdict_v11({**all_true, "G2": False, "G4": False, "G5": False},
                          chosen="C1") == "NOT CONFIRMED"
    # PROMISING requires G1 AND G3 plus one more
    assert dc.verdict_v11({"G1": False, "G2": True, "G3": True,
                           "G4": True, "G5": True}, chosen="C1") == "NOT CONFIRMED"
    assert dc.verdict_v11({"G1": True, "G2": False, "G3": False,
                           "G4": True, "G5": True}, chosen="C1") == "NOT CONFIRMED"
    assert dc.verdict_v11(all_true, chosen=None) == "NO IMPROVEMENT"


def test_order_selection_file_and_no_early_p_value(tmp_path=None):
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        sel = Path(td) / "selection.json"
        with pytest.raises(ic.OrderViolation):
            ic.load_selection_checked(sel)
        with pytest.raises(ic.OrderViolation):
            ic.run_after_selection(sel, lambda: 42)
        payload = ic.write_selection(sel, {"chosen": "C1", "eligible": True})
        assert payload["timestamp"]
        assert ic.run_after_selection(sel, lambda: 42) == 42
        assert ic.load_selection_checked(sel)["chosen"] == "C1"
        # Candidate none is still a valid timestamped selection file.
        sel2 = Path(td) / "selection_none.json"
        ic.write_selection(sel2, {"chosen": None})
        assert ic.run_after_selection(sel2, lambda: "ok") == "ok"
    # p-value refuses fewer than 100 fakes
    with pytest.raises(ValueError):
        dc.g3_p_value(1.0, [0.0] * 99)
    assert dc.g3_p_value(1.0, [0.0] * 100) == pytest.approx(1.0 / 101.0)
    # no early p-value logging before all shifts complete
    tracker = rc.ShiftTracker(expected=100)
    tracker.add(0, {"mean_sharpe_gain": 0.1})
    with pytest.raises(rc.EarlyPValueError):
        dc.log_event_no_early_p(tracker, {"p_value": 0.5})
    dc.log_event_no_early_p(tracker, {"shift_index": 0, "sharpe": 0.1})
    for j in range(1, 100):
        tracker.add(j, {"mean_sharpe_gain": 0.0})
    assert tracker.complete
    assert tracker.r1_p_value(1.0) == pytest.approx(1.0 / 101.0)


def test_table_extras_by_hand():
    # Longest stagnation in days: peaks at decisions 0,1,4; underwater 2 periods
    # between decision 1 and 4 -> 2 * 4h = 8h = 1/3 day.
    x = np.array([1.0, 1.0, -1.0, -1.0, 2.0])
    assert dc.longest_stagnation_days(x) == pytest.approx(2.0 / 6.0)
    # Still underwater at the end.
    x2 = np.array([1.0, -1.0, -1.0, -1.0])
    assert dc.longest_stagnation_days(x2) == pytest.approx(3.0 / 6.0)
    # monotonic new highs -> 0 intervals underwater
    assert dc.longest_stagnation_days(np.array([1.0, 1.0, 1.0])) == pytest.approx(0.0)
    # trades: maximal non-zero same-sign episodes, zero separates
    pos = np.array([0.5, 0.4, 0.0, 0.3, -0.2, -0.1, 0.0, 0.6])
    assert dc.count_trades(pos) == 4
    assert dc.count_trades(np.zeros(5)) == 0
    # profit factor
    assert dc.profit_factor(np.array([2.0, -1.0, 1.0])) == pytest.approx(3.0)
    assert dc.profit_factor(np.array([1.0, 2.0])) is None
    assert dc.profit_factor(np.array([-1.0, -2.0])) == pytest.approx(0.0)
