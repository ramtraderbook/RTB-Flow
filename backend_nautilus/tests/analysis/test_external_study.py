"""Behavioral synthetic-only tests for the BTC external-feature study."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import math
from pathlib import Path
import subprocess
import sys

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / 'scripts' / 'research' / 'external_study.py'
MS_MIN = 60_000
MS_HOUR = 3_600_000
MS_DAY = 86_400_000
EPOCH_ORD = date(1970, 1, 1).toordinal()


def abs_min(day: date, hour: int = 0, minute: int = 0) -> int:
    return day.toordinal() * 1440 + hour * 60 + minute


def abs_to_ms(abs_minutes: int) -> int:
    return (abs_minutes - EPOCH_ORD * 1440) * MS_MIN


def hour_ms(hour_index: int) -> int:
    return abs_to_ms(hour_index * 60)


def utc_ms(day: date, hour: int = 0, minute: int = 0) -> int:
    dt = datetime(day.year, day.month, day.day, hour, minute, tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


# ------------------------------------------------------------------ signals


def test_every_idea_signals_both_sides_and_exact_thresholds():
    from backend_nautilus.analysis.external_study.features import (
        q1_signal, q2_signal, q3_signal, q4_signal, q5_signal,
    )

    # Q1: long >= p90, short <= p10, degenerate both-fire is flat.
    assert q1_signal(0.030, 0.010, 0.030) == 1
    assert q1_signal(0.010, 0.010, 0.030) == -1
    assert q1_signal(0.029999, 0.010, 0.030) == 0
    assert q1_signal(0.010001, 0.010, 0.030) == 0
    assert q1_signal(None, 0.010, 0.030) == 0
    assert q1_signal(0.020, None, 0.030) == 0
    assert q1_signal(0.020, 0.020, 0.020) == 0

    # Q2: long-only at >= p90; low values never short.
    assert q2_signal(30.0, 30.0) == 1
    assert q2_signal(29.9999, 30.0) == 0
    assert q2_signal(-100.0, 30.0) == 0
    assert q2_signal(None, 30.0) == 0
    assert q2_signal(30.0, None) == 0

    # Q3: reversed; b >= p90 SHORT, b <= p10 LONG.
    assert q3_signal(0.20, 0.05, 0.20) == -1
    assert q3_signal(0.05, 0.05, 0.20) == 1
    assert q3_signal(0.199999, 0.05, 0.20) == 0
    assert q3_signal(0.050001, 0.05, 0.20) == 0
    assert q3_signal(None, 0.05, 0.20) == 0
    assert q3_signal(0.10, 0.10, 0.10) == 0

    # Q4/Q5: long >= p80, short <= p20.
    for fn, low, high in ((q4_signal, 0.20, 0.80),
                          (q5_signal, 0.20, 0.80)):
        assert fn(high, low, high) == 1
        assert fn(low, low, high) == -1
        assert fn(high - 1e-6, low, high) == 0
        assert fn(low + 1e-6, low, high) == 0
        assert fn(None, low, high) == 0
        assert fn(0.5, 0.5, 0.5) == 0


# ------------------------------------------------------------------ features/causality


def _premium_maps(T_abs, premiums_by_hours_back):
    coinbase = {}
    spot = {}
    T_ms = abs_to_ms(T_abs)
    for hours_back, premium in premiums_by_hours_back.items():
        ts = T_ms - int(hours_back) * MS_HOUR
        spot[ts] = 100.0
        coinbase[ts] = 100.0 * (1.0 + float(premium))
    return coinbase, spot


def test_q1_feature_missing_limits_and_future_poison():
    from backend_nautilus.analysis.external_study.features import q1_d_value

    d = date(2021, 6, 15)
    T_abs = abs_min(d, 4)
    prems = {}
    for h in range(1, 169):
        prems[h] = 0.001 if h <= 24 else 0.0005
    # Add current/future/too-old poison hours; only 1..168 may be used.
    prems[0] = 99.0            # open at T, closes after T
    prems[-4] = 99.0           # future
    prems[169] = -99.0         # older than 168h window
    coinbase, spot = _premium_maps(T_abs, prems)
    expected = (0.001
                - (24 * 0.001 + 144 * 0.0005) / 168.0)

    value = q1_d_value(coinbase, spot, T_abs)
    assert value == pytest.approx(expected)
    poisoned_c, poisoned_s = _premium_maps(T_abs, {
        **prems, 0: 12345.0, -1: -9999.0, 200: 777.0})
    assert q1_d_value(poisoned_c, poisoned_s, T_abs) == pytest.approx(value)

    # Missing-hour limits: 22/24 and 150/168 inclusive.
    ok24 = dict(prems)
    for h in (3, 4):
        del ok24[h]       # 22 recent remain, total 166
    assert q1_d_value(*_premium_maps(T_abs, ok24), T_abs) is not None
    bad24 = dict(prems)
    for h in (3, 4, 5):
        del bad24[h]      # 21 recent remain
    assert q1_d_value(*_premium_maps(T_abs, bad24), T_abs) is None

    ok168 = dict(prems)
    for h in range(25, 43):  # 18 non-recent removed => 150 remain
        del ok168[h]
    assert q1_d_value(*_premium_maps(T_abs, ok168), T_abs) is not None
    bad168 = dict(prems)
    for h in range(25, 44):  # 19 removed => 149 remain
        del bad168[h]
    assert q1_d_value(*_premium_maps(T_abs, bad168), T_abs) is None
    # Missing in either leg breaks the match.
    coinbase, spot = _premium_maps(T_abs, prems)
    del coinbase[abs_to_ms(T_abs) - 1 * MS_HOUR]
    assert q1_d_value(coinbase, spot, T_abs) is not None  # 23/24 still >=22


def _q2_hourly_map(T_abs, closes):
    t_idx = T_abs // 60
    start_idx = t_idx - 721
    return {hour_ms(start_idx + k): (float(v) if v is not None else None)
            for k, v in enumerate(closes)}, start_idx, t_idx


def _q2_closes():
    # 721 hourly closes -> 720 returns.
    return [100.0 * math.exp(0.002 * math.sin(i / 7.0) + 0.0001 * i)
            for i in range(721)]


def test_q2_dvol_bar_close_age_missing_limits_and_causality():
    from backend_nautilus.analysis.external_study.features import (
        q2_v_value,
    )

    d = date(2021, 8, 10)
    T_abs = abs_min(d, 4)
    closes = _q2_closes()
    hourly, start_idx, t_idx = _q2_hourly_map(T_abs, closes)
    returns = np.diff(np.log(np.asarray(closes, dtype=np.float64)))
    realized = float(np.std(returns, ddof=1) * math.sqrt(24.0 * 365.0) * 100.0)

    # Latest DVOL bar open at T-1h closes exactly at T.
    dvol = {hour_ms(t_idx - 1): 80.0}
    expected = 80.0 - realized
    assert q2_v_value(dvol, hourly, T_abs) == pytest.approx(expected)

    # Bar opened at T is not known until T+1h; must be ignored.
    future = dict(dvol)
    future[hour_ms(t_idx)] = 9999.0
    assert q2_v_value(future, hourly, T_abs) == pytest.approx(expected)
    # Fewer returns is fine; poison a close after T cannot enter window.
    future_hourly = dict(hourly)
    future_hourly[hour_ms(t_idx)] = 99999.0
    assert q2_v_value(dvol, future_hourly, T_abs) == pytest.approx(expected)

    # DVOL age <= 3h: open at T-4h (close T-3h) allowed; T-5h not.
    assert q2_v_value({hour_ms(t_idx - 4): 70.0}, hourly,
                      T_abs) == pytest.approx(70.0 - realized)
    assert q2_v_value({hour_ms(t_idx - 5): 70.0}, hourly,
                      T_abs) is None
    # Latest present row invalid blocks an older valid row in the window.
    assert q2_v_value({hour_ms(t_idx - 3): 70.0,
                       hour_ms(t_idx - 2): None}, hourly, T_abs) is None
    # Latest row wins inside the window.
    assert q2_v_value({hour_ms(t_idx - 4): 70.0,
                       hour_ms(t_idx - 2): 60.0}, hourly,
                      T_abs) == pytest.approx(60.0 - realized)

    # >= 95% of 720 returns = 684 inclusive.
    ok_closes = list(closes)
    for idx in range(10, 700, 40):  # 18 isolated interior missing closes
        ok_closes[idx] = None
    hourly684, _, _ = _q2_hourly_map(T_abs, ok_closes)
    # Count actual finite consecutive returns to assert boundary condition.
    avail = sum(
        1 for k in range(1, 721)
        if ok_closes[k] is not None and ok_closes[k - 1] is not None)
    assert avail == 684
    assert q2_v_value({hour_ms(t_idx - 1): 80.0}, hourly684,
                      T_abs) is not None
    # Drop endpoint close 720 -> one more return missing -> 683 < 684.
    bad_closes = list(ok_closes)
    bad_closes[720] = None
    avail_bad = sum(
        1 for k in range(1, 721)
        if bad_closes[k] is not None and bad_closes[k - 1] is not None)
    assert avail_bad == 683
    hourly683, _, _ = _q2_hourly_map(T_abs, bad_closes)
    assert q2_v_value({hour_ms(t_idx - 1): 80.0}, hourly683, T_abs) is None


def test_q3_basis_contract_choice_roll_and_missing_limits():
    from backend_nautilus.analysis.external_study.features import q3_b_value
    from backend_nautilus.analysis.external_study.inputs import (
        CmContract, HourlyCloseRows,
    )

    d = date(2021, 6, 1)
    T_abs = abs_min(d, 8)
    T_ms = abs_to_ms(T_abs)
    expiry_a = utc_ms(date(2021, 7, 1), 8)
    expiry_b = utc_ms(date(2021, 9, 24), 8)
    assert expiry_a - T_ms == 30 * MS_DAY  # exact 30d boundary inclusive

    perp_rows = {}
    a_rows = {}
    b_rows = {}
    for offset in range(-25, 4):
        ts = T_ms + offset * MS_HOUR
        perp_rows[ts] = 50000.0
        a_rows[ts] = 50000.0 * (1.0 + 0.0001 + 0.00001 * abs(offset))
        b_rows[ts] = 50000.0 * (1.0 + 0.005 + 0.00002 * abs(offset))
    perp = HourlyCloseRows(perp_rows)
    contracts = [
        CmContract('BTCUSD_210701', expiry_a, HourlyCloseRows(a_rows)),
        CmContract('BTCUSD_210924', expiry_b, HourlyCloseRows(b_rows)),
    ]

    expected_values = []
    for h in range(1, 25):
        ts = T_ms - h * MS_HOUR
        days = (expiry_a - ts) / MS_DAY
        expected_values.append(
            (a_rows[ts] / 50000.0 - 1.0) * 365.0 / days)
    expected_a = float(np.mean(expected_values))
    assert q3_b_value(perp, contracts, T_abs) == pytest.approx(expected_a)

    # Future/older poison must not affect the 24h window.
    poison = CmContract('BTCUSD_210701', expiry_a, HourlyCloseRows({
        **a_rows,
        T_ms: 999999.0,
        T_ms + MS_HOUR: 999999.0,
        T_ms - 25 * MS_HOUR: 999999.0,
    }))
    assert q3_b_value(perp, [poison, contracts[1]],
                      T_abs) == pytest.approx(expected_a)

    # Roll: 4h later A has <30 days to expiry, B is chosen.
    T2_abs = T_abs + 240
    assert q3_b_value(perp, contracts, T2_abs) != pytest.approx(expected_a)
    expected_b = []
    for h in range(1, 25):
        ts = abs_to_ms(T2_abs) - h * MS_HOUR
        days = (expiry_b - ts) / MS_DAY
        expected_b.append(
            (b_rows[ts] / 50000.0 - 1.0) * 365.0 / days)
    assert q3_b_value(perp, contracts, T2_abs) == pytest.approx(
        float(np.mean(expected_b)))
    # A poisoned B at the earlier T must not alter chosen contract A.
    poisoned_b = HourlyCloseRows({k: v * 10.0 for k, v in b_rows.items()})
    assert q3_b_value(
        perp, [contracts[0], CmContract('BTCUSD_210924', expiry_b,
                                        poisoned_b)], T_abs
    ) == pytest.approx(expected_a)

    # 22/24 hours inclusive.
    sparse = HourlyCloseRows({k: v for k, v in a_rows.items()
                              if k not in (T_ms - MS_HOUR,
                                           T_ms - 2 * MS_HOUR)})
    assert q3_b_value(perp, [CmContract('A', expiry_a, sparse)],
                      T_abs) is not None
    sparse2 = HourlyCloseRows({k: v for k, v in a_rows.items()
                               if k not in (T_ms - MS_HOUR,
                                            T_ms - 2 * MS_HOUR,
                                            T_ms - 3 * MS_HOUR)})
    assert q3_b_value(perp, [CmContract('A', expiry_a, sparse2)],
                      T_abs) is None


def test_q4_stablecoin_24h_lag_exact_week_and_invalid_latest():
    from backend_nautilus.analysis.external_study.features import q4_g_value

    d = date(2021, 6, 10)
    T_abs = abs_min(d, 0)  # 00:00 UTC
    T_ms = abs_to_ms(T_abs)
    cutoff = T_ms - MS_DAY
    supply = {
        cutoff - 7 * MS_DAY: 100.0,
        cutoff: 110.0,
        # Provider/current day revisions after the T-24h cutoff must be ignored.
        cutoff + MS_HOUR: 999.0,
        T_ms: 1000.0,
    }
    assert q4_g_value(supply, T_abs) == pytest.approx(10.0)
    # Exactly at T-24h included; +1ms after cutoff ignored.
    with_later = dict(supply)
    with_later[cutoff + 1] = 555.0
    assert q4_g_value(with_later, T_abs) == pytest.approx(10.0)

    # Last value at or before T-24h may be earlier if that is the latest row.
    stale = {
        cutoff - 8 * MS_DAY: 100.0,
        cutoff - MS_DAY: 105.0,
        cutoff + MS_HOUR: 999.0,
    }
    # At cutoff, latest <= cutoff is cutoff-1d (105); prev exact 7d is base.
    assert q4_g_value(stale, T_abs) == pytest.approx(5.0)

    # Invalid latest row blocks older valid rows.
    blocked = dict(stale)
    blocked[cutoff - MS_DAY] = None
    assert q4_g_value(blocked, T_abs) is None
    # Exact 7-day previous row required.
    missing_prev = {cutoff: 110.0, cutoff - 6 * MS_DAY: 100.0}
    assert q4_g_value(missing_prev, T_abs) is None
    # Non-positive values are missing.
    assert q4_g_value({cutoff: 110.0,
                       cutoff - 7 * MS_DAY: 0.0}, T_abs) is None


def test_q5_qqq_loader_dst_holidays_causality_and_thresholds(tmp_path):
    from backend_nautilus.analysis.external_study.features import (
        q5_feature_at, q5_threshold_from_history,
    )
    from backend_nautilus.analysis.external_study.inputs import load_qqq_1d

    # Winter EST session opens 14:30 UTC and closes 21:00 UTC.
    # Summer EDT session opens 13:30 UTC and closes 20:00 UTC.
    rows = [
        (utc_ms(date(2020, 12, 31), 14, 30), 99.0, 99.0),
        (utc_ms(date(2021, 1, 4), 14, 30), 100.0, 100.0),
        (utc_ms(date(2021, 7, 2), 13, 30), 105.0, 105.0),
        (utc_ms(date(2021, 7, 6), 13, 30), 110.0, 110.0),
        # 2021-07-05 (July 4 observed) holiday absent.
        (utc_ms(date(2021, 7, 7), 13, 30), 120.0, None),  # null row
    ]
    path = tmp_path / 'qqq_1d.parquet'
    pq.write_table(pa.table({
        'ts': pa.array([r[0] for r in rows], type=pa.int64()),
        'close': pa.array([r[1] for r in rows], type=pa.float64()),
        'adjclose': pa.array([r[2] for r in rows], type=pa.float64()),
    }), path)
    series = load_qqq_1d(path, cutoff_ms=utc_ms(date(2022, 1, 1)))
    winter = series.by_date[date(2021, 1, 4)]
    summer = series.by_date[date(2021, 7, 6)]
    assert winter.open_ms == utc_ms(date(2021, 1, 4), 14, 30)
    assert winter.close_ms == utc_ms(date(2021, 1, 4), 21, 0)
    assert summer.open_ms == utc_ms(date(2021, 7, 6), 13, 30)
    assert summer.close_ms == utc_ms(date(2021, 7, 6), 20, 0)
    assert series.by_date[date(2021, 7, 7)].adjclose is None
    assert date(2021, 7, 5) not in series.by_date

    # Return uses previous session adjclose.
    returns = series.returns_by_date
    assert returns[date(2021, 1, 4)] == pytest.approx(100.0 / 99.0 - 1.0)
    assert returns[date(2021, 7, 6)] == pytest.approx(110.0 / 105.0 - 1.0)
    assert returns[date(2021, 7, 7)] is None

    # Session known by T in both DST regimes; holiday has no decision.
    winter_day = date(2021, 1, 4)
    assert q5_feature_at(series, returns, winter_day,
                         abs_min(winter_day, 20, 59)) == (False, None)
    is_day, r = q5_feature_at(series, returns, winter_day,
                              abs_min(winter_day, 21, 0))
    assert is_day is True and r == pytest.approx(100.0 / 99.0 - 1.0)
    summer_day = date(2021, 7, 6)
    assert q5_feature_at(series, returns, summer_day,
                         abs_min(summer_day, 19, 59)) == (False, None)
    is_day, r = q5_feature_at(series, returns, summer_day,
                              abs_min(summer_day, 22, 0))
    assert is_day is True and r == pytest.approx(110.0 / 105.0 - 1.0)
    holiday = date(2021, 7, 5)
    assert q5_feature_at(series, returns, holiday,
                         abs_min(holiday, 22, 0)) == (False, None)

    # Threshold uses trailing 180d session stamps, excludes current/future,
    # expected = stored session stamps in window including None entries.
    now = abs_min(date(2021, 7, 6), 22)
    history = []
    for i in range(1, 11):
        stamp = now - i * 1440  # 10 prior calendar days
        value = float(i) if i <= 8 else None  # 8 finite, 2 None
        history.append((stamp, value))
    history.append((now, 1_000_000.0))          # current excluded
    history.append((now - 181 * 1440, -999.0))  # outside 180d window
    thr = q5_threshold_from_history(history, now, (20, 80))
    assert thr is not None
    finite = [float(i) for i in range(1, 9)]
    assert thr[80] == pytest.approx(float(np.percentile(finite, 80)))
    assert thr[20] == pytest.approx(float(np.percentile(finite, 20)))
    # 7/10 finite = 70% < 80% -> None.
    history7 = [(s, (None if s == now - 1 * 1440 else v))
                for s, v in history]
    assert q5_threshold_from_history(history7, now, (20, 80)) is None
    # 9/10 finite = 90% with one None still enough.
    history9 = [(s, (9.0 if s == now - 9 * 1440 else v))
                for s, v in history]
    assert q5_threshold_from_history(history9, now, (20, 80)) is not None


# ------------------------------------------------------------------ price after exit


def test_price_after_exit_does_not_change_outcome():
    from backend_nautilus.analysis.external_study.engine import (
        same_day_gross_bps,
    )

    d = date(2021, 6, 1)
    day_start = d.toordinal() * 1440
    entry_abs = day_start + 5
    exit_abs = entry_abs + 30
    bars = np.full((1440, 5), np.nan)
    opens = 100.0 + np.arange(1440) * 0.01
    bars[:, 0] = opens
    bars[:, 1] = opens + 0.1
    bars[:, 2] = opens - 0.1
    bars[:, 3] = opens
    bars[:, 4] = 1.0
    valid = np.ones(1440, dtype=bool)
    expected = (opens[35] / opens[5] - 1.0) * 10_000.0
    value = same_day_gross_bps(bars, valid, day_start, entry_abs, exit_abs)
    assert value == pytest.approx(expected)

    poisoned = bars.copy()
    poisoned[36:, :] = 9_999_999.0
    poisoned[:5, :] = -123.0
    assert same_day_gross_bps(poisoned, valid, day_start, entry_abs,
                              exit_abs) == pytest.approx(value)
    bad_valid = valid.copy()
    bad_valid[20] = False
    assert same_day_gross_bps(bars, bad_valid, day_start, entry_abs,
                              exit_abs) is None
    assert same_day_gross_bps(bars, valid, day_start,
                              day_start - 5, day_start + 10) is None


# ------------------------------------------------------------------ gates/stats


def _trade(day: date, net: float, side: int = 1) -> dict:
    return {
        'entry_abs': abs_min(day, 0, 5), 'side': side,
        'gross_bps': float(net) + 13.0, 'funding_bps': 0.0,
        'net_bps': float(net), 'net_11bps': float(net) + 2.0,
        'net_20bps': float(net) - 7.0,
    }


def test_min_quarter_removal_symmetric_trim_and_stats():
    from backend_nautilus.analysis.external_study.engine import (
        summarize_external_trades,
    )

    trades = [
        _trade(date(2021, 1, 10), 10.0),
        _trade(date(2021, 2, 10), 20.0),
        _trade(date(2021, 4, 10), 5.0),
        _trade(date(2021, 5, 10), 7.0),
        _trade(date(2021, 7, 10), -2.0, side=-1),
        _trade(date(2021, 8, 10), 4.0),
    ]
    stats = summarize_external_trades(trades, draws=0, seed=3)
    assert stats['scored_trades'] == 6
    # Min over removing each quarter: Q1 -> 3.5, Q2 -> 8.0, Q3 -> 10.5.
    assert stats['min_quarter_removal_mean_bps'] == pytest.approx(3.5)
    assert stats['min_quarter_removal_quarter'] == '2021Q1'
    assert stats['min_quarter_removal_trades'] == 2
    assert stats['min_quarter_removal_net_share'] == pytest.approx(30.0 / 44.0)
    # Top 5% removal: ceil(0.05*6)=1 largest (20) removed -> mean 4.8.
    assert stats['remove_top5_mean_bps'] == pytest.approx(4.8)
    # Symmetric 5% trim: one each tail (-2 and 20) -> mean 6.5.
    assert stats['symmetric_trimmed_mean_bps'] == pytest.approx(6.5)
    assert stats['net_11bps_mean_bps'] == pytest.approx(
        np.mean([t['net_11bps'] for t in trades]))
    assert stats['net_20bps_mean_bps'] == pytest.approx(
        np.mean([t['net_20bps'] for t in trades]))

    # Single quarter leaves no remainder -> None (gate fails).
    single = summarize_external_trades([_trade(date(2021, 1, 10), 5.0)],
                                       draws=0, seed=3)
    assert single['min_quarter_removal_mean_bps'] is None
    assert single['symmetric_trimmed_mean_bps'] is None


def test_min_quarter_removal_fails_where_old_best_quarter_passed():
    from backend_nautilus.analysis.external_study.engine import (
        evaluate_discovery_gates, summarize_external_trades,
    )

    trades = [_trade(date(2021, 1, 10), 100.0)]  # tiny high-mean Q1
    trades.extend(_trade(date(2021, 4, 15), 2.0) for _ in range(100))
    trades.extend(_trade(date(2021, 7, 15), -1.5) for _ in range(100))
    stats = summarize_external_trades(trades, draws=0, seed=3)
    assert stats['scored_trades'] == 201
    assert stats['net_mean_bps'] > 0.0
    # Old reading removed the highest-mean Q1 and left (200-150)/200 = +0.25.
    assert (200.0 - 150.0) / 200.0 > 0.0
    # New rule: removing Q1 -> +0.25; removing Q2 -> -50/101; removing Q3
    # -> +300/101. Minimum is -50/101 from the large Q2 quarter.
    assert stats['min_quarter_removal_mean_bps'] == pytest.approx(-50.0 / 101.0)
    assert stats['min_quarter_removal_quarter'] == '2021Q2'
    assert stats['min_quarter_removal_trades'] == 100
    assert stats['min_quarter_removal_net_share'] == pytest.approx(200.0 / 150.0)
    gates = evaluate_discovery_gates(
        'Q1', stats, timing_p=0.01, positive_neighbours=4)
    assert gates['gates']['a']['status'] == 'PASS'
    assert gates['gates']['b']['status'] == 'PASS'
    assert gates['gates']['e']['status'] == 'FAIL'
    assert gates['label'] == 'NOT SURVIVOR'
    assert gates['survivor'] is False


def test_discovery_gates_every_boundary_and_insufficient_label():
    from backend_nautilus.analysis.external_study.engine import (
        evaluate_discovery_gates,
    )

    stats = {
        'scored_trades': 80, 'net_mean_bps': 0.0001,
        'min_quarter_removal_mean_bps': 0.0001,
    }
    ok = evaluate_discovery_gates('Q1', stats, timing_p=0.05,
                                  positive_neighbours=3)
    assert ok['survivor'] is True
    assert all(g['status'] == 'PASS' for g in ok['gates'].values())

    q4ok = evaluate_discovery_gates(
        'Q4', {**stats, 'scored_trades': 60}, timing_p=0.05,
        positive_neighbours=3)
    assert q4ok['survivor'] is True
    q5ok = evaluate_discovery_gates(
        'Q5', {**stats, 'scored_trades': 60}, timing_p=0.05,
        positive_neighbours=3)
    assert q5ok['survivor'] is True

    cases = [
        ('Q1', 'a', {'stats': {**stats, 'scored_trades': 79}}),
        ('Q4', 'a', {'stats': {**stats, 'scored_trades': 59}}),
        ('Q5', 'a', {'stats': {**stats, 'scored_trades': 59}}),
        ('Q1', 'b', {'stats': {**stats, 'net_mean_bps': 0.0}}),
        ('Q1', 'c', {'timing_p': 0.0500001}),
        ('Q1', 'd', {'positive_neighbours': 2}),
        ('Q1', 'e', {'stats': {**stats,
                               'min_quarter_removal_mean_bps': 0.0}}),
        ('Q1', 'e', {'stats': {**stats,
                               'min_quarter_removal_mean_bps': None}}),
    ]
    for idea, key, kw in cases:
        base = {'stats': {**stats, **kw.get('stats', {})},
                'timing_p': 0.05, 'positive_neighbours': 3}
        base.update({k: v for k, v in kw.items() if k != 'stats'})
        res = evaluate_discovery_gates(idea, **base)
        assert res['survivor'] is False
        assert res['gates'][key]['status'] == 'FAIL'

    # Only gate (a) fails -> INSUFFICIENT DATA, still not survivor.
    for idea, score in (('Q1', 79), ('Q4', 59), ('Q5', 0)):
        res = evaluate_discovery_gates(
            idea, {**stats, 'scored_trades': score}, timing_p=0.01,
            positive_neighbours=4)
        assert res['survivor'] is False
        assert res['gates']['a']['status'] == 'FAIL'
        assert res['label'] == 'INSUFFICIENT DATA'
    other_fail = evaluate_discovery_gates(
        'Q1', {**stats, 'scored_trades': 79, 'net_mean_bps': 0.0},
        timing_p=0.01, positive_neighbours=4)
    assert other_fail['label'] != 'INSUFFICIENT DATA'
    assert other_fail['label'] == 'NOT SURVIVOR'


def _conf_record(**kw):
    base = {
        'stats': {
            'scored_trades': 60, 'net_mean_bps': 1.0,
            'min_quarter_removal_mean_bps': 0.5,
        },
        'timing_p': 0.005, 'bootstrap_p': 0.006,
        'positive_neighbours': 3, 'positive_years': 2,
    }
    for key, value in list(kw.items()):
        if key == 'stats':
            base['stats'] = {**base['stats'], **value}
        else:
            base[key] = value
    return base


def test_confirmation_gates_holm_with_four_spent_values_and_boundaries():
    from backend_nautilus.analysis.external_study.engine import (
        PREVIOUS_CONFIRMATION_P_VALUES, evaluate_confirmation_gates,
    )

    assert PREVIOUS_CONFIRMATION_P_VALUES == (0.07529, 0.2176,
                                              0.08529, 0.3228)
    ok = evaluate_confirmation_gates({'Q1': _conf_record()}, alpha=0.05)
    assert ok['holm_family_size'] == 6
    assert ok['ideas']['Q1']['verdict'] == 'CONFIRMED'
    assert all(g['status'] == 'PASS'
               for g in ok['ideas']['Q1']['gates'].values())

    # Family includes four spent previous-study p-values: p=.005,.015 would
    # pass if only two tests existed, but fails Holm rank 2 here.
    c_fail = evaluate_confirmation_gates(
        {'Q1': _conf_record(timing_p=0.005, bootstrap_p=0.015)}, alpha=0.05)
    assert c_fail['ideas']['Q1']['gates']['c']['status'] == 'FAIL'
    assert c_fail['ideas']['Q1']['verdict'] == 'NOT CONFIRMED'
    # Rank-1 boundary alpha/6 inclusive; slightly above fails.
    edge = 0.05 / 6.0
    pass_edge = evaluate_confirmation_gates(
        {'Q1': _conf_record(timing_p=edge, bootstrap_p=edge)}, alpha=0.05)
    assert pass_edge['ideas']['Q1']['gates']['c']['status'] == 'PASS'
    fail_edge = evaluate_confirmation_gates(
        {'Q1': _conf_record(timing_p=edge + 1e-12,
                            bootstrap_p=edge + 1e-12)}, alpha=0.05)
    assert fail_edge['ideas']['Q1']['gates']['c']['status'] == 'FAIL'
    # Missing p fails c.
    missing_p = evaluate_confirmation_gates(
        {'Q1': _conf_record(timing_p=None)}, alpha=0.05)
    assert missing_p['ideas']['Q1']['gates']['c']['status'] == 'FAIL'

    # 2 survivors -> family 4 + 2*2 = 8; both tiny p pairs pass c.
    two = evaluate_confirmation_gates(
        {'Q1': _conf_record(timing_p=0.001, bootstrap_p=0.002),
         'Q3': _conf_record(timing_p=0.0015, bootstrap_p=0.0025)},
        alpha=0.05)
    assert two['holm_family_size'] == 8
    assert two['ideas']['Q1']['gates']['c']['status'] == 'PASS'
    assert two['ideas']['Q3']['gates']['c']['status'] == 'PASS'

    # Every other gate boundary.
    for key, kw in [
        ('a', {'stats': {'scored_trades': 59}}),
        ('b', {'stats': {'net_mean_bps': 0.0}}),
        ('d', {'stats': {'min_quarter_removal_mean_bps': 0.0}}),
        ('e', {'positive_neighbours': 2}),
        ('f', {'positive_years': 1}),
    ]:
        bad = evaluate_confirmation_gates({'Q1': _conf_record(**kw)},
                                          alpha=0.05)
        assert bad['ideas']['Q1']['gates'][key]['status'] == 'FAIL'
        assert bad['ideas']['Q1']['verdict'] == 'NOT CONFIRMED'
    # Exact inclusive passes.
    assert evaluate_confirmation_gates(
        {'Q1': _conf_record(stats={'scored_trades': 60},
                            positive_neighbours=3, positive_years=2)},
        alpha=0.05)['ideas']['Q1']['verdict'] == 'CONFIRMED'


def test_discovery_survivors_recomputed_from_stored_five_gates():
    from backend_nautilus.analysis.external_study.engine import (
        recompute_discovery_survivors,
    )

    def gate(status):
        return {'status': status, 'requirement': 'x', 'observed': None}

    payload = {
        'stage': 'discovery', 'survivors': ['Q1'],
        'ideas': {
            'Q1': {'survivor': True, 'label': 'SURVIVOR',
                   'gates': {k: gate('PASS') for k in 'abcde'}},
            'Q2': {'survivor': False, 'label': 'NOT SURVIVOR',
                   'gates': {**{k: gate('PASS') for k in 'bcde'},
                             'a': gate('FAIL')}},
        },
    }
    assert recompute_discovery_survivors(payload) == ['Q1']
    tampered = json.loads(json.dumps(payload))
    tampered['survivors'] = ['Q1', 'Q2']
    with pytest.raises(ValueError):
        recompute_discovery_survivors(tampered)
    tampered = json.loads(json.dumps(payload))
    tampered['ideas']['Q1']['survivor'] = False
    with pytest.raises(ValueError):
        recompute_discovery_survivors(tampered)
    tampered = json.loads(json.dumps(payload))
    del tampered['ideas']['Q1']['gates']['e']
    with pytest.raises(ValueError):
        recompute_discovery_survivors(tampered)


# ------------------------------------------------------------------ loaders/artifacts/CLI


def test_cm_loader_parses_symbols_and_never_uses_post_expiry_rows(tmp_path):
    from backend_nautilus.analysis.external_study.inputs import load_cm_1h

    expiry = utc_ms(date(2021, 3, 26), 8)
    ts_before = utc_ms(date(2021, 3, 26), 7)
    ts_after = utc_ms(date(2021, 3, 26), 8)
    path = tmp_path / 'cm.parquet'
    pq.write_table(pa.table({
        'ts': pa.array([ts_before, ts_after, ts_before], type=pa.int64()),
        'open': pa.array([50000.0, 51000.0, 500.0], type=pa.float64()),
        'high': pa.array([50100.0, 51100.0, 501.0], type=pa.float64()),
        'low': pa.array([49900.0, 50900.0, 499.0], type=pa.float64()),
        'close': pa.array([50050.0, 51050.0, 500.5], type=pa.float64()),
        'volume': pa.array([10.0, 10.0, 10.0], type=pa.float64()),
        'symbol': pa.array(['BTCUSD_210326', 'BTCUSD_210326',
                            'BTCUSD_PERP'], type=pa.string()),
    }), path)
    market = load_cm_1h(path, cutoff_ms=utc_ms(date(2022, 1, 1)))
    contracts = {c.symbol: c for c in market.contracts}
    assert contracts['BTCUSD_210326'].expiry_ms == expiry
    assert contracts['BTCUSD_210326'].rows.get(ts_before) == pytest.approx(
        50050.0)
    assert contracts['BTCUSD_210326'].rows.get(ts_after) is None
    assert market.perp.rows.get(ts_before) == pytest.approx(500.5)


def test_spot_hour_with_truncated_close_time_is_invalid(tmp_path):
    from backend_nautilus.analysis.positioning_study.inputs import load_hourly

    open_bad = 1640318400000
    open_good = open_bad + MS_HOUR
    path = tmp_path / 'spot_truncated.parquet'
    opens = [open_bad, open_good]
    closes_time = [open_bad + 1594361, open_good + MS_HOUR - 1]
    pq.write_table(pa.table({
        'open_time': pa.array(opens, type=pa.int64()),
        'open': pa.array([100.0, 100.0], type=pa.float64()),
        'high': pa.array([101.0, 101.0], type=pa.float64()),
        'low': pa.array([99.0, 99.0], type=pa.float64()),
        'close': pa.array([100.5, 100.5], type=pa.float64()),
        'volume': pa.array([1.0, 1.0], type=pa.float64()),
        'close_time': pa.array(closes_time, type=pa.int64()),
        'quote_volume': pa.array([100.0, 100.0], type=pa.float64()),
        'trades': pa.array([10, 10], type=pa.int64()),
        'taker_buy_volume': pa.array([0.5, 0.5], type=pa.float64()),
        'taker_buy_quote_volume': pa.array([50.0, 50.0], type=pa.float64()),
    }), path)
    series = load_hourly(path, '--spot-1h-file', cutoff_ms=open_good + MS_DAY)
    assert [int(v) for v in series.open_time_ms] == opens
    assert bool(series.valid[0]) is False
    assert bool(series.valid[1]) is True


def test_external_report_artifacts_keep_prices_and_cost_columns(tmp_path):
    from backend_nautilus.analysis.external_study.models import (
        Config, StudyResult,
    )
    from backend_nautilus.analysis.external_study.report import write_outputs

    result = StudyResult(
        stage='discovery', config=Config(),
        gates_payload={'stage': 'discovery', 'ideas': {}},
        summary='# Summary\n',
        trades_rows=[{
            'stage': 'discovery', 'row_kind': 'trade', 'idea': 'Q1',
            'name': 'coinbase_premium', 'side': 1, 'status': 'scored',
            'entry_price': 101.5, 'exit_price': 110.25,
            'gross_bps': 862.0, 'net_bps': 800.0,
        }],
        per_year_rows=[{
            'stage': 'discovery', 'idea': 'Q1', 'name': 'coinbase_premium',
            'year': 2021, 'scored_trades': 10, 'net_mean_bps': 5.0,
            'net_11bps_mean_bps': 7.0, 'net_20bps_mean_bps': -2.0,
        }],
        neighbours_rows=[], null_rows=[], coverage_rows=[],
    )
    out = tmp_path / 'report'
    write_outputs(result, out)
    trades = (out / 'trades.csv').read_text(encoding='utf-8').splitlines()
    header = trades[0].split(',')
    row = trades[1].split(',')
    assert row[header.index('entry_price')] == '101.5'
    assert row[header.index('exit_price')] == '110.25'
    year_lines = (out / 'per_year.csv').read_text(
        encoding='utf-8').splitlines()
    yheader = year_lines[0].split(',')
    yrow = year_lines[1].split(',')
    assert 'net_11bps_mean_bps' in yheader
    assert 'net_20bps_mean_bps' in yheader
    assert yrow[yheader.index('net_11bps_mean_bps')] == '7'
    assert yrow[yheader.index('net_20bps_mean_bps')] == '-2'


def _write_empty_metrics(path: Path, extra_rows=()):
    ts = [r[0] for r in extra_rows]
    fields = {
        'ts': pa.array(ts, type=pa.int64()),
        'sum_open_interest': pa.array([r[1] for r in extra_rows],
                                      type=pa.float64()),
        'sum_open_interest_value': pa.array([r[2] for r in extra_rows],
                                            type=pa.float64()),
        'count_toptrader_long_short_ratio': pa.array(
            [r[3] for r in extra_rows], type=pa.float64()),
        'sum_toptrader_long_short_ratio': pa.array(
            [r[4] for r in extra_rows], type=pa.float64()),
        'count_long_short_ratio': pa.array([r[5] for r in extra_rows],
                                           type=pa.float64()),
        'sum_taker_long_short_vol_ratio': pa.array(
            [r[6] for r in extra_rows], type=pa.float64()),
    }
    pq.write_table(pa.table(fields), path)
    return path


def _write_empty_hourly(path: Path, extra_rows=()):
    ts = [r[0] for r in extra_rows]
    n = len(ts)
    vals = [r[1] for r in extra_rows]
    vols = [r[2] for r in extra_rows]
    takers = [r[3] for r in extra_rows]
    pq.write_table(pa.table({
        'open_time': pa.array(ts, type=pa.int64()),
        'open': pa.array(vals, type=pa.float64()),
        'high': pa.array(vals, type=pa.float64()),
        'low': pa.array(vals, type=pa.float64()),
        'close': pa.array(vals, type=pa.float64()),
        'volume': pa.array(vols, type=pa.float64()),
        'close_time': pa.array([t + MS_HOUR - 1 for t in ts],
                               type=pa.int64()),
        'quote_volume': pa.array(vols, type=pa.float64()),
        'trades': pa.array(np.zeros(n, dtype=np.int64), type=pa.int64()),
        'taker_buy_volume': pa.array(takers, type=pa.float64()),
        'taker_buy_quote_volume': pa.array(takers, type=pa.float64()),
    }), path)
    return path


def _write_external_fixture(root: Path, *, poison: bool):
    ext = root / 'external'
    ext.mkdir(parents=True, exist_ok=True)
    base_day = date(2023, 6, 1)
    base_hour = utc_ms(base_day, 0)
    base_price = 50000.0
    # Base rows before the discovery cutoff are identical in both fixtures.
    ts_list = [base_hour]
    prices = [base_price]
    if poison:
        poison_day = date(2024, 1, 2)
        ts_list.append(utc_ms(poison_day, 0))
        prices.append(9_999_999.0)
    pq.write_table(pa.table({
        'ts': pa.array(ts_list, type=pa.int64()),
        'low': pa.array([p - 1.0 for p in prices], type=pa.float64()),
        'high': pa.array([p + 1.0 for p in prices], type=pa.float64()),
        'open': pa.array(prices, type=pa.float64()),
        'close': pa.array(prices, type=pa.float64()),
        'volume': pa.array([1.0] * len(ts_list), type=pa.float64()),
    }), ext / 'coinbase_btcusd_1h.parquet')
    pq.write_table(pa.table({
        'ts': pa.array(ts_list, type=pa.int64()),
        'open': pa.array(prices, type=pa.float64()),
        'high': pa.array([p + 1.0 for p in prices], type=pa.float64()),
        'low': pa.array([p - 1.0 for p in prices], type=pa.float64()),
        'close': pa.array(prices, type=pa.float64()),
    }), ext / 'deribit_dvol_1h.parquet')
    pq.write_table(pa.table({
        'ts': pa.array(ts_list, type=pa.int64()),
        'open': pa.array(prices, type=pa.float64()),
        'high': pa.array([p + 1.0 for p in prices], type=pa.float64()),
        'low': pa.array([p - 1.0 for p in prices], type=pa.float64()),
        'close': pa.array(prices, type=pa.float64()),
        'volume': pa.array([1.0] * len(ts_list), type=pa.float64()),
        'symbol': pa.array(['BTCUSD_PERP'] * len(ts_list), type=pa.string()),
    }), ext / 'cm_btcusd_1h.parquet')
    pq.write_table(pa.table({
        'ts': pa.array(ts_list, type=pa.int64()),
        'usd_pegged': pa.array(prices, type=pa.float64()),
    }), ext / 'stablecoin_supply_1d.parquet')
    qts = [utc_ms(base_day, 14, 30),
           utc_ms(base_day + timedelta(days=1), 14, 30)]
    qprices = [base_price, base_price]
    if poison:
        poison_day = date(2024, 1, 2)
        qts.extend([utc_ms(poison_day, 14, 30),
                    utc_ms(poison_day + timedelta(days=1), 14, 30)])
        qprices.extend([9_999_999.0, 9_999_999.0])
    pq.write_table(pa.table({
        'ts': pa.array(qts, type=pa.int64()),
        'close': pa.array(qprices, type=pa.float64()),
        'adjclose': pa.array([qprices[0], qprices[1]] +
                             ([None, None] if poison else []),
                             type=pa.float64()),
    }), ext / 'qqq_1d.parquet')
    return ext


def _make_cli_fixture(tmp_path: Path, *, poison=False):
    data = tmp_path / 'data'
    (data / 'btcusdt' / 'klines_1m').mkdir(parents=True, exist_ok=True)
    extra = tmp_path / 'extra'
    extra.mkdir(exist_ok=True)
    spot_pre = tmp_path / 'spot_pre'
    spot_pre.mkdir(exist_ok=True)
    ext = _write_external_fixture(tmp_path, poison=poison)
    metrics = _write_empty_metrics(tmp_path / 'metrics.parquet')
    premium = _write_empty_hourly(tmp_path / 'premium.parquet')
    spot1h = _write_empty_hourly(tmp_path / 'spot1h.parquet')
    funding = tmp_path / 'funding.json'
    funding.write_text(json.dumps({
        'schema_version': 1,
        'rows': [[utc_ms(date(2021, 3, 1), 0), 0.0001]],
    }), encoding='utf-8')
    if poison:
        # Poison prices after discovery cutoff in a daily 1m file and post-
        # cutoff rows/columns of positioning inputs where filtered by loader.
        day = date(2024, 1, 2)
        day_ms = utc_ms(day, 0)
        rows = 1440
        ts = np.arange(rows, dtype=np.int64) * MS_MIN + day_ms
        open_p = np.full(rows, 9_999_999.0)
        flat = np.full(rows, 1.0)
        pq.write_table(pa.table({
            'open_time': pa.array(ts, type=pa.int64()),
            'open': pa.array(open_p, type=pa.float64()),
            'high': pa.array(open_p + 1.0, type=pa.float64()),
            'low': pa.array(open_p - 1.0, type=pa.float64()),
            'close': pa.array(open_p, type=pa.float64()),
            'volume': pa.array(flat, type=pa.float64()),
            'close_time': pa.array(ts + MS_MIN - 1, type=pa.int64()),
            'quote_volume': pa.array(flat, type=pa.float64()),
            'trades': pa.array(np.zeros(rows, dtype=np.int64), type=pa.int64()),
            'taker_buy_volume': pa.array(np.zeros(rows, dtype=np.float64), type=pa.float64()),
            'taker_buy_quote_volume': pa.array(np.zeros(rows, dtype=np.float64), type=pa.float64()),
        }), data / 'btcusdt' / 'klines_1m' / f'{day}.parquet')
    return {
        'data': data, 'extra': extra, 'spot_pre': spot_pre,
        'metrics': metrics, 'funding': funding, 'premium': premium,
        'spot1h': spot1h, 'external': ext,
    }


def _run_cli(args):
    cmd = [sys.executable, '-B', str(SCRIPT), *map(str, args)]
    return subprocess.run(cmd, cwd=str(ROOT), capture_output=True,
                          text=True, timeout=180)


def _discovery_args(fx, out):
    return [
        '--stage', 'discovery',
        '--data-dir', fx['data'],
        '--extra-klines-dir', fx['extra'],
        '--metrics-file', fx['metrics'],
        '--funding-file', fx['funding'],
        '--premium-file', fx['premium'],
        '--spot-1h-file', fx['spot1h'],
        '--spot-prehistory-dir', fx['spot_pre'],
        '--external-dir', fx['external'],
        '--output', out,
        '--bootstrap-draws', '16',
        '--timing-null-draws', '16',
    ]


def test_cli_determinism_poison_after_discovery_cutoff_and_refusals(tmp_path):
    fx = _make_cli_fixture(tmp_path, poison=False)
    out1 = tmp_path / 'out1'
    res1 = _run_cli(_discovery_args(fx, out1))
    assert res1.returncode == 0, res1.stderr
    assert res1.stdout.strip()
    artifact_names = ['SUMMARY.md', 'gates.json', 'trades.csv',
                      'per_year.csv', 'neighbours.csv', 'null.csv',
                      'coverage.csv']
    for name in artifact_names:
        assert (out1 / name).is_file()
    gates_doc = json.loads((out1 / 'gates.json').read_text(encoding='utf-8'))
    assert gates_doc['running_ideas_this_study'] == 5
    assert gates_doc['running_ideas_with_positioning_study'] == 11
    assert 'thousands of rule variants' in gates_doc['disclosure']
    summary_text = (out1 / 'SUMMARY.md').read_text(encoding='utf-8')
    assert '5 ideas here, 11 with the positioning study' in summary_text
    assert 'thousands of rule variants' in summary_text
    assert 'cumulative' not in summary_text.lower()

    out2 = tmp_path / 'out2'
    res2 = _run_cli(_discovery_args(fx, out2))
    assert res2.returncode == 0, res2.stderr
    for name in artifact_names:
        assert (out1 / name).read_bytes() == (out2 / name).read_bytes()

    fx_poison = _make_cli_fixture(tmp_path, poison=True)
    out3 = tmp_path / 'out3'
    res3 = _run_cli(_discovery_args(fx_poison, out3))
    assert res3.returncode == 0, res3.stderr
    for name in artifact_names:
        assert (out1 / name).read_bytes() == (out3 / name).read_bytes()

    # Discovery survivor list is recomputed from stored five gates; a fake
    # survivor with failing gates is refused (exit 2, empty stdout, no output).
    gates = json.loads((out1 / 'gates.json').read_text(encoding='utf-8'))
    assert gates['survivors'] == []
    gates_path = out1 / 'gates.json'
    tampered = json.loads(json.dumps(gates))
    tampered['survivors'] = ['Q1']
    tampered['ideas']['Q1']['survivor'] = True
    gates_path.write_text(json.dumps(tampered), encoding='utf-8')
    conf_out = tmp_path / 'conf_refused'
    conf_args = [
        '--stage', 'confirmation', '--discovery-dir', out1,
        '--data-dir', fx['data'], '--extra-klines-dir', fx['extra'],
        '--metrics-file', fx['metrics'], '--funding-file', fx['funding'],
        '--premium-file', fx['premium'], '--spot-1h-file', fx['spot1h'],
        '--spot-prehistory-dir', fx['spot_pre'],
        '--external-dir', fx['external'], '--output', conf_out,
        '--bootstrap-draws', '16', '--timing-null-draws', '16',
    ]
    refused = _run_cli(conf_args)
    assert refused.returncode == 2 and refused.stdout == ''
    assert not conf_out.exists()

    # Valid no-survivor discovery -> confirmation refused exit 2 no output.
    gates_path.write_text(json.dumps(gates), encoding='utf-8')
    no_surv = _run_cli(conf_args)
    assert no_surv.returncode == 2 and no_surv.stdout == ''
    assert not conf_out.exists()

    # Missing external file -> exit 2 empty stdout, no output directory.
    bad_ext = tmp_path / 'bad_ext'
    bad_ext.mkdir()
    for p in fx['external'].glob('*.parquet'):
        if p.name != 'qqq_1d.parquet':
            (bad_ext / p.name).write_bytes(p.read_bytes())
    bad_out = tmp_path / 'bad_out'
    args = _discovery_args(fx, bad_out)
    args[args.index('--external-dir') + 1] = bad_ext
    missing = _run_cli(args)
    assert missing.returncode == 2 and missing.stdout == ''
    assert not bad_out.exists()

    # Invalid schema in an external file -> exit 2 empty stdout no output.
    bad_ext2 = tmp_path / 'bad_ext2'
    bad_ext2.mkdir()
    for p in fx['external'].glob('*.parquet'):
        (bad_ext2 / p.name).write_bytes(p.read_bytes())
    pq.write_table(pa.table({'ts': pa.array([0], type=pa.int64())}),
                   bad_ext2 / 'stablecoin_supply_1d.parquet')
    bad_out2 = tmp_path / 'bad_out2'
    args2 = _discovery_args(fx, bad_out2)
    args2[args2.index('--external-dir') + 1] = bad_ext2
    bad_schema = _run_cli(args2)
    assert bad_schema.returncode == 2 and bad_schema.stdout == ''
    assert not bad_out2.exists()
