"""Tests for the full-history btc_multi_signal replay helpers (P1/P2).

Pure synthetic tests: no downloaded ticks, no Nautilus engine, no network.
Covers hand-calculated statistics, sparse tick selection window, month resume
and the schedule-equals-research equality check.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

_ROOT = Path(__file__).resolve().parents[3]
_FULL = _ROOT / "scripts" / "research" / "btc_multi_signal" / "full_replay"
if str(_FULL) not in sys.path:
    sys.path.insert(0, str(_FULL))

import build_ticks as bt  # noqa: E402
import schedule_p1 as sp1  # noqa: E402
import stats_core as st  # noqa: E402

from backend_nautilus.analysis.multi_signal.schedule import (  # noqa: E402
    ScheduleRow,
    write_schedule_csv,
)


# ---------------------------------------------------------------- statistics


def test_statistics_by_hand_calculation():
    # Simple additive returns in % of notional.
    r = np.array([1.0, -3.0, 2.0])  # cumulative 1, -2, 0; peak 1; max DD 3%
    assert st.max_drawdown_pct(r) == pytest.approx(3.0)
    assert st.annual_return_simple_pct(r, ann=3.0) == pytest.approx(0.0)
    assert st.annual_return_simple_pct(np.array([1.0, 2.0]), ann=4.0) == pytest.approx(6.0)
    # compounded: (1.01 * 0.97 * 1.02 - 1) * 100
    assert st.compounded_total_pct(r) == pytest.approx(
        ((1.01 * 0.97 * 1.02) - 1.0) * 100.0
    )

    # Sharpe population std, annualized by sqrt(ann).
    x = np.array([1.0, -1.0, 2.0])
    mean = 2.0 / 3.0
    sd = np.sqrt(((1 - mean) ** 2 + (-1 - mean) ** 2 + (2 - mean) ** 2) / 3.0)
    assert st.sharpe_ratio(x, ann=3.0) == pytest.approx(mean / sd * np.sqrt(3.0))

    # Sortino on daily returns: mean*sqrt(365)/sqrt(mean(min(x,0)^2)).
    d = np.array([1.0, -1.0, -1.0, 3.0])
    downside = np.sqrt((0.0 + 1.0 + 1.0 + 0.0) / 4.0)
    assert st.sortino_ratio(d) == pytest.approx(d.mean() * np.sqrt(365.0) / downside)


def test_longest_stagnation_and_trade_summary_by_hand():
    dates = [f"2024-01-{i:02d}" for i in range(1, 11)]
    cum = np.array([0.0, 1.0, 0.0, 0.0, 1.0, 2.0, 1.0, 1.0, 1.0, 2.0])
    span = st.longest_drawdown_span(dates, cum)
    assert span["days"] == 3
    assert span["start"] == "2024-01-07"
    assert span["end"] == "2024-01-09"
    assert span["open"] is False

    trades = [
        {"pnl_pct": 10.0, "duration_h": 4.0, "side": "long"},
        {"pnl_pct": -5.0, "duration_h": 8.0, "side": "long"},
        {"pnl_pct": -2.0, "duration_h": 12.0, "side": "short"},
        {"pnl_pct": 6.0, "duration_h": 20.0, "side": "short"},
    ]
    s = st.summarize_trades(trades)
    assert s["trades"] == 4
    assert s["wins"] == 2
    assert s["win_rate_pct"] == pytest.approx(50.0)
    assert s["profit_factor"] == pytest.approx(16.0 / 7.0)
    assert s["avg_win_pct"] == pytest.approx(8.0)
    assert s["avg_loss_pct"] == pytest.approx(-3.5)
    assert s["best_trade_pct"] == pytest.approx(10.0)
    assert s["worst_trade_pct"] == pytest.approx(-5.0)
    assert s["longest_losing_streak"] == 2
    assert s["avg_duration_h"] == pytest.approx(11.0)
    assert s["median_duration_h"] == pytest.approx(10.0)
    assert s["long"]["trades"] == 2
    assert s["long"]["win_rate_pct"] == pytest.approx(50.0)
    assert s["short"]["trades"] == 2
    assert s["short"]["profit_factor"] == pytest.approx(3.0)


def test_episode_attribution_splits_scale_flip_and_exit_by_hand():
    # Period 0: open long 1.0 at p0=100, fill at 100, p1=110, fee 1.
    a = st.allocate_period_components(
        q_old=0.0, q_new=1.0, p0=100.0, vwap=100.0, p1=110.0,
        fee_usdt=1.0, funding_usdt=0.0,
    )
    assert a["old_gross"] == pytest.approx(0.0)
    assert a["new_gross"] == pytest.approx(10.0)
    assert a["old_fee"] == pytest.approx(0.0)
    assert a["new_fee"] == pytest.approx(1.0)

    # Period 1: flip long 1.0 -> short -0.5 at vwap=110, p1=100, fee 3.
    b = st.allocate_period_components(
        q_old=1.0, q_new=-0.5, p0=110.0, vwap=110.0, p1=100.0,
        fee_usdt=3.0, funding_usdt=0.0,
    )
    assert b["old_gross"] == pytest.approx(0.0)
    assert b["new_gross"] == pytest.approx(5.0)
    assert b["old_fee"] == pytest.approx(2.0)  # closing 1.0 of 1.5 total
    assert b["new_fee"] == pytest.approx(1.0)  # opening 0.5 of 1.5 total

    # Period 2: close short -0.5 -> 0 at vwap=105, p0=100, p1=105, fee 0.5.
    c = st.allocate_period_components(
        q_old=-0.5, q_new=0.0, p0=100.0, vwap=105.0, p1=105.0,
        fee_usdt=0.5, funding_usdt=0.0,
    )
    assert c["old_gross"] == pytest.approx(-2.5)  # short loses 5*0.5
    assert c["new_gross"] == pytest.approx(0.0)
    assert c["old_fee"] == pytest.approx(0.5)
    assert c["new_fee"] == pytest.approx(0.0)


# ------------------------------------------------------------ tick selection


def test_tick_selection_window_hand_and_matches_existing_loader():
    ts = np.array([0, 1000, 2000, 3000, 4000, 5000, 6000], dtype=np.int64)
    qty = np.array([0.1, 0.2, 0.1, 0.2, 0.1, 0.2, 0.1])
    # Event 1500 -> first tick >= 1500 is index 2; budget 0.25 keeps 2,3.
    # Event 4000 -> index 4; budget 0.25 keeps 4,5. Last tick index 6 added.
    selected = bt.select_sparse_indices(
        ts, qty, [1500, 4000], volume_budget=0.25, include_last=True
    )
    assert selected == [2, 3, 4, 5, 6]

    # Exact timestamp is included; event after the last tick keeps nothing extra;
    # include_last=False omits the trailing tick.
    selected2 = bt.select_sparse_indices(
        ts, qty, [2000, 7000], volume_budget=0.05, include_last=False
    )
    assert selected2 == [2]  # 2000 -> index 2; 7000 has no tick >= it

    # Our loader window must match the existing replay sparse selector exactly.
    from backend_nautilus.analysis.multi_signal.replay import select_sparse_indices

    rng = np.random.default_rng(7)
    ts_r = np.sort(rng.integers(0, 10000, size=200))
    qty_r = rng.uniform(0.01, 0.5, size=200)
    events = [0, 123, 4567, 9999, 20000]
    assert bt.select_sparse_indices(
        ts_r, qty_r, events, volume_budget=1.5, include_last=True
    ) == select_sparse_indices(
        ts_r, qty_r, events, volume_budget=1.5, include_last=True
    )


# -------------------------------------------------------------- month resume


def test_month_resume_state_is_atomic_and_skips_done_months(tmp_path):
    state = tmp_path / "progress.json"
    months = ["2021-01", "2021-02", "2021-03"]
    prog = bt.load_progress(state)
    assert bt.pending_months(months, prog) == months

    bt.mark_month_done(state, "2021-01", {"rows": 123, "sha256": "abc"})
    prog2 = bt.load_progress(state)
    assert bt.pending_months(months, prog2) == ["2021-02", "2021-03"]
    assert prog2["done"]["2021-01"]["rows"] == 123
    assert not list(tmp_path.glob("*.tmp"))

    # Corrupt JSON is not treated as done (fail-closed => redo all month work).
    state.write_text("{broken", encoding="utf-8")
    prog3 = bt.load_progress(state)
    assert bt.pending_months(months, prog3) == months


# --------------------------------------------------------- schedule equality


def _synthetic_real_inputs(n_hours: int = 35500):
    rng = np.random.default_rng(2024)
    t = pd.date_range("2020-01-01 01:00", periods=n_hours, freq="h")
    cols = {}
    for h in (8, 24, 72):
        common = rng.normal(0.0, 1.0, size=n_hours)
        cols[f"all_{h}_ridge"] = common + rng.normal(0.0, 0.2, size=n_hours)
        cols[f"all_{h}_gbm"] = common * 0.8 + rng.normal(0.0, 0.25, size=n_hours)
    pred = pd.DataFrame(cols, index=t)
    pc_price = 20000.0 * np.exp(np.cumsum(rng.normal(0.0, 0.002, size=n_hours)))
    return pred, pc_price


def _research_position_reference(pred, pc_price, start, end):
    t = pred.index
    sig = []
    for h in (8, 24, 72):
        for col in (f"all_{h}_ridge", f"all_{h}_gbm"):
            s = pred[col].astype(float)
            sig.append((s / s.rolling(1440, min_periods=168).std()).to_numpy())
    signal = np.mean(sig, axis=0)
    idx = np.arange(len(t))
    idx = idx[(t >= pd.Timestamp(start)) & (t < pd.Timestamp(end))]
    idx = idx[np.asarray(t[idx].hour) % 4 == 0]

    k4 = np.arange(len(t))[np.asarray(t.hour) % 4 == 0]
    v = signal[k4]
    pc_full = np.full(len(v), np.nan)
    for i in range(len(v)):
        w = v[max(0, i - 1080):i]
        w = w[np.isfinite(w)]
        if len(w) >= 180 and np.isfinite(v[i]):
            pc_full[i] = (w < v[i]).mean()
    pc = pd.Series(pc_full, index=k4).reindex(idx).to_numpy()
    av_full = (pd.Series(np.log(pc_price)).diff().rolling(720).std() * np.sqrt(8760.0)).to_numpy()
    av = av_full[idx]
    rules = []
    for entry in (0.8, 0.85, 0.9, 0.95):
        for exit_ in (0.4, 0.5, 0.6):
            q = np.zeros(len(pc))
            c = 0.0
            for i, u in enumerate(pc):
                if np.isfinite(u):
                    a = min(1.0, 0.2 / av[i])
                    if u >= entry and c <= 0:
                        c = a
                    elif u <= 1.0 - entry and c >= 0:
                        c = -a
                    elif (c > 0 and u < exit_) or (c < 0 and u > 1.0 - exit_):
                        c = 0.0
                q[i] = c
            rules.append(q)
    return np.mean(rules, axis=0), t, idx


def test_schedule_equality_check_zero_and_detects_mutation():
    pred, pc_price = _synthetic_real_inputs()
    start, end = "2021-01-01", "2022-02-01"
    rows = sp1.compute_real_schedule(pred, pc_price, start=start, end=end)
    q_ref, t, idx = _research_position_reference(pred, pc_price, start, end)
    decisions_ms = [
        int(pd.Timestamp(t[i]).value // 1_000_000) for i in idx
    ]
    report = sp1.schedule_equality_report(rows, decisions_ms, q_ref)
    assert report["equal"] is True
    assert report["differences"] == 0
    assert report["max_abs_difference"] == 0.0
    assert report["decisions"] == len(q_ref)
    assert np.any(q_ref != 0.0)

    # Mutating one target must be detected as a difference.
    mutated = list(rows)
    first = mutated[0]
    mutated[0] = ScheduleRow(
        first.decision_time_ms,
        first.execution_time_ms,
        first.target + 0.12345,
    )
    bad = sp1.schedule_equality_report(mutated, decisions_ms, q_ref)
    assert bad["equal"] is False
    assert bad["differences"] >= 1
    assert bad["max_abs_difference"] == pytest.approx(0.12345)


def test_p1_manifest_hash_protects_table_and_inputs(tmp_path):
    from backend_nautilus.analysis.multi_signal.schedule import (
        ScheduleIntegrityError,
        load_verified_schedule,
        verify_schedule_manifest,
    )

    pred, pc_price = _synthetic_real_inputs()
    rows = sp1.compute_real_schedule(
        pred, pc_price, start="2021-01-01", end="2022-02-01"
    )
    pred_path = tmp_path / "pred_real.parquet"
    hourly_path = tmp_path / "hourly.npz"
    spec_path = tmp_path / "FROZEN_SPEC.md"
    table_path = tmp_path / "schedule.csv"
    manifest_path = tmp_path / "schedule_manifest.json"
    pred_path.write_bytes(b"pred-real-bytes")
    hourly_path.write_bytes(b"hourly-bytes")
    spec_path.write_bytes(b"spec-bytes")

    write_schedule_csv(rows, table_path)
    manifest = sp1.build_p1_manifest(
        pred_path=pred_path,
        hourly_path=hourly_path,
        spec_path=spec_path,
        table_path=table_path,
        rows=rows,
        start="2021-01-01",
        end="2022-02-01",
    )
    manifest_path.write_text(
        __import__("json").dumps(manifest, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    verify_schedule_manifest(manifest_path)
    assert load_verified_schedule(manifest_path) == rows

    # Tampered table refused.
    table_path.write_text(
        table_path.read_text(encoding="utf-8")
        + "2022-01-01T00:00:00Z,2022-01-01T00:05:00Z,0.5\n",
        encoding="utf-8",
    )
    with pytest.raises(ScheduleIntegrityError):
        verify_schedule_manifest(manifest_path)

    # Restore table, tamper input -> refused.
    write_schedule_csv(rows, table_path)
    pred_path.write_bytes(b"tampered")
    with pytest.raises(ScheduleIntegrityError):
        verify_schedule_manifest(manifest_path)
