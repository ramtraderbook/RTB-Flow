"""Synthetic-only tests for the V8 flow-response post-hoc study.

No real historical outcome, LightGBM or scikit-learn is used here. Hand-computed
values follow scripts/research/btc_multi_signal/response/DECISIONS.md.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

_ROOT = Path(__file__).resolve().parents[3]
_RESP_DIR = _ROOT / "scripts" / "research" / "btc_multi_signal" / "response"
_IMP_DIR = _ROOT / "scripts" / "research" / "btc_multi_signal" / "improve"
for _p in (str(_RESP_DIR), str(_IMP_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import improve_core as ic  # noqa: E402
import response_core as rc  # noqa: E402


def _t(n: int) -> pd.DatetimeIndex:
    return pd.date_range("2020-01-01", periods=n, freq="h") + pd.Timedelta(hours=1)


def _synthetic_inputs(n: int = 1500, seed: int = 7):
    t = _t(n)
    rng = np.random.default_rng(seed)
    T = np.zeros((n, 8), dtype=float)
    T[:, 0] = rng.uniform(1.5, 5.0, n)
    T[:, 3] = rng.uniform(0.5, 2.0, n)
    T[:, 4] = rng.uniform(1.5, 5.0, n)
    T[:, 7] = rng.uniform(0.5, 2.0, n)
    pc = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.003, n)))
    base_cols = ["d_all24", "d_all72", "d_all168",
                 "d_big24", "d_big72", "absorb72"]
    base = pd.DataFrame(
        {c: rng.normal(0.0, 1.0, n) for c in base_cols}, index=t
    )
    base["d_all24"] = base["d_all24"] + 0.5
    return t, T, pc, base


def _perp_ratio(T, t, w):
    tb = pd.Series(T[:, :4].sum(axis=1), index=t)
    ts = pd.Series(T[:, 4:].sum(axis=1), index=t)
    b = tb.rolling(w, min_periods=w).sum()
    s = ts.rolling(w, min_periods=w).sum()
    tot = b + s
    return ((b - s) / (tot + 1e-9)).where(tot > 0)


def _manual_slope(pc, T, t, w):
    r1 = pd.Series(np.log(pc), index=t).diff(1)
    d1 = _perp_ratio(T, t, 1)
    cov = r1.rolling(w, min_periods=w).cov(d1)
    var = d1.rolling(w, min_periods=w).var()
    return (cov / var).where(var > 0)


def _manual_z(series, W=2, min_periods=2):
    m = series.rolling(W, min_periods=min_periods).mean()
    s = series.rolling(W, min_periods=min_periods).std()
    return ((series - m) / s).clip(-4, 4)


def _manual_agree(pc, T, t, h, window, i):
    delta = _perp_ratio(T, t, h)
    pc_s = pd.Series(pc, index=t)
    fwd = pc_s.shift(-h) / pc_s - 1.0
    x_al = delta.shift(h)
    y_al = fwd.shift(h)
    xs = x_al.iloc[i - window + 1:i + 1].to_numpy(dtype=float)
    ys = y_al.iloc[i - window + 1:i + 1].to_numpy(dtype=float)
    return float(np.corrcoef(xs, ys)[0, 1])


# ------------------------------------------------------------------ shifts (R1)

def test_r1_shift_list_is_fixed_and_at_least_30_days_either_way():
    assert rc.R1_N_SHIFTS == 100
    assert rc.R1_MIN_DAYS == 30
    shifts = rc.sample_shifts(100, n_draws=100, min_days=30, seed=20261225)
    assert len(shifts) == 100
    assert min(shifts) >= 30 and max(shifts) <= 100 - 30
    assert list(shifts) == list(rc.sample_shifts(100, n_draws=100, min_days=30,
                                                seed=20261225))
    # Exact boundary: n_days = 60 only 30 is legal.
    assert list(rc.sample_shifts(60, n_draws=5, min_days=30,
                                 seed=1)) == [30] * 5
    with pytest.raises(ValueError):
        rc.sample_shifts(59, n_draws=5, min_days=30, seed=1)


def test_r1_circular_shift_moves_all_12_columns_together_same_on_both_windows():
    n = 24 * 10
    t = _t(n)
    cols = list(ic.F2_COLUMNS)
    assert len(cols) == 12
    data = np.empty((n, 12), dtype=float)
    for j in range(12):
        data[:, j] = np.arange(n) * 100.0 + j
    data[5, 3] = np.nan
    df = pd.DataFrame(data, index=t, columns=cols)
    k = 3
    rows = 24 * k
    rolled = rc.roll_f2_columns(df, k)
    assert list(rolled.columns) == cols
    assert rolled.index.equals(t)
    for j, c in enumerate(cols):
        for i in range(n):
            src = (i - rows) % n
            a = rolled.iloc[i, j]
            b = df.iloc[src, j]
            if np.isnan(b):
                assert np.isnan(a)
            else:
                assert a == b
    # The same shifted frame is used for window A and window B subsets.
    mask_a = (t < "2020-01-01 05:00")
    mask_b = (t >= "2020-01-01 15:00")
    for mask in (mask_a, mask_b):
        idx = np.flatnonzero(mask)
        for j in range(12):
            for i in idx:
                a = rolled.iloc[i, j]
                b = df.iloc[(i - rows) % n, j]
                if np.isnan(b):
                    assert np.isnan(a)
                else:
                    assert a == b
    # Legal shift keeps the full wrap and changes every column together.
    assert np.isnan(rolled.iloc[(5 + rows) % n, 3])


# ---------------------------------------------------------- p-value boundaries

def test_r1_p_value_and_its_boundary():
    null = [0.0] * 100
    assert rc.empirical_p(1.0, null) == pytest.approx(1.0 / 101.0)
    assert rc.empirical_p(0.0, null) == pytest.approx(1.0)
    # +1 correction counts fakes >= observed.
    two = [1.0, 1.0] + [0.0] * 98
    three = [1.0, 1.0, 1.0] + [0.0] * 97
    p_two = rc.r1_p_value(1.0, two)
    p_three = rc.r1_p_value(1.0, three)
    assert p_two == pytest.approx(3.0 / 101.0)
    assert p_three == pytest.approx(4.0 / 101.0)
    assert p_two <= 0.033 < p_three
    assert rc.gate_r1(p_two) is True
    assert rc.gate_r1(p_three) is False
    assert rc.gate_r1(0.033) is True
    assert rc.gate_r1(0.0330000001) is False
    # Must be exactly 100 finite fakes for the final p-value.
    with pytest.raises(ValueError):
        rc.r1_p_value(1.0, two[:99])
    with pytest.raises(ValueError):
        rc.r1_p_value(1.0, [float("nan")] + [0.0] * 99)


# ------------------------------------------------ gates and verdict boundaries

def test_each_gate_at_its_boundary():
    # R2: at least 6 of 8 on each count; strict positive mean gain and strict
    # improvement in the drought subwindow.
    assert rc.gate_r2_counts(6, 6) is True
    assert rc.gate_r2_counts(5, 6) is False
    assert rc.gate_r2_counts(6, 5) is False
    assert rc.gate_r2_counts(8, 8) is True
    assert rc.positive_mean_sharpe_gain(0.0) is False
    assert rc.positive_mean_sharpe_gain(1e-12) is True
    assert rc.loses_less_than_base(-1.0, -1.0) is False
    assert rc.loses_less_than_base(-0.999, -1.0) is True

    # R3: strictly above base after zeroing the 5 best episodes, on A and B.
    assert rc.gate_r3(11.0, 10.0, 21.0, 20.0) is True
    assert rc.gate_r3(10.0, 10.0, 21.0, 20.0) is False
    assert rc.gate_r3(11.0, 10.0, 20.0, 20.0) is False

    # R4: 1 h delay mean Sharpe gain strictly positive.
    assert rc.gate_r4(0.0) is False
    assert rc.gate_r4(-1e-12) is False
    assert rc.gate_r4(1e-12) is True

    # R5: raw drawdown and equal-volatility drawdown strictly below base on A/B.
    assert rc.gate_r5(9.0, 10.0, 19.0, 20.0, 8.0, 8.5, 18.0, 18.5) is True
    assert rc.gate_r5(10.0, 10.0, 19.0, 20.0, 8.0, 8.5, 18.0, 18.5) is False
    assert rc.gate_r5(9.0, 10.0, 20.0, 20.0, 8.0, 8.5, 18.0, 18.5) is False
    assert rc.gate_r5(9.0, 10.0, 19.0, 20.0, 8.5, 8.5, 18.0, 18.5) is False
    assert rc.gate_r5(9.0, 10.0, 19.0, 20.0, 8.0, 8.5, 18.5, 18.5) is False


def test_three_verdicts_at_their_boundaries():
    all_true = {"R1": True, "R2": True, "R3": True, "R4": True, "R5": True}
    assert rc.verdict_v8(all_true) == "V2 CANDIDATE"

    # WEAK: R1 plus exactly two more (boundary), and R1 plus three more.
    weak_two = {"R1": True, "R2": True, "R3": True, "R4": False, "R5": False}
    assert rc.verdict_v8(weak_two) == "WEAK"
    weak_three = {"R1": True, "R2": True, "R3": False, "R4": True, "R5": True}
    assert rc.verdict_v8(weak_three) == "WEAK"
    # R1 plus only one more is not WEAK.
    only_one = {"R1": True, "R2": True, "R3": False, "R4": False, "R5": False}
    assert rc.verdict_v8(only_one) == "LUCK CANNOT BE EXCLUDED"
    # R1 false with four others true is not a pass and not WEAK.
    no_r1 = {"R1": False, "R2": True, "R3": True, "R4": True, "R5": True}
    assert rc.verdict_v8(no_r1) == "LUCK CANNOT BE EXCLUDED"
    none_true = {"R1": False, "R2": False, "R3": False, "R4": False, "R5": False}
    assert rc.verdict_v8(none_true) == "LUCK CANNOT BE EXCLUDED"


def test_r3_and_r5_helpers_match_hand_calculation():
    # Two obvious episodes: best 5 zeroing removes the whole positive run.
    pnl = np.array([1.0, 2.0, 1.0, -5.0, 1.0])
    pos = np.array([1.0, 1.0, 1.0, -1.0, 1.0])
    # Episodes: [0:3] sum +4, [3:4] -5, [4:5] +1. Best 3 episodes removed -> 0.
    after = rc.annual_after_best_episodes(pnl, pos, n_best=5)
    assert after == pytest.approx(0.0)
    # With only 5 best episodes removed from the actual helper, same here all 3.
    # Equal-volatility drawdown: scale candidate to base's volatility.
    x_base = np.array([2.0, -1.0, 2.0, -2.0, 2.0])
    x_cand = np.array([1.0, -0.5, 1.0, -1.0, 1.0])
    dd_c, dd_b = rc.equal_vol_drawdowns(x_cand, x_base)
    # Candidate has exactly half the base volatility and half the drawdown.
    assert np.std(x_cand) == pytest.approx(np.std(x_base) / 2.0)
    assert dd_b == pytest.approx(rc.ev.stats(x_base)[2])
    assert dd_c == pytest.approx(dd_b)
    assert dd_c == pytest.approx(rc.ev.stats(x_cand)[2] *
                                 np.std(x_base) / np.std(x_cand))


# ------------------------------------------- F2 variants by hand calculation

def test_f2_default_variant_matches_frozen_and_hand_calculation():
    n = 1500
    t, T, pc, base = _synthetic_inputs(n)
    F = rc.build_f2_variant(t, pc, T, base, W=2, min_periods=2)
    assert list(F.columns) == list(ic.F2_COLUMNS)
    F_ref = ic.build_f2(t, pc, T, base, W=2, min_periods=2)
    assert np.allclose(F.to_numpy(dtype=float), F_ref.to_numpy(dtype=float),
                       equal_nan=True, atol=1e-12)

    i = n - 1
    for w in (168, 720):
        z = _manual_z(_manual_slope(pc, T, t, w), W=2, min_periods=2)
        assert F[f"F2_slope{w}"].iloc[i] == pytest.approx(z.iloc[i], abs=1e-12)
    agree = _manual_agree(pc, T, t, 24, 720, i)
    assert F["F2_agree"].iloc[i] == pytest.approx(agree, abs=1e-12)
    for c in ("d_all24", "d_all72", "d_all168", "d_big24", "d_big72",
              "absorb72"):
        assert F[f"F2_agree_x_{c}"].iloc[i] == pytest.approx(
            agree * base[c].iloc[i], abs=1e-12)
    z168 = _manual_z(_manual_slope(pc, T, t, 168), W=2, min_periods=2)
    for c in ("d_all24", "d_all72", "d_all168"):
        assert F[f"F2_slope168_x_{c}"].iloc[i] == pytest.approx(
            z168.iloc[i] * base[c].iloc[i], abs=1e-12)


def test_f2_variants_definitions_and_other_windows_stay_fixed():
    specs = rc.r2_variants()
    ids = [s["id"] for s in specs]
    assert ids == [
        "agree_window_15d", "agree_window_60d",
        "agree_horizon_12h", "agree_horizon_48h",
        "slope_windows_72_336", "slope_windows_336_1440",
        "agree_only", "slopes_only",
    ]
    by_id = {s["id"]: s for s in specs}
    assert by_id["agree_window_15d"]["kwargs"] == {"agree_window": 360}
    assert by_id["agree_window_60d"]["kwargs"] == {"agree_window": 1440}
    assert by_id["agree_horizon_12h"]["kwargs"] == {"agree_horizon": 12}
    assert by_id["agree_horizon_48h"]["kwargs"] == {"agree_horizon": 48}
    assert by_id["slope_windows_72_336"]["kwargs"] == {
        "slope_windows": (72, 336)}
    assert by_id["slope_windows_336_1440"]["kwargs"] == {
        "slope_windows": (336, 1440)}
    assert by_id["agree_only"]["kwargs"] == {"include_slopes": False}
    assert by_id["slopes_only"]["kwargs"] == {"include_agree": False}

    n = 1500
    t, T, pc, base = _synthetic_inputs(n)
    i = n - 1
    default = rc.build_f2_variant(t, pc, T, base, W=2, min_periods=2)

    # AGREE window 15 d (360 h): only AGREE block changes; slopes fixed.
    v = rc.build_f2_variant(t, pc, T, base, W=2, min_periods=2,
                            agree_window=360)
    assert list(v.columns) == list(ic.F2_COLUMNS)
    assert v["F2_agree"].iloc[i] == pytest.approx(
        _manual_agree(pc, T, t, 24, 360, i), abs=1e-12)
    assert not np.isclose(v["F2_agree"].iloc[i],
                          default["F2_agree"].iloc[i])
    for c in ("F2_slope168", "F2_slope720", "F2_slope168_x_d_all24",
              "F2_slope168_x_d_all72", "F2_slope168_x_d_all168"):
        assert np.allclose(v[c].to_numpy(dtype=float),
                           default[c].to_numpy(dtype=float),
                           equal_nan=True, atol=1e-12)
    for c in ("d_all24", "d_all72", "d_all168", "d_big24", "d_big72",
              "absorb72"):
        assert v[f"F2_agree_x_{c}"].iloc[i] == pytest.approx(
            v["F2_agree"].iloc[i] * base[c].iloc[i], abs=1e-12)

    # AGREE horizon 12 h: delta window and following return both 12 h.
    v12 = rc.build_f2_variant(t, pc, T, base, W=2, min_periods=2,
                              agree_horizon=12)
    assert list(v12.columns) == list(ic.F2_COLUMNS)
    assert v12["F2_agree"].iloc[i] == pytest.approx(
        _manual_agree(pc, T, t, 12, 720, i), abs=1e-12)
    assert not np.isclose(v12["F2_agree"].iloc[i],
                          default["F2_agree"].iloc[i])
    assert np.allclose(v12["F2_slope168"].to_numpy(dtype=float),
                       default["F2_slope168"].to_numpy(dtype=float),
                       equal_nan=True, atol=1e-12)

    # Slope windows (72, 336): only slopes change; products use first window.
    vs = rc.build_f2_variant(t, pc, T, base, W=2, min_periods=2,
                             slope_windows=(72, 336))
    assert list(vs.columns) == [
        "F2_slope72", "F2_slope336", "F2_agree",
        "F2_agree_x_d_all24", "F2_agree_x_d_all72", "F2_agree_x_d_all168",
        "F2_agree_x_d_big24", "F2_agree_x_d_big72", "F2_agree_x_absorb72",
        "F2_slope72_x_d_all24", "F2_slope72_x_d_all72",
        "F2_slope72_x_d_all168",
    ]
    z72 = _manual_z(_manual_slope(pc, T, t, 72), W=2, min_periods=2)
    z336 = _manual_z(_manual_slope(pc, T, t, 336), W=2, min_periods=2)
    assert vs["F2_slope72"].iloc[i] == pytest.approx(z72.iloc[i], abs=1e-12)
    assert vs["F2_slope336"].iloc[i] == pytest.approx(z336.iloc[i], abs=1e-12)
    assert vs["F2_slope72_x_d_all24"].iloc[i] == pytest.approx(
        z72.iloc[i] * base["d_all24"].iloc[i], abs=1e-12)
    for c in ("F2_agree", "F2_agree_x_d_all24", "F2_agree_x_absorb72"):
        assert np.allclose(vs[c].to_numpy(dtype=float),
                           default[c].to_numpy(dtype=float),
                           equal_nan=True, atol=1e-12)

    # Subsets keep exactly the frozen columns and values of that block.
    agree_only = rc.build_f2_variant(t, pc, T, base, W=2, min_periods=2,
                                     include_slopes=False)
    assert list(agree_only.columns) == [
        "F2_agree", "F2_agree_x_d_all24", "F2_agree_x_d_all72",
        "F2_agree_x_d_all168", "F2_agree_x_d_big24",
        "F2_agree_x_d_big72", "F2_agree_x_absorb72",
    ]
    assert len(agree_only.columns) == 7
    for c in agree_only.columns:
        assert np.allclose(agree_only[c].to_numpy(dtype=float),
                           default[c].to_numpy(dtype=float),
                           equal_nan=True, atol=1e-12)
    slopes_only = rc.build_f2_variant(t, pc, T, base, W=2, min_periods=2,
                                      include_agree=False)
    assert list(slopes_only.columns) == [
        "F2_slope168", "F2_slope720",
        "F2_slope168_x_d_all24", "F2_slope168_x_d_all72",
        "F2_slope168_x_d_all168",
    ]
    assert len(slopes_only.columns) == 5
    for c in slopes_only.columns:
        assert np.allclose(slopes_only[c].to_numpy(dtype=float),
                           default[c].to_numpy(dtype=float),
                           equal_nan=True, atol=1e-12)


# ------------------------------------------------------- 1 h delay causality

def test_one_hour_delay_is_forward_shift_without_wrap_and_causal():
    n = 1500
    t, T, pc, base = _synthetic_inputs(n)
    default = rc.build_f2_variant(t, pc, T, base, W=2, min_periods=2)
    d1 = rc.delay_features(default, 1)
    assert list(d1.columns) == list(default.columns)
    assert d1.iloc[0].isna().all()
    assert np.allclose(d1.iloc[1:].to_numpy(dtype=float),
                       default.iloc[:-1].to_numpy(dtype=float),
                       equal_nan=True, atol=0.0)
    d24 = rc.delay_features(default, 24)
    assert d24.iloc[:24].isna().all().all()
    assert np.allclose(d24.iloc[24:].to_numpy(dtype=float),
                       default.iloc[:-24].to_numpy(dtype=float),
                       equal_nan=True, atol=0.0)
    # No wrap at the end: delayed row 0 is NaN, not the last original row.
    assert np.isnan(d1.iloc[0].to_numpy(dtype=float)).all()

    # Cause: corrupt all inputs after row k. Base F2 through k and delayed-1h F2
    # through k+1 must be bit-identical (delayed row i only uses inputs <= i-1).
    k = 1200
    T2, pc2 = T.copy(), pc.copy()
    base2 = base.copy()
    T2[k + 1:] = 99999.0
    pc2[k + 1:] = pc2[k + 1:] * 10.0
    base2.iloc[k + 1:] = 1e6
    corrupted = rc.build_f2_variant(t, pc2, T2, base2, W=2, min_periods=2)
    assert np.allclose(default.iloc[:k + 1].to_numpy(dtype=float),
                       corrupted.iloc[:k + 1].to_numpy(dtype=float),
                       equal_nan=True, atol=0.0)
    d1_corrupted = rc.delay_features(corrupted, 1)
    assert np.allclose(d1.iloc[:k + 2].to_numpy(dtype=float),
                       d1_corrupted.iloc[:k + 2].to_numpy(dtype=float),
                       equal_nan=True, atol=0.0)
    # Row k+2 of the delayed feature uses base row k+1, which did change.
    assert not np.allclose(d1.iloc[k + 2:].to_numpy(dtype=float),
                           d1_corrupted.iloc[k + 2:].to_numpy(dtype=float),
                           equal_nan=True, atol=0.0)


# ------------------------------------------------------------ resume behaviour

def test_resume_store_atomic_single_file_per_shift_and_rejects_partial(tmp_path):
    store = rc.ShiftStore(tmp_path / "shifts")
    assert store.result_path(0) != store.result_path(1)
    payload = {
        "index": 0, "shift_days": 42, "shift_rows": 42 * 24, "seed": 1,
        "A": {"sharpe": 1.2}, "B": {"sharpe": 1.3},
        "mean_sharpe_gain": 0.11, "elapsed_seconds": 1.5,
    }
    store.save(0, payload)
    p = store.result_path(0)
    assert p.exists()
    assert not list(p.parent.glob("*.tmp*"))
    loaded = store.load(0)
    assert loaded is not None
    assert loaded["complete"] is True
    assert loaded["shift_days"] == 42
    # Partial/truncated JSON is not accepted.
    store.result_path(1).write_text('{"index": 1, "shift',
                                    encoding="utf-8")
    assert store.load(1) is None
    # Valid JSON without complete=True is not accepted.
    store.result_path(2).write_text(
        json.dumps({**payload, "index": 2, "complete": False}),
        encoding="utf-8")
    assert store.load(2) is None
    # Leftover temp file is ignored.
    (store.dir / "shift_003.json.tmp").write_text(
        json.dumps({**payload, "index": 3, "complete": True}),
        encoding="utf-8")
    assert store.load(3) is None

    # Resume helper skips a completed shift and recomputes a corrupt one.
    calls = []

    def compute(j):
        calls.append(j)
        return {**payload, "index": j, "shift_days": 50 + j}

    cached, out0 = rc.run_with_resume(store, 0, compute)
    assert cached is True and calls == [] and out0["shift_days"] == 42
    cached4, out4 = rc.run_with_resume(store, 4, compute)
    assert cached4 is False and calls == [4] and out4["shift_days"] == 54
    cached4b, out4b = rc.run_with_resume(store, 4, compute)
    assert cached4b is True and calls == [4] and out4b["shift_days"] == 54
    # Corrupt result triggers recomputation.
    store.result_path(4).write_text("not json", encoding="utf-8")
    cached4c, out4c = rc.run_with_resume(store, 4, compute)
    assert cached4c is False and calls == [4, 4]


def test_resume_prediction_parquet_atomic_and_validated(tmp_path):
    df = pd.DataFrame({"a": [1.0, 2.0], "b": [3.0, 4.0]})
    path = tmp_path / "pred" / "pred_run.parquet"
    rc.atomic_write_parquet(df, path)
    assert path.exists()
    assert not list(path.parent.glob("*.tmp*"))
    got = rc.load_valid_predictions(path, n=2, expected_cols=["a", "b"])
    assert got is not None
    assert got["b"].tolist() == [3.0, 4.0]
    # Wrong shape or missing expected columns is rejected.
    assert rc.load_valid_predictions(path, n=3, expected_cols=["a", "b"]) is None
    assert rc.load_valid_predictions(path, n=2,
                                     expected_cols=["a", "c"]) is None
    # Corrupt/truncated parquet is rejected rather than accepted as partial.
    bad = tmp_path / "pred" / "bad.parquet"
    bad.write_bytes(b"PAR1 partial garbage")
    assert rc.load_valid_predictions(bad, n=2,
                                     expected_cols=["a", "b"]) is None


# ------------------------------------------------------------ no early p-value

def test_no_early_p_value_before_all_100_shifts_complete():
    tracker = rc.ShiftTracker(expected=100)
    assert tracker.complete is False
    for j in range(99):
        tracker.add(j, {"mean_sharpe_gain": float(j % 3)})
    assert tracker.complete is False
    with pytest.raises(rc.IncompleteShiftsError):
        tracker.r1_p_value(1.0)
    # Logging a p-value key while incomplete is refused.
    log = []

    def emit(payload):
        rc.assert_no_early_p_value(tracker, payload)
        log.append(payload)

    emit({"event": "shift", "index": 98, "mean_sharpe_gain": 0.1})
    with pytest.raises(rc.EarlyPValueError):
        emit({"event": "partial", "p_value": 0.02})
    assert all("p_value" not in e and "p_A" not in e for e in log)
    # Duplicate/missing index cannot fake completion.
    tracker.add(50, {"mean_sharpe_gain": 0.0})
    assert tracker.complete is False
    tracker.add(99, {"mean_sharpe_gain": 0.2})
    assert tracker.complete is True
    p = tracker.r1_p_value(1.0)
    expected = (1.0 + sum(1 for j in range(100)
                          if float(j % 3) >= 1.0)) / 101.0
    # Index 50 was overwritten by duplicate add with 0.0 -> recompute simply.
    stats = [tracker.results[j]["mean_sharpe_gain"] for j in range(100)]
    expected = (1.0 + sum(1 for v in stats if v >= 1.0)) / 101.0
    assert p == pytest.approx(expected)
    # After completion p-value logging is allowed.
    emit({"event": "final", "p_value": p})
    assert log[-1]["p_value"] == pytest.approx(expected)
    with pytest.raises(rc.IncompleteShiftsError):
        rc.ShiftTracker(expected=100).r1_p_value(1.0)
