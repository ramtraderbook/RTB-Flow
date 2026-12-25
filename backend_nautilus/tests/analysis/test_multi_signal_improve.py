"""Synthetic, pure numpy/pandas tests for the V7 reasoned-information study.

No real data, LightGBM or scikit-learn is needed. Hand-computed expected values are
for the exact formulas declared in scripts/research/btc_multi_signal/improve/DECISIONS.md.
"""

from pathlib import Path
import json
import sys

import numpy as np
import pandas as pd
import pytest

_ROOT = Path(__file__).resolve().parents[3]
_IMP_DIR = _ROOT / "scripts" / "research" / "btc_multi_signal" / "improve"
if str(_IMP_DIR) not in sys.path:
    sys.path.insert(0, str(_IMP_DIR))

import improve_core as ic  # noqa: E402


def _t(n):
    return pd.date_range("2020-01-01", periods=n, freq="h") + pd.Timedelta(hours=1)


def _ts(ms):
    return pd.to_datetime(ms, unit="ms", utc=True)


def test_kline_alignment_is_by_close_and_ignores_future_rows():
    t = pd.DatetimeIndex(
        [_ts(x) for x in [
            1577836800000 + 0,              # 2020-01-01 00:00 open -> row 0 close 01:00
            1577840400000 + 0,              # 2020-01-01 01:00 open -> row 1 close 02:00
            1577844000000 + 0,              # 2020-01-01 02:00 open -> row 2 close 03:00
        ]]
    ) + pd.Timedelta(hours=1)
    df = pd.DataFrame(
        {
            "open_time": [1577836800000, 1577840400000,
                          1577844000000, 1577847600000],  # last beyond t end
            "close": [10.0, 11.0, 12.0, 999.0],
            "volume": [1.0, 2.0, 3.0, 4.0],
        }
    )
    out = ic.align_klines_to_decision(t, df)
    assert len(out) == 3
    assert out["close"].tolist() == [10.0, 11.0, 12.0]
    assert (out.index == t).all()
    # A missing kline hour stays NaN and is never carried forward.
    df2 = df.iloc[[0, 2]]
    out2 = ic.align_klines_to_decision(t, df2)
    assert out2["close"].tolist()[0] == 10.0
    assert np.isnan(out2["close"].iloc[1])
    assert out2["close"].iloc[2] == 12.0
    # Naive (timezone-less) decision index, as in pred_v3.parquet, must align too.
    t_naive = pd.DatetimeIndex(["2020-01-01 01:00", "2020-01-01 02:00",
                                "2020-01-01 03:00"])
    out_naive = ic.align_klines_to_decision(t_naive, df)
    assert out_naive["close"].tolist() == [10.0, 11.0, 12.0]


def test_f1_hand_computed_features_use_hour_close_and_two_point_z():
    n = 180
    t = _t(n)
    T = np.zeros((n, 8), dtype=float)
    # Base hours: perp buy 6 (tier 0), sell 4 (tier 4) -> raw delta ratio 0.2.
    T[:, 0] = 6.0
    T[:, 4] = 4.0
    # Last hour: perp buy 8, sell 2 -> raw ratio jumps.
    T[-1, 0] = 8.0
    T[-1, 4] = 2.0
    spot = pd.DataFrame(
        {"volume": np.full(n, 10.0), "taker_buy_volume": np.full(n, 7.0)}, index=t
    )
    # Last hour spot buy 16, sell 4 -> volume 20, delta ratio jumps too.
    spot.loc[t[-1], "volume"] = 20.0
    spot.loc[t[-1], "taker_buy_volume"] = 16.0
    prem = pd.DataFrame({"close": np.full(n, 0.0001)}, index=t)
    prem.loc[t[-1], "close"] = 0.0005

    F = ic.build_f1(t, T, spot, prem, W=2, min_periods=2)
    assert F.shape[1] == 14 and list(F.columns) == ic.F1_COLUMNS
    # With W=2, min_periods=2 and last raw > previous raw, Z = +1/sqrt(2).
    z = 1.0 / np.sqrt(2.0)
    assert np.isclose(F["F1_spot_delta_4"].iloc[-1], z, atol=1e-9)
    assert np.isclose(F["F1_perp_minus_spot_4"].iloc[-1], z, atol=1e-9)
    assert np.isclose(F["F1_spot_share_24"].iloc[-1], z, atol=1e-9)
    assert np.isclose(F["F1_premium_mean_4"].iloc[-1], z, atol=1e-9)
    assert np.isclose(F["F1_premium_change24"].iloc[-1], z, atol=1e-9)
    # Raw hand values before Z, exposed by the core helper:
    raw = ic.f1_raw(t, T, spot, prem)
    assert np.isclose(raw["F1_spot_delta_4"].iloc[-1], 24.0 / 50.0)
    assert np.isclose(raw["F1_perp_minus_spot_4"].iloc[-1] + raw["F1_spot_delta_4"].iloc[-1],
                      12.0 / 40.0)
    assert np.isclose(raw["F1_perp_minus_spot_4"].iloc[-1], 12.0 / 40.0 - 24.0 / 50.0)
    assert np.isclose(raw["F1_spot_share_24"].iloc[-1], 250.0 / 490.0)
    assert np.isclose(raw["F1_premium_mean_4"].iloc[-1],
                      (3 * 0.0001 + 0.0005) / 4.0)


def test_f2_hand_computed_slopes_and_products():
    n = 800
    t = _t(n)
    # Hourly delta1 alternates +1/-1; last row has +1 (n even -> index 799 odd?
    # Build explicit alternating with last row +1).
    d = np.where(np.arange(n) % 2 == 0, -1.0, 1.0)
    d[-1] = 1.0
    T = np.zeros((n, 8), dtype=float)
    for i in range(n):
        if d[i] > 0:
            T[i, 0] = 2.0
        else:
            T[i, 4] = 2.0
    # log return r1[i] = log(pc[i]/pc[i-1]) = 2 * d[i], except last + 1.
    r1 = 2.0 * d
    r1[-1] += 1.0
    pc = 100.0 * np.exp(np.r_[0.0, np.cumsum(r1[1:])])
    pc = np.r_[100.0, pc[1:]]  # pc[0] base; r1[i]=log(pc[i]/pc[i-1]) for i>=1
    # r1[0] is unused (diff).
    base = pd.DataFrame(
        {c: np.ones(n) for c in
         ["d_all24", "d_all72", "d_all168", "d_big24", "d_big72", "absorb72"]},
        index=t,
    )
    base["d_all24"] = 1.5
    F = ic.build_f2(t, pc, T, base, W=2, min_periods=2)
    assert F.shape[1] == 12 and list(F.columns) == ic.F2_COLUMNS
    # Hand-computed raw slopes: window has equal +1/-1 -> mean d=0, var=1;
    # base r=2d -> slope 2; last r + 1 adds c*d_last / w = 1/w to the slope.
    raw = ic.f2_raw(t, pc, T, base)
    assert np.isclose(raw["F2_slope168"].iloc[-1], 2.0 + 1.0 / 168.0)
    assert np.isclose(raw["F2_slope720"].iloc[-1], 2.0 + 1.0 / 720.0)
    assert np.isclose(raw["F2_slope168"].iloc[-2], 2.0)
    # Both slopes increased vs previous row, so two-point Z = +1/sqrt(2).
    z = 1.0 / np.sqrt(2.0)
    assert np.isclose(F["F2_slope168"].iloc[-1], z, atol=1e-9)
    assert np.isclose(F["F2_slope720"].iloc[-1], z, atol=1e-9)
    # Product of Z(slope168) with frozen d_all24 = z * 1.5.
    assert np.isclose(F["F2_slope168_x_d_all24"].iloc[-1], z * 1.5, atol=1e-9)
    # In this synthetic series delta24 is identically 0 (24h cancels), so AGREE is
    # undefined and stays NaN (missing stays missing).
    assert F["F2_agree"].isna().all()


def test_f2_agree_is_bounded_and_uses_completed_pairs_only():
    n = 800
    t = _t(n)
    # Slowly changing hourly delta so the 24h raw ratio is not constant.
    T = np.zeros((n, 8), dtype=float)
    for i in range(n):
        if (i // 48) % 2 == 0:
            T[i, 0] = 2.0
        else:
            T[i, 4] = 2.0
    rng = np.random.default_rng(9)
    pc = 100.0 * np.exp(np.cumsum(rng.normal(0, 0.002, n)))
    base = pd.DataFrame(
        {c: np.zeros(n) for c in
         ["d_all24", "d_all72", "d_all168", "d_big24", "d_big72", "absorb72"]},
        index=t,
    )
    F = ic.build_f2(t, pc, T, base)
    agr = F["F2_agree"].to_numpy(dtype=float)
    fin = np.isfinite(agr)
    assert fin.any()
    assert np.all(np.abs(agr[fin]) <= 1.0 + 1e-12)
    # At the first finite row (index 743), only pairs completing at or before that
    # row enter; corrupting prices after that row must not change earlier AGREE.
    k = 743
    pc2 = pc.copy()
    pc2[k + 1:] *= 10.0
    F2 = ic.build_f2(t, pc2, T, base)
    assert np.allclose(F["F2_agree"].iloc[:k + 1].to_numpy(),
                       F2["F2_agree"].iloc[:k + 1].to_numpy(), equal_nan=True)


def test_f3_hand_computed_distances_and_centred_shares():
    n = 200
    t = _t(n)
    pc = np.full(n, 100.1)
    vol = np.full(n, 0.01)
    # Base hours: buckets 100 (mid 105) and 90 (mid 95), buy=1/sell=1 each.
    hours, buckets, buys, sells = [], [], [], []
    for h in range(n):
        for b in (100, 90):
            hours.append(h); buckets.append(b); buys.append(1.0); sells.append(1.0)
    # Last hour extra aggressive buy at bucket 110 (mid 115).
    hours.append(n - 1); buckets.append(110); buys.append(3.0); sells.append(0.0)
    F = ic.build_f3(t, pc, vol, np.array(hours), np.array(buckets),
                    np.array(buys), np.array(sells), W=2, min_periods=2)
    assert F.shape[1] == 15 and list(F.columns) == ic.F3_COLUMNS
    daily_vol = 0.01 * np.sqrt(24.0)
    # Sell average is 100 in all windows; distance = (100.1 - 100)/daily_vol.
    exp_dist_sell = (100.1 - 100.0) / daily_vol
    assert np.isclose(F["F3_dist_sell_24"].iloc[-1], exp_dist_sell, atol=1e-9)
    assert np.isclose(F["F3_dist_sell_168"].iloc[-1], exp_dist_sell, atol=1e-9)
    # Buy average over 168 h = (200*168 + 345) / (2*168 + 3); distance is not clipped.
    avg_buy_168 = (200.0 * 168.0 + 345.0) / (2.0 * 168.0 + 3.0)
    exp_dist_buy_168 = (100.1 - avg_buy_168) / daily_vol
    assert np.isclose(F["F3_dist_buy_168"].iloc[-1], exp_dist_buy_168, atol=1e-9)
    # Buy average over 24 h is far above price -> clipped at -6.
    assert F["F3_dist_buy_24"].iloc[-1] == -6.0
    # Raw shares last vs previous differ; W=2 centring gives half the raw jump.
    raw = ic.f3_raw(t, pc, vol, np.array(hours), np.array(buckets),
                    np.array(buys), np.array(sells))
    assert np.isclose(raw["F3_buy_above_24"].iloc[-1], 27.0 / 51.0)
    assert np.isclose(raw["F3_sell_below_24"].iloc[-1], 0.5)
    assert np.isclose(raw["F3_buy_minus_sell_24"].iloc[-1], 27.0 / 51.0 - 0.5)
    assert np.isclose(F["F3_buy_above_24"].iloc[-1],
                      (27.0 / 51.0 - 0.5) / 2.0, atol=1e-9)
    assert np.isclose(F["F3_buy_minus_sell_24"].iloc[-1],
                      (27.0 / 51.0 - 0.5) / 2.0, atol=1e-9)
    assert np.isclose(F["F3_buy_above_168"].iloc[-1],
                      (171.0 / 339.0 - 0.5) / 2.0, atol=1e-9)
    # sell-below raw is constant 0.5 -> centred exactly 0.
    assert np.isclose(F["F3_sell_below_24"].iloc[-1], 0.0, atol=1e-12)


def test_feature_building_is_causal_under_future_garbage():
    n1 = 200
    t1 = _t(n1)
    rng = np.random.default_rng(1)
    T = np.zeros((n1, 8))
    T[:, 0] = rng.uniform(1, 3, n1)
    T[:, 4] = rng.uniform(1, 3, n1)
    spot = pd.DataFrame({"volume": rng.uniform(5, 15, n1),
                         "taker_buy_volume": rng.uniform(1, 8, n1)}, index=t1)
    prem = pd.DataFrame({"close": rng.normal(0, 0.0005, n1)}, index=t1)
    k = 120
    T2, spot2, prem2 = T.copy(), spot.copy(), prem.copy()
    T2[k + 1:] = -9999.0
    spot2.iloc[k + 1:] = -1e6
    prem2.iloc[k + 1:] = 99.0
    F1a = ic.build_f1(t1, T, spot, prem, W=20, min_periods=5)
    F1b = ic.build_f1(t1, T2, spot2, prem2, W=20, min_periods=5)
    assert np.allclose(F1a.iloc[:k + 1].to_numpy(),
                       F1b.iloc[:k + 1].to_numpy(), equal_nan=True)

    n2 = 800
    t2 = _t(n2)
    pc = 100.0 * np.exp(np.cumsum(rng.normal(0, 0.002, n2)))
    T2b = np.zeros((n2, 8))
    T2b[:, 0] = rng.uniform(1, 3, n2)
    T2b[:, 4] = rng.uniform(1, 3, n2)
    base = pd.DataFrame(
        {c: rng.normal(0, 1, n2) for c in
         ["d_all24", "d_all72", "d_all168", "d_big24", "d_big72", "absorb72"]},
        index=t2,
    )
    pc2, T2c, base2 = pc.copy(), T2b.copy(), base.copy()
    k2 = 760
    pc2[k2 + 1:] *= 50.0
    T2c[k2 + 1:] = 1e6
    base2.iloc[k2 + 1:] = 1e6
    F2a = ic.build_f2(t2, pc, T2b, base, W=20, min_periods=5)
    F2b = ic.build_f2(t2, pc2, T2c, base2, W=20, min_periods=5)
    # For AGREE, corruption after k2 must not alter rows up to k2 (completed pairs
    # use only prices up to k2 at row k2).
    assert np.allclose(F2a.iloc[:k2 + 1].to_numpy(),
                       F2b.iloc[:k2 + 1].to_numpy(), equal_nan=True)

    n3 = 200
    t3 = _t(n3)
    pc3 = np.full(n3, 100.1)
    vol3 = np.full(n3, 0.01)
    hours = np.repeat(np.arange(n3), 2)
    buckets = np.tile(np.array([100, 90]), n3)
    buys = rng.uniform(0.5, 3.0, len(hours))
    sells = rng.uniform(0.5, 3.0, len(hours))
    k3 = 150
    b2 = buys.copy(); s2 = sells.copy()
    b2[hours > k3] = 1e6
    s2[hours > k3] = 1e6
    F3a = ic.build_f3(t3, pc3, vol3, hours, buckets, buys, sells,
                      W=20, min_periods=5)
    F3b = ic.build_f3(t3, pc3, vol3, hours, buckets, b2, s2,
                      W=20, min_periods=5)
    assert np.allclose(F3a.iloc[:k3 + 1].to_numpy(),
                       F3b.iloc[:k3 + 1].to_numpy(), equal_nan=True)
    # Changing the current price only affects its own row and later.
    pc3b = pc3.copy(); pc3b[k3 + 1:] += 10.0
    F3c = ic.build_f3(t3, pc3b, vol3, hours, buckets, buys, sells,
                      W=20, min_periods=5)
    assert np.allclose(F3a.iloc[:k3 + 1].to_numpy(),
                       F3c.iloc[:k3 + 1].to_numpy(), equal_nan=True)


def test_f3_matches_brute_force_on_random_hours():
    rng = np.random.default_rng(5)
    n = 180
    t = _t(n)
    pc = 100.0 + rng.normal(0, 2.0, n).cumsum() * 0.05
    vol = np.full(n, 0.02)
    rows = []
    for h in range(n):
        m = rng.integers(1, 5)
        bks = 80 + 10 * rng.integers(0, 7, size=m)
        for b in bks:
            rows.append((h, int(b), rng.uniform(0.1, 5.0), rng.uniform(0.1, 5.0)))
    arr = np.array(rows)
    F = ic.build_f3(t, pc, vol, arr[:, 0].astype(int), arr[:, 1].astype(int),
                    arr[:, 2], arr[:, 3], W=30, min_periods=10)
    # Brute force on sorted windows at random rows.
    for i in rng.integers(168, n, size=8):
        i = int(i)
        for w in (24, 72, 168):
            sel = (arr[:, 0] <= i) & (arr[:, 0] > i - w)
            a = arr[sel]
            b, s = a[:, 1], a[:, 2:]
            px = b + 5.0
            buy, sell = a[:, 2], a[:, 3]
            tb, ts = buy.sum(), sell.sum()
            avg_b = (px * buy).sum() / tb
            avg_s = (px * sell).sum() / ts
            dv = vol[i] * np.sqrt(24.0)
            db = np.clip((pc[i] - avg_b) / dv, -6, 6)
            ds = np.clip((pc[i] - avg_s) / dv, -6, 6)
            assert np.isclose(F[f"F3_dist_buy_{w}"].iloc[i], db, atol=1e-8)
            assert np.isclose(F[f"F3_dist_sell_{w}"].iloc[i], ds, atol=1e-8)
            raw = ic.f3_raw(t, pc, vol, arr[:, 0].astype(int),
                            arr[:, 1].astype(int), arr[:, 2], arr[:, 3])
            assert np.isclose(raw[f"F3_buy_above_{w}"].iloc[i],
                              buy[px > pc[i]].sum() / tb, atol=1e-9)
            assert np.isclose(raw[f"F3_sell_below_{w}"].iloc[i],
                              sell[px < pc[i]].sum() / ts, atol=1e-9)
            assert np.isclose(raw[f"F3_buy_minus_sell_{w}"].iloc[i],
                              buy[px > pc[i]].sum() / tb
                              - sell[px < pc[i]].sum() / ts, atol=1e-9)


def test_selection_rule_boundaries_and_combination_rule():
    base = dict(sharpe=1.00, annual=20.0)
    # Exact boundaries of the family pass rule.
    assert ic.family_passes(
        dict(sharpe=1.05, annual=20.0), base, pval=0.20, years_above=2) is True
    assert ic.family_passes(
        dict(sharpe=1.05 - 1e-9, annual=20.0), base, pval=0.20,
        years_above=2) is False
    assert ic.family_passes(
        dict(sharpe=1.06, annual=20.0), base, pval=0.20 + 1e-9,
        years_above=2) is False
    assert ic.family_passes(
        dict(sharpe=1.06, annual=20.0), base, pval=0.10,
        years_above=1) is False
    # Year comparisons are strict: equal year return does not count above.
    assert ic.years_above_count([10.0, 11.0, 12.0], [10.0, 10.0, 12.0]) == 1
    assert ic.years_above_count([10.1, 11.0, 12.0], [10.0, 10.0, 12.0]) == 2

    # Combination rule: with >1 passing, combination must be >= base+0.05 Sharpe.
    dec = ic.selection_decision(
        passed=["F1", "F2"], base_A=base,
        combo_metrics=dict(sharpe=1.05, annual=21.0))
    assert dec["candidate"] == "combination" and dec["selected"] is True
    dec_fail = ic.selection_decision(
        passed=["F1", "F2"], base_A=base,
        combo_metrics=dict(sharpe=1.049999, annual=21.0))
    assert dec_fail["candidate"] is None and dec_fail["selected"] is False
    dec_none = ic.selection_decision(
        passed=[], base_A=base, combo_metrics=None)
    assert dec_none["candidate"] is None and dec_none["verdict"] == "NO IMPROVEMENT"
    dec_one = ic.selection_decision(
        passed=["F3"], base_A=base, combo_metrics=None)
    assert dec_one["candidate"] == "F3" and dec_one["selected"] is True


def test_month_block_bootstrap_sign_and_boundaries():
    dates = pd.date_range("2021-01-01", periods=90, freq="D")
    pos = np.full(90, 10.0)
    p_pos, obs_pos = ic.month_block_bootstrap_p(pos, dates, n_draws=1000,
                                                seed=20261225)
    assert p_pos < 0.05 and obs_pos > 0
    neg = np.full(90, -10.0)
    p_neg, obs_neg = ic.month_block_bootstrap_p(neg, dates, n_draws=1000,
                                                seed=20261225)
    assert p_neg == 1.0 and obs_neg < 0
    zero = np.zeros(90)
    p_zero, _ = ic.month_block_bootstrap_p(zero, dates, n_draws=1000,
                                           seed=20261225)
    assert p_zero == 1.0


def test_gates_and_verdict_boundaries():
    assert ic.gate_c1(1.10, 1.00, 20.0, 20.0) is True
    assert ic.gate_c1(1.10 - 1e-9, 1.00, 20.0, 20.0) is False
    assert ic.gate_c1(1.11, 1.00, 19.999, 20.0) is False
    assert ic.gate_c2(-4.4) is True
    assert ic.gate_c2(-4.4000001) is False
    assert ic.gate_c3(26.0, 26.0) is True
    assert ic.gate_c3(26.0000001, 26.0) is False
    assert ic.gate_c4(0.10) is True
    assert ic.gate_c4(0.1000001) is False
    assert ic.gate_c5(3.38) is False  # strictly above 3.38
    assert ic.gate_c5(3.3800001) is True

    all_pass = dict(C1=True, C2=True, C3=True, C4=True, C5=True)
    assert ic.verdict_v7(all_pass) == "IMPROVES"
    prom = dict(C1=True, C2=True, C3=False, C4=True, C5=False)
    assert ic.verdict_v7(prom) == "PROMISING"
    not_conf = dict(C1=True, C2=False, C3=False, C4=True, C5=False)
    assert ic.verdict_v7(not_conf) == "NOT CONFIRMED"
    not_conf2 = dict(C1=True, C2=True, C3=True, C4=False, C5=True)
    assert ic.verdict_v7(not_conf2) == "NOT CONFIRMED"
    assert ic.verdict_v7(None) == "NO IMPROVEMENT"

    # Circular shifts: exactly 40, legal >=30 day shifts, reproducible.
    sh = ic.circular_shift_days(100, n_draws=40, min_days=30, seed=20261225)
    assert len(sh) == 40 and sh.min() >= 30 and sh.max() <= 70
    assert np.array_equal(sh, ic.circular_shift_days(100, n_draws=40,
                                                     min_days=30,
                                                     seed=20261225))
    # C4 p with +1 correction.
    assert np.isclose(ic.c4_p_value(1.0, np.zeros(40)), 1.0 / 41.0)
    assert np.isclose(ic.c4_p_value(1.0, np.ones(40)), 1.0)


def test_enforced_order_selection_file_required_before_b(tmp_path):
    sel_path = tmp_path / "selection.json"
    called = {"n": 0}

    def run_b():
        called["n"] += 1
        return "ran"

    with pytest.raises(ic.OrderViolation):
        ic.run_after_selection(sel_path, run_b)
    assert called["n"] == 0

    sel_path.write_text(json.dumps({"chosen": "F1"}), encoding="utf-8")
    with pytest.raises(ic.OrderViolation):
        ic.run_after_selection(sel_path, run_b)
    assert called["n"] == 0

    ic.write_selection(sel_path, {"chosen": "F1", "passed_families": ["F1"]},
                       timestamp="2026-12-25T02:30:00Z")
    payload = json.loads(sel_path.read_text(encoding="utf-8"))
    assert payload["timestamp"] == "2026-12-25T02:30:00Z"
    assert ic.run_after_selection(sel_path, run_b) == "ran"
    assert called["n"] == 1
