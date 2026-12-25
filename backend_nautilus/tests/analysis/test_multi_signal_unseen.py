"""Synthetic tests for the V9 unseen-BTC study primitives.

Runnable with the Nautilus test venv and no LightGBM/scikit-learn installed:
    D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B -m pytest -p no:cacheprovider \
        backend_nautilus/tests/analysis/test_multi_signal_unseen.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[3]
UNSEEN = ROOT / "scripts" / "research" / "btc_multi_signal" / "unseen"
for p in (
    str(UNSEEN),
    str(UNSEEN.parent / "stress"),
    str(UNSEEN.parent / "drought"),
    str(UNSEEN.parent / "improve"),
    str(UNSEEN.parent / "response"),
):
    if p not in sys.path:
        sys.path.insert(0, p)

import unseen_core as uc  # noqa: E402
import pipeline as pl  # noqa: E402


# ------------------------------------------------------------------ spot parsing
def test_spot_csv_extra_best_match_column_with_and_without_header():
    rows = [
        "101,10000.50,0.20,1,1,1700000000123,false,true",
        "102,10009.99,0.30,2,2,1700000010999,true,false",
    ]
    header = "agg_trade_id,price,quantity,first_trade_id,last_trade_id,transact_time,is_buyer_maker,is_best_match"
    for text in ("\n".join(rows) + "\n", header + "\n" + "\n".join(rows) + "\n"):
        df = uc.parse_agg_csv_bytes(text.encode(), market="spot")
        assert list(df.columns) == ["id", "price", "qty", "ts", "maker"]
        assert df["price"].tolist() == [10000.50, 10009.99]
        assert df["qty"].tolist() == [0.20, 0.30]
        assert df["ts"].tolist() == [1700000000123, 1700000010999]
        assert df["maker"].tolist() == [False, True]


def test_perpetual_csv_has_no_best_match_column():
    text = "1,10000.0,0.1,1,1,1700000000000,false\n2,10001.0,0.2,2,2,1700000060000,true\n"
    df = uc.parse_agg_csv_bytes(text.encode(), market="perp")
    assert df["ts"].tolist() == [1700000000000, 1700000060000]
    assert df["maker"].tolist() == [False, True]
    with pytest.raises(ValueError):
        uc.parse_agg_csv_bytes(
            (text.strip() + ",true\n").encode(), market="perp")


# ------------------------------------------------------- minute/bucket/size aggregation
def test_aggregate_minute_bucket_and_size_tiers():
    # minute 0: buy 0.1 @ 10005 -> bucket 10000, notional 1000.5 -> tier0
    # minute 0: sell 0.2 @ 10019 -> bucket 10010, notional 2003.8 -> tier0
    # minute 1: buy 2.0 @ 6000 -> bucket 6000, notional 12000 -> tier1
    # minute 1: sell 2.0 @ 60000 -> bucket 60000, notional 120000 -> tier2
    # minute 2: buy 30.0 @ 40000 -> bucket 40000, notional 1,200,000 -> tier3
    ts = np.array([60_000, 60_000, 120_000, 120_000, 180_000], dtype=np.int64)
    price = np.array([10005.0, 10019.0, 6000.0, 60000.0, 40000.0])
    qty = np.array([0.1, 0.2, 2.0, 2.0, 30.0])
    maker = np.array([False, True, False, True, False])

    fp = uc.aggregate_minute_bucket(ts, price, qty, maker)
    assert list(fp.columns) == ["minute_ms", "bucket", "buy", "sell", "n"]
    assert fp["minute_ms"].tolist() == [60_000, 60_000, 120_000, 120_000, 180_000]
    assert fp["bucket"].tolist() == [10000, 10010, 6000, 60000, 40000]
    assert np.allclose(fp["buy"].to_numpy(), [0.1, 0.0, 2.0, 0.0, 30.0])
    assert np.allclose(fp["sell"].to_numpy(), [0.0, 0.2, 0.0, 2.0, 0.0])
    assert fp["n"].tolist() == [1, 1, 1, 1, 1]

    # Two trades in same minute+bucket must sum; count accumulates.
    fp2 = uc.aggregate_minute_bucket(
        np.array([60_000, 60_000]), np.array([50000.0, 50008.0]),
        np.array([0.1, 0.2]), np.array([False, False]))
    assert len(fp2) == 1
    assert fp2.iloc[0]["bucket"] == 50000
    assert fp2.iloc[0]["buy"] == pytest.approx(0.3)
    assert fp2.iloc[0]["n"] == 2

    sz = uc.aggregate_size_tiers(ts, price, qty, maker)
    assert "q_buy_t0" in sz.columns and "q_sell_t3" in sz.columns
    assert [c for c in sz.columns if c != "minute_ms"] == uc.size_tier_columns()
    r0 = sz[sz.minute_ms == 60_000].iloc[0]
    assert r0["q_buy_t0"] == pytest.approx(0.1)
    assert r0["q_sell_t0"] == pytest.approx(0.2)
    r1 = sz[sz.minute_ms == 120_000].iloc[0]
    assert r1["q_buy_t1"] == pytest.approx(2.0)   # 12000 in [1e4,1e5)
    assert r1["q_sell_t2"] == pytest.approx(2.0)  # 120000 in [1e5,1e6)
    r2 = sz[sz.minute_ms == 180_000].iloc[0]
    assert r2["q_buy_t3"] == pytest.approx(30.0)  # >=1e6
    assert r2["n_buy_t3"] == 1


# ------------------------------------------------------------------ hourly builder
def _synthetic_day(day_index, base_price=100.0):
    t0 = np.datetime64("2020-01-01", "ms").astype("datetime64[ms]").astype(np.int64)
    day_ms = t0 + day_index * 86400_000
    minute_ms = day_ms + np.arange(60) * 60_000
    # first hour only for compactness; builder fills full day
    ot = minute_ms
    klines = pd.DataFrame({
        "open_time": ot,
        "open": base_price + np.arange(60) * 0.1,
        "high": base_price + np.arange(60) * 0.1 + 1.0,
        "low": base_price + np.arange(60) * 0.1 - 1.0,
        "close": base_price + np.arange(60) * 0.1 + 0.05,
    })
    # 3 trade buckets in hour 0
    fp = pd.DataFrame({
        "minute_ms": [day_ms, day_ms + 60_000, day_ms + 120_000],
        "bucket": [100, 110, 120],
        "buy": [1.0, 2.0, 3.0],
        "sell": [4.0, 5.0, 6.0],
    })
    # power-of-two tier columns minimal zeros
    sz = pd.DataFrame({c: [0.0] for c in uc.size_tier_columns()})
    sz["minute_ms"] = [day_ms]
    sz["q_buy_t0"] = [1.0]
    sz["q_sell_t1"] = [2.5]
    sz["n_buy_t0"] = [2]
    sz["n_sell_t1"] = [1]
    return klines, fp, sz


def test_hourly_builder_from_synthetic_day():
    dates = [pd.Timestamp("2020-01-01").date(), pd.Timestamp("2020-01-02").date()]
    recs = {}
    for i, d in enumerate(dates):
        recs[d] = _synthetic_day(i, base_price=100.0 + 10 * i)
    out = uc.build_hourly(dates, recs)
    assert set(out) == {"pc", "hi", "lo", "T", "ext", "lev", "wk", "F", "M", "o5"}
    assert out["pc"].shape == (2 * 24,)
    assert out["T"].shape == (48, 8)
    assert out["ext"].shape == (48, 4)
    assert out["lev"].shape == (2, 5)
    assert out["wk"].shape == (2, 3)
    # hour 0 close = close of minute 59
    assert out["pc"][0] == pytest.approx(100.0 + 59 * 0.1 + 0.05)
    # hour 0 high/low from 60 minutes
    assert out["hi"][0] == pytest.approx(100.0 + 59 * 0.1 + 1.0)
    assert out["lo"][0] == pytest.approx(100.0 - 1.0)
    # o5 = open at minute 5 of the hour
    assert out["o5"][0] == pytest.approx(100.0 + 5 * 0.1)
    # missing hours are carried exactly as data.py: close forward-filled, high/low NaN
    assert out["pc"][1] == pytest.approx(out["pc"][0])
    assert np.isnan(out["hi"][1]) and np.isnan(out["lo"][1])
    # T tier sums in hour 0; day 1 has its own hour 0 (index 24)
    assert out["T"][0, 0] == pytest.approx(1.0)  # buy t0
    assert out["T"][0, 5] == pytest.approx(2.5)  # sell t1 -> index 4+1
    assert out["T"][24, 0] == pytest.approx(1.0)
    # ext: hour 0 extremes are bucket 100..120; w=(120-100)*.2=4 -> A: bucket<=104 => bucket 100; B: >=116 => bucket 120
    assert out["ext"][0, 0] == pytest.approx(1.0)  # low buy
    assert out["ext"][0, 1] == pytest.approx(4.0)  # low sell
    assert out["ext"][0, 2] == pytest.approx(3.0)  # high buy
    assert out["ext"][0, 3] == pytest.approx(6.0)  # high sell
    # daily value area: buckets 100(buy+sell=5),110(7),120(9); total=21, 70%=14.7
    # max=POC bucket120 (x=y=2,s=9); neighbors d=7,u=-1 -> x=1 s=16 done
    # VAL=100+1*10=110, VAH=100+2*10+10=130, VPOC=100+2*10+5=125
    assert out["lev"][0, 0] == pytest.approx(110.0)
    assert out["lev"][0, 1] == pytest.approx(130.0)
    assert out["lev"][0, 2] == pytest.approx(125.0)
    assert out["lev"][0, 3] == pytest.approx(100.0)
    assert out["lev"][0, 4] == pytest.approx(130.0)
    # funding zero, positioning NaN (absent for spot)
    assert np.all(out["F"] == 0.0)
    assert np.all(np.isnan(out["M"]))


# ------------------------------------------------------------------ features/targets
def _synthetic_series(n=1700):
    rng = np.random.default_rng(7)
    t = pd.date_range("2017-08-17 01:00", periods=n, freq="h")
    ret = rng.normal(0, 0.002, n)
    pc = 100.0 * np.exp(np.cumsum(ret))
    hi = pc * (1 + np.abs(rng.normal(0, 0.001, n)))
    lo = pc * (1 - np.abs(rng.normal(0, 0.001, n)))
    T = rng.uniform(1.0, 4.0, size=(n, 8))
    T[:1200, 7] = 0.0  # constant $1M tier early: must stay missing, not zero-filled
    ext = rng.uniform(0.0, 2.0, size=(n, 4))
    nd = (n + 23) // 24
    lev = np.tile(np.array([100.0, 102.0, 101.0, 99.0, 103.0]), (nd, 1))
    wk = np.tile(np.array([98.0, 104.0, 101.0]), (nd, 1))
    return t, pc, hi, lo, T, ext, lev, wk


def test_flow_features_columns_causality_and_constant_tier_missing():
    t, pc, hi, lo, T, ext, lev, wk = _synthetic_series()
    base = uc.build_flow_features(t, pc, hi, lo, T, ext, lev, wk)
    assert base.shape[1] == 88
    assert base.index.equals(t)
    # constant tier-3 flow must give missing, not a fabricated value
    assert base["d_1m24"].isna().sum() > 0 or base["d_1m168"].isna().sum() > 0
    # causality: replace inputs after cutoff with garbage, earlier rows identical
    cutoff = 1400
    pc2 = pc.copy(); hi2 = hi.copy(); lo2 = lo.copy()
    T2 = T.copy(); ext2 = ext.copy(); lev2 = lev.copy(); wk2 = wk.copy()
    pc2[cutoff:] *= 3.0; hi2[cutoff:] *= 4.0; lo2[cutoff:] *= 0.1
    T2[cutoff:] = 99999.0; ext2[cutoff:] = 7777.0
    lev2[(cutoff // 24):] = -123.0; wk2[(cutoff // 24):] = -456.0
    base2 = uc.build_flow_features(t, pc2, hi2, lo2, T2, ext2, lev2, wk2)
    a = base.iloc[:cutoff].to_numpy()
    b = base2.iloc[:cutoff].to_numpy()
    assert np.array_equal(np.isnan(a), np.isnan(b))
    assert np.allclose(a[~np.isnan(a)], b[~np.isnan(b)], atol=0.0, rtol=0.0)


def test_targets_do_not_cross_series_end_and_f2_causal():
    t, pc, hi, lo, T, ext, lev, wk = _synthetic_series(1700)
    vol = pd.Series(np.log(pc), index=t).diff().rolling(720, min_periods=600).std()
    o5 = pd.Series(pc * 0.999, index=t)
    Y = uc.build_targets(o5, vol)
    for h in (8, 24, 72):
        y = Y[h].to_numpy()
        # exit index i+1+h must be inside series: last h+1 rows must be NaN
        assert np.all(np.isnan(y[-h - 1:]))
        assert np.isfinite(y[:-h - 1]).any()
    # F2 wrapper: causality with future corrupted
    base = uc.build_flow_features(t, pc, hi, lo, T, ext, lev, wk)
    f2 = uc.build_f2_features(t, pc, T, base)
    assert list(f2.columns) == list(uc.F2_COLUMNS) and f2.shape[1] == 12
    cutoff = 1500
    pc2 = pc.copy(); T2 = T.copy()
    pc2[cutoff:] *= 5.0; T2[cutoff:] *= 7.0
    base2 = uc.build_flow_features(t, pc2, hi, lo, T2, ext, lev, wk)
    f22 = uc.build_f2_features(t, pc2, T2, base2)
    a = f2.iloc[:cutoff].to_numpy()
    b = f22.iloc[:cutoff].to_numpy()
    assert np.array_equal(np.isnan(a), np.isnan(b))
    assert np.allclose(a[~np.isnan(a)], b[~np.isnan(b)], atol=0.0, rtol=0.0)


# ------------------------------------------------------------------ separate-period shifts
def test_separate_period_shifts_do_not_wrap_or_cross_periods():
    # 10 days = 240 hourly rows; train segment days 0..3 (96 rows), exam days 6..8 (72 rows)
    n = 240
    idx = np.arange(n, dtype=float)
    df = pd.DataFrame({"F2_a": idx, "F2_b": idx + 1000.0})
    train_mask = np.zeros(n, dtype=bool); train_mask[:96] = True
    exam_mask = np.zeros(n, dtype=bool); exam_mask[144:216] = True
    out = uc.roll_f2_within_periods(df, train_mask, exam_mask, 1, 2)
    # rows outside segments untouched
    assert np.array_equal(out["F2_b"].to_numpy()[96:144], df["F2_b"].to_numpy()[96:144])
    assert np.array_equal(out["F2_b"].to_numpy()[216:], df["F2_b"].to_numpy()[216:])
    # roll by 24 rows within train: np.roll(arr,24) moves row 0 -> row 24
    exp_train = np.roll(df["F2_b"].to_numpy()[:96], 24)
    assert np.array_equal(out["F2_b"].to_numpy()[:96], exp_train)
    # train row 0 gets old train row 72 (no wrap from exam/outside)
    assert out["F2_b"].iloc[0] == pytest.approx(1000.0 + 72.0)
    # exam roll by 48 rows within exam block [144:216]
    exp_exam = np.roll(df["F2_b"].to_numpy()[144:216], 48)
    assert np.array_equal(out["F2_b"].to_numpy()[144:216], exp_exam)
    assert out["F2_b"].iloc[144] == pytest.approx(1000.0 + 168.0)
    # plan: deterministic and legal >=30 days, within each period range
    kt, ke = uc.sample_period_shifts(1461, 867, n_draws=200, min_days=30, seed=20261225)
    assert len(kt) == len(ke) == 200
    assert kt.min() >= 30 and kt.max() <= 1431
    assert ke.min() >= 30 and ke.max() <= 837
    kt2, ke2 = uc.sample_period_shifts(1461, 867, n_draws=200, min_days=30, seed=20261225)
    assert np.array_equal(kt, kt2) and np.array_equal(ke, ke2)


# ------------------------------------------------------------------ gates/verdicts
def test_exam1_gates_and_verdict_boundaries():
    assert uc.gate_m1(0.01, 0.5) is True
    assert uc.gate_m1(0.0, 1.0) is False
    assert uc.gate_m1(0.01, 0.499999) is False
    assert uc.gate_m2(0.10) is True
    assert uc.gate_m2(0.1000001) is False
    assert uc.gate_m3(1e-9, 1e-9) is True
    assert uc.gate_m3(0.0, 0.5) is False
    assert uc.gate_m3(-0.1, 0.5) is False
    assert uc.verdict_exam1(3) == "GENERALIZES"
    assert uc.verdict_exam1(2) == "PARTLY"
    assert uc.verdict_exam1(1) == "FAILS"
    assert uc.verdict_exam1(0) == "FAILS"


def test_exam2_gates_and_verdict_boundaries():
    assert uc.gate_f1(1.5000001, 1.5) is True
    assert uc.gate_f1(1.5, 1.5) is False
    assert uc.gate_f2(0.05) is True
    assert uc.gate_f2(0.0500001) is False
    assert uc.gate_f3(10.0, 10.0) is True
    assert uc.gate_f3(10.0000001, 10.0) is False
    assert uc.gate_f4(1e-9) is True
    assert uc.gate_f4(0.0) is False
    assert uc.verdict_exam2(True, True, True, True) == "CONFIRMED"
    assert uc.verdict_exam2(True, True, True, False) == "MIXED"
    assert uc.verdict_exam2(True, True, False, False) == "MIXED"
    assert uc.verdict_exam2(True, False, True, True) == "NOT CONFIRMED"
    assert uc.verdict_exam2(False, True, True, True) == "NOT CONFIRMED"
    assert uc.verdict_exam2(False, False, True, True) == "NOT CONFIRMED"


def test_p_value_requires_all_fakes_and_logging_guard():
    with pytest.raises(uc.IncompleteShiftsError):
        uc.p_value_complete(1.0, [0.1, 0.2, 0.3], expected=4)
    p = uc.p_value_complete(1.0, [0.1, 0.2, 0.3, 0.0], expected=4)
    assert p == pytest.approx((1 + 0) / 5)
    with pytest.raises(uc.EarlyPValueError):
        uc.assert_no_early_p_value(completed=3, expected=4, payload={"p_value": 0.1})
    uc.assert_no_early_p_value(completed=4, expected=4, payload={"p_value": 0.1})
    with pytest.raises(ValueError):
        uc.p_value_complete(float("nan"), [0.1] * 4, expected=4)
    with pytest.raises(ValueError):
        uc.p_value_complete(1.0, [0.1, float("nan"), 0.2, 0.3], expected=4)


def test_enforced_order_exam2_blocked_until_exam1_written(tmp_path):
    p = tmp_path / "exam1.json"
    called = {"n": 0}

    def fn():
        called["n"] += 1
        return "ok"

    with pytest.raises(uc.OrderViolation):
        uc.run_exam2_after_exam1(p, fn)
    assert called["n"] == 0

    # incomplete file is rejected
    p.write_text(json.dumps({"complete": False, "timestamp": "x"}), encoding="utf-8")
    with pytest.raises(uc.OrderViolation):
        uc.run_exam2_after_exam1(p, fn)
    assert called["n"] == 0

    # complete file without timestamp is rejected
    p.write_text(json.dumps({"complete": True, "M1": True}), encoding="utf-8")
    with pytest.raises(uc.OrderViolation):
        uc.run_exam2_after_exam1(p, fn)
    assert called["n"] == 0

    uc.write_exam1_complete(p, {"M1": True, "M2": True, "M3": True,
                                "verdict": "GENERALIZES"})
    assert uc.run_exam2_after_exam1(p, fn) == "ok"
    assert called["n"] == 1


def test_position_is_causal_end_to_end_and_outage_fills_are_the_next_open():
    rng = np.random.default_rng(3)
    n = 6000
    t = pd.date_range("2017-08-17 01:00", periods=n, freq="h")
    ret = rng.normal(0.0, 0.001, n)
    pc = 100.0 * np.exp(np.cumsum(ret))
    o5 = pc.copy()
    F = np.zeros(n)
    z = {"pc": pc, "o5": o5, "F": F}
    noise = rng.normal(0.0, 1.0, n)
    sig = pd.Series(noise, index=t).rolling(24).mean().to_numpy()
    idx, i1 = pl.decision_indices(t, "2018-02-01", "2018-04-15")
    res1 = pl.evaluate_signal(sig, z, t, idx, i1, av_full=pl.vol_scale(z))
    mid = len(idx) // 2
    cut = int(idx[mid])
    pc2 = pc.copy()
    o5_2 = o5.copy()
    sig2 = sig.copy()
    pc2[cut + 1:] *= 5.0
    o5_2[cut + 1:] *= 5.0
    sig2[cut + 1:] *= 5.0
    z2 = {"pc": pc2, "o5": o5_2, "F": F}
    res2 = pl.evaluate_signal(sig2, z2, t, idx, i1, av_full=pl.vol_scale(z2))
    assert np.array_equal(res1["position"][:mid + 1], res2["position"][:mid + 1])
    assert not np.array_equal(res1["position"][mid + 1:], res2["position"][mid + 1:])

    day = pd.Timestamp("2018-02-08").date()
    t0 = int(pd.Timestamp("2018-02-08").value // 1_000_000)
    minutes = np.r_[np.arange(0, 60), np.arange(180, 1440)]
    prices = np.where(minutes < 60, 100.0, 200.0)
    klines = pd.DataFrame({
        "open_time": t0 + minutes.astype(np.int64) * 60000,
        "open": prices, "high": prices, "low": prices, "close": prices,
    })
    out = uc.build_hourly([day], {day: (klines, None, None)})
    assert out["o5"][:4].tolist() == [100.0, 200.0, 200.0, 200.0]
    assert out["pc"][:4].tolist() == [100.0, 100.0, 100.0, 200.0]
