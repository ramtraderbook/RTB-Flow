"""Synthetic, causal tests for the V13 final sweep (no real data, no model).

Every family has a hand calculation (A anchors, B old levels and lifetime, C false
breaks, D price/delta, E footprint structure, F market regime), plus the G long
targets/purge, the I trend partner, level lifetimes, causality (garbage future per
family), stagnation on daily results and the combined windows, selection and
eligibility boundaries, all six gates with exact boundaries, the verdict boundaries,
G4 shift mechanics and p-value completion, and the enforced order.
Runs without LightGBM or scikit-learn.
"""

from pathlib import Path
import inspect
import json
import sys

import numpy as np
import pandas as pd
import pytest

_ROOT = Path(__file__).resolve().parents[3]
_FINAL = _ROOT / "scripts" / "research" / "btc_multi_signal" / "final"
if str(_FINAL) not in sys.path:
    sys.path.insert(0, str(_FINAL))

import final_core as fc  # noqa: E402


# ------------------------------------------------------------------ helpers
def _t(n, start="2020-01-01"):
    """Decision-index grid: t[0] = start 01:00 UTC (close of hour start 00:00)."""
    return pd.date_range(start, periods=n, freq="h") + pd.Timedelta(hours=1)


def _same(a, b):
    """Exact equality with matching NaN positions."""
    a = np.asarray(a, dtype=float)
    b = np.asarray(b, dtype=float)
    return bool(np.array_equal(np.isnan(a), np.isnan(b))
                and (np.allclose(a[~np.isnan(a)], b[~np.isnan(b)],
                                 rtol=0.0, atol=0.0)
                     if (~np.isnan(a)).any() else True))


def _frame_same(a, b):
    assert list(a.columns) == list(b.columns)
    for c in a.columns:
        assert _same(a[c].to_numpy(), b[c].to_numpy()), c


# --------------------------------------------------------------- constants
def test_constants_column_counts_and_defaults():
    assert len(fc.A_COLUMNS) == 6
    assert len(fc.B_COLUMNS) == 6
    assert len(fc.C_COLUMNS) == 6
    assert len(fc.D_COLUMNS) == 3
    assert len(fc.E_COLUMNS) == 7
    assert len(fc.F_COLUMNS) == 6
    assert len(fc.H_COLUMNS) == 34
    assert tuple(fc.CANDIDATES) == ("A", "B", "C", "D", "E", "F", "G", "H", "I")
    assert len(fc.FAMILY_COLUMNS["G"]) == 0
    assert len(fc.FAMILY_COLUMNS["I"]) == 0
    # Spec defaults are frozen (tests use small windows only for hand checks).
    assert inspect.signature(fc.family_a_raw).parameters["windows"].default == (
        168, 720, 2160)
    assert inspect.signature(fc.family_b_raw).parameters[
        "lookback_days"].default == 90
    assert inspect.signature(fc.family_c_raw).parameters[
        "windows"].default == (24, 72, 168)
    assert inspect.signature(fc.family_d_raw).parameters[
        "windows_days"].default == (7, 14, 30)
    assert inspect.signature(fc.trend_signal).parameters[
        "lookback_hours"].default == 336
    assert fc.PURGE_BASE == 73 and fc.PURGE_LONG == 337
    assert fc.Z_W == 1440 and fc.Z_MIN == 1000


# --------------------------------------------------------------- volatility/Z
def test_daily_volatility_and_range_vol_hand():
    a = 0.001
    n = 800
    rets = np.where(np.arange(n) % 2 == 0, a, -a)
    pc = 100.0 * np.exp(np.cumsum(rets))
    v = fc.daily_volatility(pc)
    # row 700: finite returns 1..700 (700 values) >= min_periods 600
    expected = np.std(rets[1:701], ddof=1)
    assert np.isclose(v[700], expected, rtol=1e-12)
    assert np.isnan(v[599])  # only 599 finite returns in window -> missing
    # row 799 uses returns 80..799 (720 values)
    assert np.isclose(v[799], np.std(rets[80:800], ddof=1), rtol=1e-12)
    # daily volatility in price units: price * hourly return std * sqrt(24)
    # (same scale as the frozen features.py sc = exp(lp)*vol*sqrt(24))
    d = fc.daily_range_vol(pc)
    assert np.isclose(d[799], pc[799] * v[799] * np.sqrt(24.0), rtol=1e-12)
    assert np.isclose(fc.daily_range_vol(np.full(900, 50.0))[-1], 0.0)


def test_zscore_matches_frozen_and_clips():
    rng = np.random.default_rng(3)
    x = pd.Series(rng.normal(size=1600))
    out = fc.zscore(x)
    ref = fc.ic.zscore(x)
    assert out.equals(ref)
    y = x.copy()
    y.iloc[1500] = 500.0
    z = fc.zscore(y)
    assert z.iloc[1500] == 4.0  # clip +4
    y.iloc[1500] = -500.0
    assert fc.zscore(y).iloc[1500] == -4.0
    # insufficient history is missing
    short = pd.Series(np.arange(500, dtype=float))
    assert fc.zscore(short).isna().all()


# --------------------------------------------------------------- footprint
def test_hourly_footprint_stats_hand():
    t = _t(5)
    # hour 0: buy stack of 3 buckets (100,110,120); sell run of 2 (120,130)
    rows = [
        (0, 100, 5.0, 0.0),
        (0, 110, 9.0, 2.0),
        (0, 120, 12.0, 3.0),
        (0, 130, 1.0, 10.0),
        # hour 1: sell stack of 3 (190,200,210); buy run of 1
        (1, 190, 8.0, 1.0),
        (1, 200, 0.0, 7.0),
        (1, 210, 0.0, 6.0),
        # hour 3: unfinished high only (top buy>sell, bottom sell<buy)
        (3, 500, 9.0, 2.0),
        (3, 510, 8.0, 1.0),
        # hour 4: both unfinished (bottom sell>buy, top buy>sell) -> 0
        (4, 400, 1.0, 10.0),
        (4, 410, 9.0, 2.0),
        # hour 2 has no rows -> missing
    ]
    hour_idx = np.array([r[0] for r in rows])
    bucket = np.array([r[1] for r in rows], dtype=np.int64)
    buy = np.array([r[2] for r in rows])
    sell = np.array([r[3] for r in rows])
    hi = np.array([140, 220, 300, 520, 420.0])
    lo = np.array([100, 180, 250, 490, 390.0])
    st = fc.hourly_footprint_stats(t, hour_idx, bucket, buy, sell, hi, lo)
    assert list(st.columns) == ["volume", "price_volume", "stacks",
                                "poc_pos", "unf"]
    assert st["volume"].iloc[0] == 42.0
    assert st["price_volume"].iloc[0] == 5150.0
    assert st["stacks"].iloc[0] == 1.0  # 1 buy stack - 0 sell stacks
    assert np.isclose(st["poc_pos"].iloc[0], 0.625)
    assert st["unf"].iloc[0] == 0.0
    assert st["volume"].iloc[1] == 22.0
    assert st["price_volume"].iloc[1] == 4480.0
    assert st["stacks"].iloc[1] == -1.0
    assert np.isclose(st["poc_pos"].iloc[1], 0.375)
    assert st["unf"].iloc[1] == 0.0
    assert st.iloc[2].isna().all()  # missing footprint hour -> all NaN
    assert st["unf"].iloc[3] == 1.0  # unfinished high only
    assert st["unf"].iloc[4] == 0.0  # unfinished high and low cancel


# --------------------------------------------------------------- family A
def test_family_a_hand_windows_and_clip():
    n = 30
    t = _t(n)
    hv = np.ones(n)
    hpv = np.r_[np.full(24, 10.0), np.full(6, 20.0)]
    pc = np.zeros(n)
    d = np.full(n, 10.0)
    out = fc.family_a_raw(t, pc, d, hv, hpv, windows=(2, 3))
    assert list(out.columns) == ["A_dist_2", "A_dist_3",
                                 "A_chg24_2", "A_chg24_3"]
    # vwap_2[i] = mean(hpv[i-1], hpv[i]) for i>=1
    # at i=29: vwap_2=20, pc=0 -> dist = -20/10 = -2
    assert out["A_dist_2"].iloc[29] == -2.0
    assert out["A_dist_3"].iloc[29] == -2.0
    # clip +/-8 with d=1: -20 -> -8
    clipped = fc.family_a_raw(t, pc, np.ones(n), hv, hpv, windows=(2, 3))
    assert clipped["A_dist_2"].iloc[29] == -8.0
    assert clipped["A_chg24_2"].iloc[25] == 8.0
    assert np.isnan(out["A_dist_2"].iloc[0])
    # chg24 = (vwap[i] - vwap[i-24]) / d ; with d=10 the 10-unit change is 1.0
    # w=2: i=24 vwap=15, i=0 NaN -> NaN; i=25: 20 - 10 = 10 -> 1.0; i=29 -> 1.0
    assert np.isnan(out["A_chg24_2"].iloc[24])
    assert out["A_chg24_2"].iloc[25] == 1.0
    assert out["A_chg24_2"].iloc[29] == 1.0
    # w=3: i=25 vwap=50/3, i=1 NaN -> NaN; i=26: 20 - 10 = 10 -> 1.0
    assert np.isnan(out["A_chg24_3"].iloc[25])
    assert out["A_chg24_3"].iloc[26] == 1.0
    assert out["A_chg24_3"].iloc[29] == 1.0
    # missing hour propagates through the full window
    hv2 = hv.copy()
    hv2[5] = np.nan
    out2 = fc.family_a_raw(t, pc, d, hv2, hpv, windows=(2, 3))
    assert np.isnan(out2["A_dist_2"].iloc[5])
    assert np.isnan(out2["A_dist_2"].iloc[6])  # window 5..6 includes NaN
    assert np.isfinite(out2["A_dist_2"].iloc[7])


def test_family_a_ic():
    n = 60
    t = _t(n)
    rng = np.random.default_rng(11)
    hv = rng.uniform(1, 5, n)
    hpv = rng.uniform(100, 500, n)
    pc = rng.uniform(100, 120, n)
    d = rng.uniform(0.5, 2.0, n)
    out = fc.build_family_a(t, pc, d, hv, hpv, windows=(2, 3))
    raw = fc.family_a_raw(t, pc, d, hv, hpv, windows=(2, 3))
    _frame_same(out, raw)  # A is not standardized


# --------------------------------------------------------------- family B
def test_family_b_hand_lifetimes_and_monthly():
    nday = 6
    n = nday * 24
    t = _t(n)
    lev = np.full((nday, 5), np.nan)
    for day, vpoc in enumerate([100.0, 120.0, 101.5, 140.0, 150.0, 160.0]):
        lev[day] = [0.0, 0.0, vpoc, 0.0, 0.0]
    hi = np.full(n, 110.0)
    lo = np.full(n, 90.0)
    pc = np.full(n, 95.0)
    # day 1: hi<=99 so level 100 is NOT touched; day 1 vpoc is 120
    hi[24:48] = 99.0
    lo[24:48] = 90.0
    # day 2: pc=101; first hour touches 100 (hi 100.5, lo 99.5)
    pc[48:72] = 101.0
    hi[48:72] = 100.5
    lo[48:72] = 99.5
    hi[48] = 100.5
    lo[48] = 99.5
    # day 2 later hours must not touch 120
    hi[49:72] = 100.5
    # day 3-5: far, avoid touching 101.5/120/etc
    hi[72:] = 100.5
    lo[72:] = 98.0
    d = np.full(n, 10.0)
    monthly = {(2019, 12): (90.0, 110.0, 100.0)}
    raw = fc.family_b_raw(t, pc, hi, lo, d, lev, monthly, lookback_days=2)
    assert list(raw.columns) == ["B_mVAL", "B_mVAH", "B_mVPOC",
                                 "B_near_above", "B_near_below",
                                 "B_count5d_raw"]
    # day 1 row 30: prev month Dec 2019 -> distances (level-pc)/d
    # pc=95: mVAL=(90-95)/10=-0.5, mVAH=(110-95)/10=1.5, mVPOC=(100-95)/10=0.5
    assert np.isclose(raw["B_mVAL"].iloc[30], -0.5)
    assert np.isclose(raw["B_mVAH"].iloc[30], 1.5)
    assert np.isclose(raw["B_mVPOC"].iloc[30], 0.5)
    # alives at day1 row30: only day0 vpoc=100 (above 95) -> 0.5; below none
    assert np.isclose(raw["B_near_above"].iloc[30], 0.5)
    assert np.isnan(raw["B_near_below"].iloc[30])
    assert raw["B_count5d_raw"].iloc[30] == 1.0
    # day 1 rows persist until day 1 end (row 47): level 100 still alive
    assert np.isclose(raw["B_near_above"].iloc[47], 0.5)
    # day 2 row 48: level 100 touched at hour 48 -> removed; day2 vpoc=101.5 is
    # NOT visible on day 2; only day1 vpoc=120 alive -> above 101 by 19/10=1.9
    assert np.isclose(raw["B_near_above"].iloc[48], 1.9)
    assert np.isnan(raw["B_near_below"].iloc[48])
    assert raw["B_count5d_raw"].iloc[48] == 1.0
    assert np.isclose(raw["B_mVAL"].iloc[48], (90 - 101) / 10.0)
    # day 3 rows (D=3, candidates days 1,2 -> vpocs 120,101.5): pc=95
    # nearest above = 101.5 (day 2's level now visible) -> (101.5-95)/10=0.65
    assert np.isclose(raw["B_near_above"].iloc[72], 0.65)
    assert np.isnan(raw["B_near_below"].iloc[72])
    assert raw["B_count5d_raw"].iloc[72] == 2.0
    # month without an entry -> monthly distances missing
    monthly2 = {}
    raw2 = fc.family_b_raw(t, pc, hi, lo, d, lev, monthly2, lookback_days=2)
    assert np.isnan(raw2["B_mVAL"]).all()
    # default lookback is 90 (structure checked in constants test)
    built = fc.build_family_b(t, pc, hi, lo, d, lev, monthly,
                              lookback_days=2)
    assert list(built.columns) == fc.B_COLUMNS
    # distances in B are already divided by d and clipped +/-8; the count is Z
    raw_preclip = raw["B_near_above"].to_numpy()
    lower = np.abs(raw_preclip) > 8
    assert not lower.any()
    ref = raw.copy()
    ref["B_count5d"] = fc.zscore(raw["B_count5d_raw"])
    built_cmp = built.copy()
    assert _same(built_cmp["B_near_above"].to_numpy(),
                 ref["B_near_above"].to_numpy())
    assert _same(built_cmp["B_count5d"].to_numpy(),
                 ref["B_count5d"].to_numpy())


def test_family_b_90day_window_and_clip():
    nday = 92
    n = nday * 24
    t = _t(n)
    lev = np.full((nday, 5), np.nan)
    lev[:, 2] = 200.0
    lev[0, 2] = 90.0
    hi = np.full(n, 110.0)
    lo = np.full(n, 100.0)
    pc = np.full(n, 105.0)
    d = np.full(n, 10.0)
    monthly = {(2019, 12): (90.0, 110.0, 100.0)}
    raw = fc.family_b_raw(t, pc, hi, lo, d, lev, monthly)
    # day 90 (indices 2160..2183): candidates days 0..89 -> day0 vpoc=90 alive
    assert np.isclose(raw["B_near_below"].iloc[2170], 1.5)
    # above: day1..89 vpoc=200 -> (200-105)/10=9.5 -> clipped 8
    assert raw["B_near_above"].iloc[2170] == 8.0
    # day 91 (indices 2184..): day 0 no longer in the last 90 completed days
    assert np.isnan(raw["B_near_below"].iloc[2190])
    assert raw["B_near_above"].iloc[2190] == 8.0


# --------------------------------------------------------------- family C
def test_family_c_hand_day_and_week_breaks():
    nday = 10
    n = nday * 24
    t = _t(n)
    hi = np.full(n, 95.0)
    lo = np.full(n, 95.0)
    pc = np.full(n, 95.0)
    # day 0 daily high/low 100/90 (prev-day levels of day 1)
    hi[2] = 100.0
    lo[5] = 90.0
    # day 1 daily high/low 100/90 (prev-day levels of day 2)
    hi[30] = 100.0
    lo[31] = 90.0
    # day 2: hour 50 breaks day-1 high (105>100) and closes inside (96<100)
    hi[50] = 105.0
    pc[50] = 96.0
    lo[50] = 95.0
    # hour 51 breaks day-1 low (80<90) and closes inside (94>90)
    lo[51] = 80.0
    pc[51] = 94.0
    hi[51] = 95.0
    # hour 52 breaks high but closes OUTSIDE (101 >= 100) -> no flag
    hi[52] = 105.0
    pc[52] = 101.0
    lo[52] = 95.0
    # hour 70 breaks high and closes inside
    hi[70] = 105.0
    pc[70] = 98.0
    lo[70] = 95.0
    # day 5 (week 2, indices 120..): week 1 high=105, low=80
    hi[130] = 106.0
    pc[130] = 100.0
    lo[130] = 95.0
    lo[131] = 79.0
    pc[131] = 85.0
    hi[131] = 95.0
    raw = fc.family_c_raw(t, pc, hi, lo, windows=(2, 3))
    assert list(raw.columns) == ["C_day_2", "C_day_3", "C_week_2",
                                 "C_week_3"]
    assert raw["C_day_2"].iloc[50] == 1.0
    assert raw["C_day_2"].iloc[51] == 0.0  # flags +1 and -1 cancel
    assert raw["C_day_2"].iloc[52] == -1.0  # -1 (hour 51) + 0 (closed outside)
    assert raw["C_day_2"].iloc[70] == 1.0
    assert raw["C_day_3"].iloc[51] == 0.0  # 0 + 1 - 1
    assert raw["C_day_3"].iloc[52] == 0.0  # 1 - 1 + 0
    assert raw["C_week_2"].iloc[130] == 1.0
    assert raw["C_week_2"].iloc[131] == 0.0
    # week 1 has no previous week data -> no week flags in days 0..4
    # (row 0 is NaN: the full 2-hour rolling window is incomplete)
    assert np.isnan(raw["C_week_2"].iloc[0])
    assert (raw["C_week_2"].iloc[1:120] == 0.0).all()
    # day 1 (indices 24..47): prev day high 100/low 90, no breaks
    assert (raw["C_day_2"].iloc[24:48] == 0.0).all()
    built = fc.build_family_c(t, pc, hi, lo, windows=(2, 3))
    assert list(built.columns) == ["C_day_2", "C_day_3", "C_week_2", "C_week_3"]


def test_family_c_default_columns_and_z():
    n = 1600
    t = _t(n)
    rng = np.random.default_rng(5)
    pc = 100 + rng.normal(0, 0.5, n)
    hi = pc + rng.uniform(0.1, 1.0, n)
    lo = pc - rng.uniform(0.1, 1.0, n)
    out = fc.build_family_c(t, pc, hi, lo)
    raw = fc.family_c_raw(t, pc, hi, lo)
    assert list(out.columns) == fc.C_COLUMNS
    for c in fc.C_COLUMNS:
        assert _same(out[c].to_numpy(), fc.zscore(raw[c]).to_numpy()), c


# --------------------------------------------------------------- family D
def test_family_d_hand_bounded_positions():
    n = 72
    t = _t(n)
    pc = 100.0 + 0.01 * np.arange(n)
    delta = np.r_[np.ones(24), -np.ones(24), np.ones(24)]
    out = fc.family_d_raw(t, pc, delta, windows_days=(1, 2))
    assert list(out.columns) == ["D_pd_1", "D_pd_2"]
    # i=23: window 0..23: price pos 1, delta pos 1 -> 0
    assert np.isclose(out["D_pd_1"].iloc[23], 0.0)
    # i=47: window 24..47: price pos 1, cd falls 23..0 -> pos 0 -> 1
    assert np.isclose(out["D_pd_1"].iloc[47], 1.0)
    # i=71: window 48..71: price pos 1, cd rises 1..24 -> pos 1 -> 0
    assert np.isclose(out["D_pd_1"].iloc[71], 0.0)
    # i=47 w=2 (0..47): cd min 0 at 47, max 24 at 23 -> pos 0 -> 1
    assert np.isclose(out["D_pd_2"].iloc[47], 1.0)
    # i=71 w=2 (24..71): cd min 0 at 47, max 24 at 71 -> pos 1 -> 0
    assert np.isclose(out["D_pd_2"].iloc[71], 0.0)
    # insufficient window -> missing
    assert np.isnan(out["D_pd_1"].iloc[22])
    # flat window -> NaN (zero range)
    flat = np.full(n, 100.0)
    out2 = fc.family_d_raw(t, flat, delta, windows_days=(1,))
    assert np.isnan(out2["D_pd_1"].iloc[47])
    # bounded, never standardized (values in [-1, 1])
    assert out.abs().max().max() <= 1.0 + 1e-12
    built = fc.build_family_d(t, pc, delta, windows_days=(1, 2))
    _frame_same(built, out)


# --------------------------------------------------------------- family E
def test_family_e_hand_rolling_and_population():
    n = 5
    t = _t(n)
    stats = pd.DataFrame({
        "volume": np.ones(n),
        "price_volume": np.ones(n),
        "stacks": [1.0, -1.0, 0.0, 2.0, np.nan],
        "poc_pos": [0.5, 0.25, 0.75, 0.5, np.nan],
        "unf": [1.0, -1.0, 1.0, 0.0, np.nan],
    }, index=t)
    raw = fc.family_e_raw(t, stats, windows_stacks=(2, 3),
                          windows_poc=(2, 3), windows_unf=(2, 3))
    assert list(raw.columns) == ["E_stacks_2", "E_stacks_3",
                                 "E_pocpos_2", "E_pocpos_3",
                                 "E_unf_2", "E_unf_3"]
    assert raw["E_stacks_2"].iloc[1] == 0.0
    assert raw["E_stacks_2"].iloc[2] == -1.0
    assert raw["E_stacks_2"].iloc[3] == 2.0
    assert np.isnan(raw["E_stacks_2"].iloc[4])  # full window needs all finite
    assert raw["E_stacks_3"].iloc[2] == 0.0
    assert raw["E_stacks_3"].iloc[3] == 1.0
    assert np.isclose(raw["E_pocpos_2"].iloc[1], 0.375)
    assert np.isclose(raw["E_pocpos_2"].iloc[3], 0.625)
    assert np.isclose(raw["E_pocpos_3"].iloc[2], 0.5)
    assert np.isclose(raw["E_pocpos_3"].iloc[3], 0.5)
    assert raw["E_unf_2"].iloc[1] == 0.0
    assert raw["E_unf_2"].iloc[3] == 1.0
    assert raw["E_unf_3"].iloc[2] == 1.0
    assert raw["E_unf_3"].iloc[3] == 0.0
    # build applies Z to every column
    assert list(fc.build_family_e(t, stats, windows_stacks=(2, 3),
                                  windows_poc=(2, 3),
                                  windows_unf=(2, 3)).columns) == [
        "E_stacks_2", "E_stacks_3", "E_pocpos_2", "E_pocpos_3",
        "E_unf_2", "E_unf_3"]


# --------------------------------------------------------------- family F
def test_daily_regime_hand_monotonic_and_inside():
    n = 40
    idx = pd.date_range("2020-01-01", periods=n, freq="D")
    dc = 100.0 + np.arange(n) * 1.0
    dh = dc + 1.0
    dl = dc - 1.0
    pv = np.zeros(n)
    pvh = np.full(n, 1000.0)
    out = fc.daily_regime_raw(dh, dl, dc, pv, pvh)
    assert list(out.columns) == fc.F_COLUMNS
    # monotonic up +1/day with high-low=2 -> ADX = 100 after warm-up
    assert np.isnan(out["F_adx14"].iloc[26])
    assert np.isclose(out["F_adx14"].iloc[27], 100.0)
    assert np.isclose(out["F_adx14"].iloc[35], 100.0)
    # RSI 100 (avg_loss == 0, avg_gain > 0)
    assert np.isclose(out["F_rsi14"].iloc[35], 100.0)
    # efficiency 10 and 30 days = 1
    assert np.isclose(out["F_eff10"].iloc[20], 1.0)
    assert np.isclose(out["F_eff30"].iloc[35], 1.0)
    # vol5/vol30 hand reference: last 5 vs last 30 daily log returns
    d = 35
    r = np.diff(np.log(dc[d - 30:d + 1]))
    exp = np.std(r[-5:], ddof=1) / np.std(r, ddof=1)
    assert np.isclose(out["F_vol5_30"].iloc[d], exp, rtol=1e-12)
    # inside share 1.0; then one day outside -> 29/30
    assert np.isclose(out["F_va_inside30"].iloc[35], 1.0)
    pvh2 = pvh.copy()
    pvh2[35] = 0.0  # day 35 close outside previous VA [0, 0]
    out2 = fc.daily_regime_raw(dh, dl, dc, pv, pvh2)
    assert np.isclose(out2["F_va_inside30"].iloc[35], 29.0 / 30.0)
    # constant prices: RSI 50, zero gains/losses
    flat = np.full(n, 100.0)
    outf = fc.daily_regime_raw(flat + 1.0, flat, flat, pv, pvh)
    assert np.isclose(outf["F_rsi14"].iloc[20], 50.0)


def test_family_f_conservative_day_mapping_and_z():
    nday = 40
    n = nday * 24
    t = _t(n)
    rng = np.random.default_rng(9)
    pc = 100 + rng.normal(0, 1.0, n)
    hi = pc + 1.0
    lo = pc - 1.0
    lev = np.full((nday, 5), np.nan)
    lev[:, 0] = 0.0
    lev[:, 1] = 1000.0
    out = fc.family_f_raw(t, pc, hi, lo, lev)
    # rows 0..23 (day 0): no completed day before day 0 -> missing
    assert out.iloc[:24].isna().all().all()
    # day D rows (24D..24D+23) use the daily value of day D-1 (conservative)
    dbars = fc.daily_bars_from_hourly(t, pc, hi, lo)
    pv = np.r_[np.nan, lev[:-1, 0]]
    pvh = np.r_[np.nan, lev[:-1, 1]]
    dreg = fc.daily_regime_raw(dbars[1], dbars[2], dbars[3], pv, pvh)
    # days >= 28 have finite daily values; compare all 24 rows of each such day
    for D in (28, 29, 35, 39):
        for row in range(24 * D, 24 * D + 24):
            for c in fc.F_COLUMNS:
                assert _same(np.array([out[c].iloc[row]]),
                             np.array([dreg[c].iloc[D - 1]])), (c, row)
    # build applies Z
    n2 = 1600
    t2 = _t(n2)
    nd2 = n2 // 24
    pc2 = 100 + rng.normal(0, 1.0, n2)
    hi2 = pc2 + 1.0
    lo2 = pc2 - 1.0
    lev2 = np.full((nd2 + 1, 5), np.nan)
    lev2[:, 0] = 0.0
    lev2[:, 1] = 1000.0
    built = fc.build_family_f(t2, pc2, hi2, lo2, lev2)
    raw = fc.family_f_raw(t2, pc2, hi2, lo2, lev2)
    assert list(built.columns) == fc.F_COLUMNS
    for c in fc.F_COLUMNS:
        assert _same(built[c].to_numpy(), fc.zscore(raw[c]).to_numpy()), c


# --------------------------------------------------------------- family H
def test_family_h_is_a_to_f_concatenated():
    nday = 92
    n = nday * 24
    t = _t(n)
    rng = np.random.default_rng(21)
    pc = 100 + rng.normal(0, 1.0, n)
    hi = pc + 1.0
    lo = pc - 1.0
    d = np.full(n, 1.0)
    hv = rng.uniform(1, 3, n)
    hpv = hv * (pc - 0.5)
    stats = pd.DataFrame({
        "volume": hv, "price_volume": hpv,
        "stacks": rng.integers(-2, 3, n).astype(float),
        "poc_pos": rng.uniform(0, 1, n),
        "unf": rng.integers(-1, 2, n).astype(float),
    }, index=t)
    lev = np.full((nday, 5), np.nan)
    lev[:, 2] = 100.0
    monthly = {}
    delta = rng.normal(0, 1, n)
    h = fc.build_family_h(t, pc, hi, lo, d, hv, hpv, stats, lev, monthly, delta)
    assert list(h.columns) == fc.H_COLUMNS
    assert _same(h["A_dist_7"].to_numpy(),
                 fc.build_family_a(t, pc, d, hv, hpv)["A_dist_7"].to_numpy())
    assert _same(h["B_near_above"].to_numpy(),
                 fc.build_family_b(t, pc, hi, lo, d, lev,
                                   monthly)["B_near_above"].to_numpy())
    assert _same(h["D_pd_7"].to_numpy(),
                 fc.build_family_d(t, pc, delta)["D_pd_7"].to_numpy())


# --------------------------------------------------------------- family G
def test_purge_for_long_targets_and_targets_do_not_cross_end():
    assert fc.target_purge(8) == 73
    assert fc.target_purge(24) == 73
    assert fc.target_purge(72) == 73
    assert fc.target_purge(168) == 337
    assert fc.target_purge(336) == 337
    n = 400
    t = _t(n)
    o5 = pd.Series(100.0 * np.exp(0.001 * np.arange(n)), index=t)
    vol = pd.Series(np.full(n, 0.01), index=t)
    Y = fc.build_targets_ext(o5, vol)
    assert set(Y.keys()) == set(fc.HORIZONS_G)
    for h in fc.HORIZONS_G:
        y = Y[h].to_numpy()
        # finite iff i + 1 + h <= n - 1
        assert np.isfinite(y[n - 2 - h])
        assert np.isnan(y[n - 1 - h])
        assert np.isnan(y[n - 1])  # never wraps/crosses the series end
        assert np.isnan(y[-h:]).all()
        exp = np.log(o5.iloc[1 + h] / o5.iloc[1]) / (0.01 * np.sqrt(h))
        assert np.isclose(y[0], min(5.0, max(-5.0, exp)), rtol=1e-12)
    # purge mask boundary on the 4h decision grid
    tt = pd.date_range("2023-11-01", periods=24 * 60, freq="h")
    m = pd.Timestamp("2024-01-01")
    ok = np.ones(len(tt), dtype=bool)
    tr73 = fc.train_mask(ok, tt, m, fc.target_purge(72))
    tr337 = fc.train_mask(ok, tt, m, fc.target_purge(336))
    even = np.arange(len(tt)) % 2 == 0
    early73 = tt <= m - pd.Timedelta(hours=73)
    assert tr73[early73].sum() == int((even & early73).sum())
    assert tr73[even & early73].all()
    assert not tr73[~early73].any()
    early337 = tt <= m - pd.Timedelta(hours=337)
    assert tr337[even & early337].all()
    assert not tr337[~early337].any()
    assert (tr337 <= tr73).all() and int(tr337.sum()) < int(tr73.sum())
    # only even grid indices and ok rows are kept
    assert int(np.flatnonzero(tr73).size) == int(tr73.sum())
    assert (np.flatnonzero(tr73) % 2 == 0).all()
    ok2 = ok.copy()
    ok2[10] = False
    assert not fc.train_mask(ok2, tt, m, 73)[10]


# --------------------------------------------------------------- family I
def test_trend_partner_hand_and_shift():
    n = 200
    t = _t(n)
    # increasing 2-hour returns: trend signal increases over the decision grid
    pc = np.exp(0.001 * np.arange(n) ** 2 / 2.0)
    av = np.full(n, 0.1)
    sig = fc.trend_signal(pc, lookback_hours=2)
    assert np.isnan(sig[0]) and np.isnan(sig[1])
    assert sig[10] == pytest.approx(pc[10] / pc[8] - 1.0)
    pc_long = np.exp(0.0001 * np.arange(400))
    full = fc.trend_signal(pc_long, lookback_hours=336)
    assert np.isnan(full[:336]).all() and np.isfinite(full[336])
    k4, pos = fc.trend_position(pc, t, av, lookback_hours=2, window=4,
                                min_obs=2)
    assert len(k4) == len(pos)
    assert (t[k4].hour % 4 == 0).all()
    # monotonically rising signal: percentile 1.0 from the 3rd decision on
    assert pos[0] == 0.0 and pos[1] == 0.0
    assert np.isclose(pos[2], 1.0)
    assert np.isclose(pos[-1], 1.0)
    # combine half v1 half trend position at the requested decisions
    base_pos = np.array([-0.5, 0.5, 1.0])
    idx = k4[[0, 2, 3]]
    comb = fc.combine_trend_position(base_pos, idx, k4, pos)
    exp = 0.5 * base_pos + 0.5 * pos[[0, 2, 3]]
    assert np.allclose(comb, exp)
    comb0 = fc.combine_trend_position(base_pos, idx, k4, pos, weight=0.0)
    assert np.allclose(comb0, base_pos)
    # rolling the trend position by k days is 6*k decisions
    arr = np.arange(30, dtype=float)
    rolled = fc.roll_decisions(arr, 2)
    assert np.allclose(rolled, np.roll(arr, 12))


# --------------------------------------------------------------- causality
def test_causality_garbage_future_every_family():
    nday = 12
    n = nday * 24
    t = _t(n)
    rng = np.random.default_rng(41)
    pc = 100 + rng.normal(0, 1.0, n)
    hi = pc + 1.0
    lo = pc - 1.0
    d = np.full(n, 1.0)
    hv = rng.uniform(1, 3, n)
    hpv = hv * (pc - 0.5)
    stats = pd.DataFrame({
        "volume": hv, "price_volume": hpv,
        "stacks": rng.integers(-2, 3, n).astype(float),
        "poc_pos": rng.uniform(0, 1, n),
        "unf": rng.integers(-1, 2, n).astype(float),
    }, index=t)
    lev = np.full((nday, 5), np.nan)
    lev[:, 0] = 90.0
    lev[:, 1] = 110.0
    lev[:, 2] = 100.0
    monthly = {(2019, 12): (90.0, 110.0, 100.0)}
    delta = rng.normal(0, 1, n)
    cut = 8 * 24  # day boundary
    kw = dict(windows=(3, 5))
    base = {
        "A": fc.family_a_raw(t, pc, d, hv, hpv, windows=(3, 5)),
        "B": fc.family_b_raw(t, pc, hi, lo, d, lev, monthly, lookback_days=90),
        "C": fc.family_c_raw(t, pc, hi, lo, windows=(3, 5)),
        "D": fc.family_d_raw(t, pc, delta, windows_days=(1, 2)),
        "E": fc.family_e_raw(t, stats, windows_stacks=(3, 5),
                             windows_poc=(3, 5), windows_unf=(3, 5)),
        "F": fc.family_f_raw(t, pc, hi, lo, lev),
    }
    pc2 = pc.copy(); hi2 = hi.copy(); lo2 = lo.copy(); d2 = d.copy()
    hv2 = hv.copy(); hpv2 = hpv.copy(); delta2 = delta.copy()
    pc2[cut:] *= 1.37; hi2[cut:] *= 1.9; lo2[cut:] *= 0.3; d2[cut:] *= 3
    hv2[cut:] *= 7.0; hpv2[cut:] *= 0.2; delta2[cut:] *= -11.0
    lev2 = lev.copy(); lev2[cut // 24:] = 777.0
    stats2 = stats.copy()
    stats2.iloc[cut:] = stats2.iloc[cut:] * -5.0 + 3.0
    monthly2 = dict(monthly)
    monthly2[(2020, 1)] = (1e4, 2e4, 3e4)  # future month, rows before cut = Jan
    after = {
        "A": fc.family_a_raw(t, pc2, d2, hv2, hpv2, windows=(3, 5)),
        "B": fc.family_b_raw(t, pc2, hi2, lo2, d2, lev2, monthly2,
                             lookback_days=90),
        "C": fc.family_c_raw(t, pc2, hi2, lo2, windows=(3, 5)),
        "D": fc.family_d_raw(t, pc2, delta2, windows_days=(1, 2)),
        "E": fc.family_e_raw(t, stats2, windows_stacks=(3, 5),
                             windows_poc=(3, 5), windows_unf=(3, 5)),
        "F": fc.family_f_raw(t, pc2, hi2, lo2, lev2),
    }
    for fam in base:
        a = base[fam].iloc[:cut].to_numpy(dtype=float)
        b = after[fam].iloc[:cut].to_numpy(dtype=float)
        assert np.array_equal(np.isnan(a), np.isnan(b)), fam
        m = ~np.isnan(a)
        assert np.array_equal(a[m], b[m]), fam
        # future actually changes at least one later row for causal builders
        assert not _same(base[fam].to_numpy(dtype=float)[cut:].ravel(),
                         after[fam].to_numpy(dtype=float)[cut:].ravel()), fam


# --------------------------------------------------------------- stagnation
def test_stagnation_daily_results_and_combined_windows():
    days = pd.date_range("2020-01-01", periods=6, freq="D")
    t_dec = pd.DatetimeIndex([d + pd.Timedelta(hours=h)
                              for d in days for h in (0, 4)])
    per_day = [1.0, -2.0, -1.0, 3.0, 3.0, -1.0]
    x = np.repeat(np.array(per_day) / 2.0, 2)
    assert fc.stagnation_days(x, t_dec) == 2
    assert fc.daily_series(x, t_dec).tolist() == per_day
    # combined: S daily [1,-2,-1], A daily [3,3,-1] -> concat run longest 2
    t_s = pd.DatetimeIndex([days[k] for k in range(3)])
    t_a = pd.DatetimeIndex([days[k] for k in range(3)])
    xs = np.array([1.0, -2.0, -1.0])
    xa = np.array([3.0, 3.0, -1.0])
    assert fc.combined_stagnation(xs, t_s, xa, t_a) == 2
    # cumulative is not reset between the windows (run crosses the join)
    xs2 = np.array([1.0, -0.5])
    xa2 = np.array([-0.4, -0.4])
    # cum 1, 0.5, 0.1, -0.3 -> peak 1,1,1,1; under F,T,T,T -> run 3
    assert fc.combined_stagnation(xs2, t_s[:2], xa2, t_a[:2]) == 3
    # single-window combined equals the single-window stagnation
    assert fc.combined_stagnation(x, t_dec, np.array([]), t_dec[:0]) == 2


# --------------------------------------------------------------- selection
def test_selection_eligibility_boundaries_and_choice():
    assert fc.candidate_eligible(0.05, 0.0, 10, 10) is True
    assert fc.candidate_eligible(0.0499999, 0.0, 10, 10) is False
    assert fc.candidate_eligible(0.05, -1e-9, 10, 10) is False
    assert fc.candidate_eligible(0.05, 0.0, 10, 11) is True
    assert fc.candidate_eligible(0.05, 0.0, 11, 10) is False
    base = {"sharpe_A": 1.5, "sharpe_S": 1.2, "stag_combined": 10}
    table = {
        "A": {"sharpe_A": 1.55, "sharpe_S": 1.2, "stag_combined": 10},
        "B": {"sharpe_A": 1.60, "sharpe_S": 1.15, "stag_combined": 5},
        "C": {"sharpe_A": 1.70, "sharpe_S": 1.30, "stag_combined": 11},
        "D": {"sharpe_A": 1.55, "sharpe_S": 1.25, "stag_combined": 9},
        "E": {"sharpe_A": 1.55, "sharpe_S": 1.25, "stag_combined": 9},
        "F": {"sharpe_A": 1.50, "sharpe_S": 1.30, "stag_combined": 5},
        "G": {"sharpe_A": 1.60, "sharpe_S": 1.10, "stag_combined": 5},
        "H": {"sharpe_A": 1.50, "sharpe_S": 1.20, "stag_combined": 10},
        "I": {"sharpe_A": 1.54, "sharpe_S": 1.10, "stag_combined": 1},
    }
    sel = fc.select_candidate(table, base)
    assert sel["eligible"]["A"] is True
    assert sel["eligible"]["B"] is False  # S gain negative
    assert sel["eligible"]["C"] is False  # combined stagnation longer
    assert sel["eligible"]["D"] is True
    assert sel["eligible"]["E"] is True
    assert sel["eligible"]["F"] is False  # A gain below 0.05
    assert sel["eligible"]["G"] is False
    assert sel["eligible"]["H"] is False
    assert sel["eligible"]["I"] is False
    assert sel["chosen"] == "D"  # tie D/E broken by fixed order
    assert np.isclose(sel["mean_sharpe_gain"]["D"], 0.05)
    assert np.isclose(sel["mean_sharpe_gain"]["A"], 0.025)
    # none eligible -> chosen None
    table2 = {k: dict(v, sharpe_A=1.4, sharpe_S=1.0) for k, v in table.items()}
    sel2 = fc.select_candidate(table2, base)
    assert sel2["chosen"] is None
    assert not any(sel2["eligible"].values())


# --------------------------------------------------------------- gates
def test_gate_g1_g2_g3_g5_g6_and_verdict_boundaries():
    # G1: Sharpe at least 0.10 higher and annual not lower
    assert fc.gate_g1(1.60, 1.50, 20.0, 20.0) is True
    assert fc.gate_g1(1.599999, 1.50, 20.0, 20.0) is False
    assert fc.gate_g1(1.70, 1.50, 19.9999, 20.0) is False
    # G2: drawdown not larger (equal passes)
    assert fc.gate_g2(10.0, 10.0) is True
    assert fc.gate_g2(10.0001, 10.0) is False
    # G3: stagnation at least 10% shorter (inclusive 0.90 boundary)
    assert fc.gate_g3(9.0, 10.0) is True
    assert fc.gate_g3(9.0001, 10.0) is False
    assert fc.gate_g3(10.0, 10.0) is False
    # G5: strictly better annual after removing 5 best episodes of each
    assert fc.gate_g5(5.0, 4.999) is True
    assert fc.gate_g5(5.0, 5.0) is False
    # G6 per half: Sharpe strictly greater AND annual not lower
    assert fc.gate_g6(1.5, 1.4, 20.0, 20.0) is True
    assert fc.gate_g6(1.5, 1.5, 25.0, 20.0) is False
    assert fc.gate_g6(1.6, 1.4, 19.9, 20.0) is False
    # verdicts
    all6 = {k: True for k in ("G1", "G2", "G3", "G4", "G5", "G6")}
    assert fc.verdict_v13("D", all6) == "IMPROVES"
    assert fc.verdict_v13(None, all6) == "NO IMPROVEMENT"
    assert fc.verdict_v13(None, None) == "NO IMPROVEMENT"
    prom = {"G1": True, "G2": False, "G3": True, "G4": True,
            "G5": False, "G6": False}
    assert fc.verdict_v13("D", prom) == "PROMISING"
    prom2 = {"G1": True, "G2": True, "G3": True, "G4": True,
             "G5": True, "G6": True}
    assert fc.verdict_v13("D", dict(prom2, G5=False)) == "PROMISING"
    no_g4 = {"G1": True, "G2": True, "G3": True, "G4": False,
             "G5": True, "G6": True}
    assert fc.verdict_v13("D", no_g4) == "NOT CONFIRMED"
    no_g1 = {"G1": False, "G2": True, "G3": True, "G4": True,
             "G5": True, "G6": True}
    assert fc.verdict_v13("D", no_g1) == "NOT CONFIRMED"
    no_g3 = {"G1": True, "G2": True, "G3": False, "G4": True,
             "G5": True, "G6": True}
    assert fc.verdict_v13("D", no_g3) == "NOT CONFIRMED"


def test_g4_shifts_and_pvalue_completion_boundaries():
    s1 = fc.shifts_100()
    s2 = fc.shifts_100()
    assert len(s1) == 100 and np.array_equal(s1, s2)
    assert int(s1.min()) >= 30 and int(s1.max()) <= 2544 - 30
    # p-value formula (1 + #{null >= obs}) / 101
    null = np.full(100, 1.0)
    assert np.isclose(fc.g4_p_value(5.0, null), 1.0 / 101.0)
    assert fc.gate_g4(1.0 / 101.0) is True
    n4 = null.copy(); n4[:4] = 2.0
    p4 = fc.g4_p_value(2.0, n4)  # 4 fakes >= 2.0 -> 5/101
    assert np.isclose(p4, 5.0 / 101.0)
    assert fc.gate_g4(p4) is True
    n5 = null.copy(); n5[:5] = 2.0
    p5 = fc.g4_p_value(2.0, n5)  # 5 fakes -> 6/101
    assert np.isclose(p5, 6.0 / 101.0)
    assert fc.gate_g4(p5) is False
    assert fc.gate_g4(0.05) is True
    assert fc.gate_g4(0.0500001) is False
    assert fc.gate_g4(float("nan")) is False
    with pytest.raises(fc.IncompleteShiftsError):
        fc.g4_p_value(5.0, null[:99])
    # roll_hourly by 24*k rows; NaNs roll with columns
    df = pd.DataFrame({"x": np.arange(100.0), "y": np.r_[np.nan, np.ones(99)]})
    rolled = fc.roll_hourly(df, 1)
    assert np.allclose(rolled["x"].to_numpy(), np.roll(df["x"].to_numpy(), 24))
    assert np.array_equal(np.isnan(rolled["y"].to_numpy()),
                          np.isnan(np.roll(df["y"].to_numpy(), 24)))


def test_annual_after_removing_5_episodes_hand():
    # 7 episodes of 4 decisions each
    q = np.repeat([1.0, -1.0, 1.0, -1.0, 1.0, -1.0, 1.0], 4)
    x = np.repeat([1.0, -2.0, 3.0, -4.0, 5.0, -6.0, 7.0], 4)
    after = fc.ev.remove_episodes(x, q, n_best=5, n_worst=0)
    # best 5 episodes: +7 (28), +5 (20), +3 (12), +1 (4), -2 (-8? total -8 is
    # 5th best over totals 4, -8, 12, -16, 20, -24, 28)
    keep = np.repeat([False, False, False, True, False, True, False], 4)
    assert np.allclose(after, np.where(keep, x, 0.0))
    assert np.isclose(fc.annual_after_removing_5(x, q),
                      fc.ev.stats(after)[0])


# --------------------------------------------------------------- order
def test_enforced_order_and_reproduction_tolerance(tmp_path):
    # reproduction tolerance boundaries
    obs = {"annual": 19.32, "sharpe": 1.316, "drawdown": 26.29}
    assert fc.check_reproduction_metrics(obs, obs, tol=0.01) is True
    edge = dict(obs, annual=19.32 + 0.009)
    assert fc.check_reproduction_metrics(edge, obs, tol=0.01) is True
    bad = dict(obs, sharpe=1.316 + 0.0100001)
    with pytest.raises(fc.ReproductionError):
        fc.check_reproduction_metrics(bad, obs, tol=0.01)

    sel_path = tmp_path / "selection.json"
    events = []

    def step2(payload):
        events.append("step2")
        assert payload["chosen"] == "D"
        return {"ok": True}

    with pytest.raises(fc.OrderViolation):
        fc.run_after_selection(sel_path, step2, {"chosen": "D"})
    assert events == []
    # untimed selection file refused
    sel_path.write_text(json.dumps({"chosen": "D"}), encoding="utf-8")
    with pytest.raises(fc.OrderViolation):
        fc.run_after_selection(sel_path, step2, {"chosen": "D"})
    assert events == []
    # valid timestamped selection written atomically then step2 runs
    written = fc.write_selection(sel_path, {"chosen": "D", "eligible": {}},
                                 timestamp="2026-12-26T02:00:00Z")
    assert written["timestamp"] == "2026-12-26T02:00:00Z"
    payload = fc.load_selection_checked(sel_path)
    assert payload["chosen"] == "D"
    out = fc.run_after_selection(sel_path, step2, payload)
    assert out == {"ok": True} and events == ["step2"]
    # bad json refused
    bad_path = tmp_path / "bad.json"
    bad_path.write_text("{not json", encoding="utf-8")
    with pytest.raises(fc.OrderViolation):
        fc.load_selection_checked(bad_path)


# --------------------------------------------------------------- brute force
def test_efficient_against_brute_force_random_rows():
    # B: independent naive scan of naked levels for random rows
    nday = 8
    n = nday * 24
    t = _t(n)
    rng = np.random.default_rng(77)
    pc = 100 + rng.normal(0, 2.0, n)
    hi = pc + rng.uniform(0.1, 2.0, n)
    lo = pc - rng.uniform(0.1, 2.0, n)
    d = np.full(n, 3.0)
    lev = np.full((nday, 5), np.nan)
    lev[:, 2] = 100 + rng.normal(0, 2.0, nday)
    monthly = {(2019, 12): (95.0, 105.0, 100.0)}
    raw = fc.family_b_raw(t, pc, hi, lo, d, lev, monthly, lookback_days=5)
    for i in [60, 100, 150, 190]:
        D = i // 24
        levels = []
        for Dp in range(max(0, D - 5), D):
            v = lev[Dp, 2]
            if not np.isfinite(v):
                continue
            touched = False
            for j in range(24 * (Dp + 1), i + 1):
                if lo[j] <= v <= hi[j]:
                    touched = True
                    break
            if not touched:
                levels.append(v)
        above = [v for v in levels if v > pc[i]]
        below = [v for v in levels if v < pc[i]]
        exp_above = np.clip((min(above) - pc[i]) / d[i], -8, 8) if above else np.nan
        exp_below = np.clip((pc[i] - max(below)) / d[i], -8, 8) if below else np.nan
        cnt = (sum(1 for v in levels if 0 < v - pc[i] <= 5 * d[i])
               - sum(1 for v in levels if 0 < pc[i] - v <= 5 * d[i]))
        assert _same(np.array([raw["B_near_above"].iloc[i]]),
                     np.array([exp_above]))
        assert _same(np.array([raw["B_near_below"].iloc[i]]),
                     np.array([exp_below]))
        assert raw["B_count5d_raw"].iloc[i] == float(cnt)
    # C: independent naive count for random rows
    hi2 = np.full(n, 95.0)
    lo2 = np.full(n, 95.0)
    pc2 = np.full(n, 95.0)
    hi2[50] = 105.0; pc2[50] = 96.0
    lo2[51] = 80.0; pc2[51] = 94.0
    hi2[100] = 105.0; pc2[100] = 98.0
    rawc = fc.family_c_raw(t, pc2, hi2, lo2, windows=(24, 72, 168))
    pdh, pdl, pwh, pwl = fc.previous_day_week_levels(t, hi2, lo2)
    for i in [50, 51, 52, 100, 150]:
        for w in (24, 72, 168):
            if i < w - 1:
                assert np.isnan(rawc[f"C_day_{w}"].iloc[i])
                assert np.isnan(rawc[f"C_week_{w}"].iloc[i])
                continue
            s = 0.0
            for j in range(i - w + 1, i + 1):
                if hi2[j] > pdh[j] and pc2[j] < pdh[j]:
                    s += 1
                if lo2[j] < pdl[j] and pc2[j] > pdl[j]:
                    s -= 1
            assert rawc[f"C_day_{w}"].iloc[i] == s
            sw = 0.0
            for j in range(i - w + 1, i + 1):
                if hi2[j] > pwh[j] and pc2[j] < pwh[j]:
                    sw += 1
                if lo2[j] < pwl[j] and pc2[j] > pwl[j]:
                    sw -= 1
            assert rawc[f"C_week_{w}"].iloc[i] == sw
    # E: independent naive recomputation of stacks from raw rows
    rows = [(0, 100, 5.0, 0.0), (0, 110, 9.0, 2.0), (0, 120, 12.0, 3.0),
            (0, 130, 1.0, 10.0)]
    hb = {}
    for h, b, bu, se in rows:
        hb.setdefault(h, {})[b] = (bu, se)
    buckets = sorted(hb[0])
    buy = {b: hb[0][b][0] for b in buckets}
    sell = {b: hb[0][b][1] for b in buckets}

    def runs(flags):
        best = 0
        cur = 0
        prev_b = None
        for b, f in flags:
            if f and prev_b is not None and b == prev_b + 10:
                cur += 1
            elif f:
                cur = 1
            else:
                cur = 0
            prev_b = b
            if cur >= 3:
                best = max(best, 1)
        return best
    buy_flags = [(b, buy.get(b, 0) > 0 and buy.get(b, 0) >= 3 * sell.get(b - 10, 0))
                 for b in buckets]
    sell_flags = [(b, sell.get(b, 0) > 0 and sell.get(b, 0) >= 3 * buy.get(b + 10, 0))
                  for b in buckets]
    naive = runs(buy_flags) - runs(sell_flags)
    st = fc.hourly_footprint_stats(_t(1), np.array([0] * 4),
                                   np.array([100, 110, 120, 130]),
                                   np.array([5.0, 9.0, 12.0, 1.0]),
                                   np.array([0.0, 2.0, 3.0, 10.0]),
                                   np.array([140.0]), np.array([100.0]))
    assert st["stacks"].iloc[0] == float(naive)
