"""Spec: odd/tasks/issue-270-volume-profile-history.md — S1, S2, S3.

Pure seed helpers for VolumeProfileActor: current calendar bar from closed 1m
klines, naked VPOC reconstruction with the tracker's order of operations, and
the daily refresh windows for the 1M/6M/1Y kline profiles. Every helper must
ignore data at/after the reference instant (no lookahead).
"""
from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd

from backend_nautilus.indicators.general.volume_profile import (
    MAX_NAKED_VPOCS,
    TICK_SIZE,
    NakedVPOCTracker,
)
from backend_nautilus.indicators.general.volume_profile_history import (
    bar_start_ms,
    current_bar_klines,
    daily_refresh_windows,
    naked_vpoc_history,
)

MIN = 60_000
H = 3_600_000
DAY = 86_400_000


def _ms(y, m, d, hh=0, mm=0):
    return int(datetime(y, m, d, hh, mm, tzinfo=timezone.utc).timestamp() * 1000)


def _df(rows):
    return pd.DataFrame(rows, columns=["open_time", "open", "high", "low", "close", "volume"])


def _flat(start_ms, minutes, price, vol=1.0):
    """1m klines with high=low=close=price."""
    return [[start_ms + i * MIN, price, price, price, price, vol] for i in range(minutes)]


TOL = NakedVPOCTracker()._get_tolerance


def test_bar_start_calendar_boundaries():
    t = _ms(2025, 11, 2, 13, 37)  # Sunday
    assert bar_start_ms("4h", t) == _ms(2025, 11, 2, 12)
    assert bar_start_ms("1D", t) == _ms(2025, 11, 2)
    assert bar_start_ms("1W", t) == _ms(2025, 10, 27)  # Monday
    assert bar_start_ms("1W", _ms(2026, 4, 1)) == _ms(2026, 3, 30)


def test_current_bar_uses_only_closed_klines_of_the_calendar_bar():
    ref = _ms(2026, 4, 1, 13, 0)  # Wednesday 13:00
    rows = []
    rows += _flat(_ms(2026, 3, 29, 20), 60, 70_000.0)   # previous week (Sunday) -> never
    rows += _flat(_ms(2026, 3, 31, 23), 60, 71_000.0)   # yesterday -> 1W only
    rows += _flat(_ms(2026, 4, 1, 11), 60, 72_000.0)    # today, previous 4h bar -> 1D, 1W
    rows += _flat(_ms(2026, 4, 1, 12), 60, 73_000.0)    # current 4h bar -> all
    rows += _flat(ref, 30, 99_000.0)                    # at/after ref -> never (forming / future)
    out = current_bar_klines(_df(rows), ref)
    prices = {tf: sorted({k["close"] for k in ks}) for tf, ks in out.items()}
    assert prices["4h"] == [73_000.0]
    assert prices["1D"] == [72_000.0, 73_000.0]
    assert prices["1W"] == [71_000.0, 72_000.0, 73_000.0]
    assert all(k["timestamp"] < ref for ks in out.values() for k in ks)


def test_current_bar_empty_when_reference_is_the_bar_start():
    ref = _ms(2025, 11, 2)
    out = current_bar_klines(_df(_flat(ref - 60 * MIN, 60, 70_000.0)), ref)
    assert out["4h"] == [] and out["1D"] == []
    assert len(out["1W"]) == 60  # week started Monday 2025-10-27


def _daily_rows(day_ms, vpoc, low, high, minutes=1440):
    """A day whose VPOC bin is `vpoc` (most volume) with range [low, high]."""
    rows = _flat(day_ms, minutes - 2, vpoc, vol=5.0)
    rows.append([day_ms + (minutes - 2) * MIN, low, low, low, low, 0.1])
    rows.append([day_ms + (minutes - 1) * MIN, high, high, high, high, 0.1])
    return rows


def test_naked_daily_vpocs_follow_touch_then_add_order_and_ignore_future():
    d0 = _ms(2026, 3, 1)
    rows = []
    rows += _daily_rows(d0, 70_000.0, 69_900.0, 70_100.0)            # VPOC A = 70,000
    rows += _daily_rows(d0 + DAY, 71_000.0, 70_500.0, 71_500.0)      # VPOC B = 71,000; A not touched
    rows += _daily_rows(d0 + 2 * DAY, 72_000.0, 70_995.0, 72_500.0)  # a minute trades 70,995: touches B; VPOC C = 72,000
    ref = d0 + 3 * DAY
    rows += _daily_rows(ref, 80_000.0, 69_000.0, 81_000.0)           # after ref: would touch all
    hist = naked_vpoc_history(_df(rows), ref, tick=TICK_SIZE, caps=MAX_NAKED_VPOCS, tolerance=TOL)
    assert [v["price"] for v in hist["daily"]] == [70_000.0, 72_000.0]
    assert [v["date_formed"] for v in hist["daily"]] == ["2026-03-01", "2026-03-03"]
    assert all(v["timeframe"] == "1D" for v in hist["daily"])


def test_naked_fifo_cap_and_incomplete_periods():
    d0 = _ms(2026, 1, 1)
    rows = []
    n = MAX_NAKED_VPOCS["daily"] + 3
    for i in range(n):  # rising market, never revisits: every VPOC stays naked
        p = 50_000.0 + i * 1_000.0
        rows += _daily_rows(d0 + i * DAY, p, p - 100.0, p + 100.0)
    rows += _flat(d0 + n * DAY, 600, 200_000.0)  # incomplete day: no VPOC
    ref = d0 + (n + 1) * DAY
    hist = naked_vpoc_history(_df(rows), ref, tick=TICK_SIZE, caps=MAX_NAKED_VPOCS, tolerance=TOL)
    prices = [v["price"] for v in hist["daily"]]
    assert len(prices) == MAX_NAKED_VPOCS["daily"]
    assert prices[0] == 50_000.0 + 3 * 1_000.0 and prices[-1] == 50_000.0 + (n - 1) * 1_000.0
    assert 200_000.0 not in prices


def test_current_open_period_touches_remove_but_do_not_add():
    d0 = _ms(2026, 3, 1)
    rows = _daily_rows(d0, 70_000.0, 69_900.0, 70_100.0)
    ref = d0 + DAY + 6 * H
    rows += _flat(d0 + DAY, 6 * 60, 70_000.0)  # current day so far trades at A
    hist = naked_vpoc_history(_df(rows), ref, tick=TICK_SIZE, caps=MAX_NAKED_VPOCS, tolerance=TOL)
    assert hist["daily"] == []


def test_daily_refresh_windows_are_closed_before_the_day():
    day = _ms(2026, 4, 1)
    h = [{"timestamp": day - (800 - i) * H} for i in range(800)] + [{"timestamp": day}, {"timestamp": day + H}]
    d = [{"timestamp": day - 3 * DAY}, {"timestamp": day - DAY}, {"timestamp": day}]
    k1h, k1d = daily_refresh_windows(h, d, day)
    assert len(k1h) == 720 and k1h[-1]["timestamp"] == day - H
    assert [b["timestamp"] for b in k1d] == [day - 3 * DAY, day - DAY]


def test_helpers_tolerate_missing_data():
    assert current_bar_klines(None, _ms(2026, 1, 1)) == {"4h": [], "1D": [], "1W": []}
    assert naked_vpoc_history(None, _ms(2026, 1, 1), tick=TICK_SIZE, caps=MAX_NAKED_VPOCS, tolerance=TOL) == {
        "4h": [], "daily": [], "weekly": []}


# ── Actor wiring (S1–S3) with synthetic data, no parquet ───────────────────────

def _synthetic_minutes(first_ms, last_ms):
    """1m klines with a slow deterministic walk; volume peaks once per day."""
    rows = []
    t = first_ms
    while t < last_ms:
        i = (t - first_ms) // MIN
        p = 60_000.0 + (i % 5_000) * 2.0
        vol = 5.0 if (t % DAY) // MIN == 600 else 1.0
        rows.append([t, p, p + 5, p - 5, p, vol])
        t += MIN
    return _df(rows)


def _hourly(df):
    d = df.copy()
    d["b"] = d["open_time"] // H
    g = d.groupby("b").agg(high=("high", "max"), low=("low", "min"), close=("close", "last"), volume=("volume", "sum"))
    return [{"high": float(r.high), "low": float(r.low), "close": float(r.close), "volume": float(r.volume),
             "timestamp": int(b * H)} for b, r in g.iterrows()]


def _daily(df):
    d = df.copy()
    d["b"] = d["open_time"] // DAY
    g = d.groupby("b").agg(high=("high", "max"), low=("low", "min"), close=("close", "last"), volume=("volume", "sum"))
    return [{"high": float(r.high), "low": float(r.low), "close": float(r.close), "volume": float(r.volume),
             "timestamp": int(b * DAY)} for b, r in g.iterrows()]


def test_actor_seeds_calendar_bars_naked_history_and_refreshes_from_trades(monkeypatch):
    """S1-S3 + JD-A-002: the actor never loads data at/after its start; after the
    start, 1h/1d bars are built from its own trades and the 1M/6M/1Y profiles
    refresh from them at each UTC daily close (same path in replay and live)."""
    import pytest

    pytest.importorskip("nautilus_trader")
    import backend_nautilus.indicators.general.volume_profile_actor as vpa
    from backend_nautilus.indicators.general.volume_profile import VolumeProfileCalculator
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.tests.test_volume_profile_parity import _make_actor, _make_trade_tick

    ref = _ms(2026, 4, 1, 0)  # Wednesday
    df = _synthetic_minutes(ref - 40 * DAY, ref + 3 * DAY)  # FUTURE rows exist on "disk"
    requested = []

    def _1m(data_dir, replay_start_ms, *a, **k):
        requested.append(replay_start_ms)
        return df[df["open_time"] < replay_start_ms]

    def _h(data_dir, replay_start_ms, *a, **k):
        requested.append(replay_start_ms)
        return [b for b in _hourly(df) if b["timestamp"] + H <= replay_start_ms]

    def _d(data_dir, replay_start_ms, *a, **k):
        requested.append(replay_start_ms)
        return [b for b in _daily(df) if b["timestamp"] + DAY <= replay_start_ms]

    monkeypatch.setattr(vpa, "load_klines_1m_df", _1m)
    monkeypatch.setattr(vpa, "aggregate_klines_1h", _h)
    monkeypatch.setattr(vpa, "aggregate_klines_1d", _d)

    actor = _make_actor(RegistryAdapter(), replay_start_ms=ref, data_dir=__import__("pathlib").Path("unused"))
    assert requested and max(requested) <= ref, f"loaded data beyond the start: {requested}"
    calc = actor._calc
    # S1: 4h/1D bars start at ref (empty); 1W = Monday..Tuesday closed minutes only
    assert calc._trade_calcs["4h"].compute() == {} and calc._trade_calcs["1D"].compute() == {}
    assert calc._bar_starts["1W"] == _ms(2026, 3, 30)
    # S3: naked history seeded only from data before ref
    naked = calc._naked.get_all_by_category()
    hist = naked_vpoc_history(df, ref, tick=TICK_SIZE, caps=MAX_NAKED_VPOCS, tolerance=TOL)
    assert {c: naked[c] for c in hist} == hist and naked["monthly"] == [] and hist["daily"]
    # S2: trades of day ref build an hourly + daily bar; next day refreshes from them
    for i, px in enumerate((70_000.0, 70_500.0, 69_500.0, 70_100.0)):
        actor.on_trade_tick(_make_trade_tick(px, 1.0, False, (ref + i * H + 1_000) * 1_000_000))
    assert actor._refreshed_day_ms == ref
    actor.on_trade_tick(_make_trade_tick(70_200.0, 1.0, False, (ref + DAY + 1_000) * 1_000_000))
    assert actor._refreshed_day_ms == ref + DAY
    day_bar = actor._bars_1d[-1]
    assert day_bar["timestamp"] == ref and (day_bar["high"], day_bar["low"], day_bar["close"], day_bar["volume"]) == (70_500.0, 69_500.0, 70_100.0, 4.0)
    assert [b["timestamp"] for b in actor._bars_1h[-4:]] == [ref + i * H for i in range(4)]
    m = VolumeProfileCalculator()
    k1h, k1d = daily_refresh_windows(actor._bars_1h, actor._bars_1d, ref + DAY)
    m.update_from_klines_1d(k1d)
    m.update_from_klines_1h(k1h)
    for tf in ("1M", "6M", "1Y"):
        assert calc._kline_calcs[tf].get_current() == m._kline_calcs[tf].get_current(), tf


def test_forming_minute_is_never_used_when_start_is_not_minute_aligned():
    """JD-A-001: a start at 00:00:30 must not see the 00:00 candle (closes at 00:01)."""
    d0 = _ms(2026, 3, 1)
    rows = _daily_rows(d0, 70_000.0, 69_990.0, 70_010.0)
    ref = d0 + DAY + 30_000
    rows += [[d0 + DAY, 70_000.0, 70_000.0, 70_000.0, 70_000.0, 1.0]]  # forming minute touches A
    out = current_bar_klines(_df(rows), ref)
    assert out["4h"] == [] and out["1D"] == []
    hist = naked_vpoc_history(_df(rows), ref, tick=TICK_SIZE, caps=MAX_NAKED_VPOCS, tolerance=TOL)
    assert [v["price"] for v in hist["daily"]] == [70_000.0]


def test_price_gaps_between_minutes_are_not_touches():
    """JD-A-003: day 2 trades 69,000 then 71,000 without ever trading 70,000."""
    d0 = _ms(2026, 3, 1)
    rows = _daily_rows(d0, 70_000.0, 69_990.0, 70_010.0)
    rows += _flat(d0 + DAY, 720, 69_000.0) + _flat(d0 + DAY + 720 * MIN, 720, 71_000.0)
    ref = d0 + 2 * DAY
    hist = naked_vpoc_history(_df(rows), ref, tick=TICK_SIZE, caps=MAX_NAKED_VPOCS, tolerance=TOL)
    assert 70_000.0 in [v["price"] for v in hist["daily"]]
    from backend_nautilus.indicators.orderflow.footprint import TICK_SIZE as FP_TICK
    from backend_nautilus.indicators.orderflow.footprint import NakedVPOCTracker as FPTracker
    from backend_nautilus.indicators.orderflow.footprint_history import seed_footprint_naked

    tr = FPTracker(max_history=50, touch_tolerance_pct=0.05)
    seed_footprint_naked(tr, _df(rows), ref, timeframes={"1D": 86_400}, tick=FP_TICK)
    assert 70_000.0 in [v["price"] for v in tr.get_naked_vpocs("1D", max_distance_pct=0)]


def test_footprint_keeps_long_lived_naked_levels_beyond_any_lookback():
    """JD-A-004: an untouched 5m VPOC from 16 days ago stays naked (no fixed lookback)."""
    from backend_nautilus.indicators.orderflow.footprint import TICK_SIZE as FP_TICK
    from backend_nautilus.indicators.orderflow.footprint import NakedVPOCTracker as FPTracker
    from backend_nautilus.indicators.orderflow.footprint_history import seed_footprint_naked

    d0 = _ms(2026, 3, 1)
    rows = _flat(d0, 5, 70_000.0) + _flat(d0 + 5 * MIN, 16 * 1440 - 5, 71_000.0)
    ref = d0 + 16 * DAY
    tr = FPTracker(max_history=50, touch_tolerance_pct=0.05)
    seed_footprint_naked(tr, _df(rows), ref, timeframes={"5m": 300}, tick=FP_TICK)
    old = [v for v in tr.get_naked_vpocs("5m", max_distance_pct=0) if v["price"] == 70_000.0]
    assert old and old[0]["bars_ago"] == 16 * 288


# ── Footprint naked VPOC history (S3) ──────────────────────────────────────────

def test_footprint_naked_history_uses_tracker_order_and_ignores_future():
    from backend_nautilus.indicators.orderflow.footprint import TICK_SIZE as FP_TICK
    from backend_nautilus.indicators.orderflow.footprint import NakedVPOCTracker as FPTracker
    from backend_nautilus.indicators.orderflow.footprint_history import seed_footprint_naked

    d0 = _ms(2026, 3, 1)
    rows = []
    rows += _daily_rows(d0, 70_000.0, 69_990.0, 70_010.0)            # A
    rows += _daily_rows(d0 + DAY, 71_000.0, 70_990.0, 71_010.0)      # B (A untouched)
    rows += _daily_rows(d0 + 2 * DAY, 72_000.0, 70_995.0, 72_010.0)  # touches B; C
    ref = d0 + 3 * DAY
    rows += _daily_rows(ref, 80_000.0, 60_000.0, 90_000.0)           # future: must be ignored
    tracker = FPTracker(max_history=50, touch_tolerance_pct=0.05)
    counts = seed_footprint_naked(tracker, _df(rows), ref, timeframes={"1D": 86_400}, tick=FP_TICK)
    naked = tracker.get_naked_vpocs("1D", max_distance_pct=0)
    assert [v["price"] for v in naked] == [70_000.0, 72_000.0]
    assert counts["1D"] == 2
    assert [v["bars_ago"] for v in naked] == [3, 1]  # increment after each close, like close_period
    assert all(v["bar_close_time"] <= datetime.fromtimestamp(ref / 1000, tz=timezone.utc) for v in naked)


def test_footprint_incomplete_traded_bar_still_advances_bars_ago():
    """Review advisory R3-fp-bars-ago-skips: like live close_period, a traded bar
    increments bars_ago even when its 1m data is too sparse to add its VPOC."""
    from backend_nautilus.indicators.orderflow.footprint import TICK_SIZE as FP_TICK
    from backend_nautilus.indicators.orderflow.footprint import NakedVPOCTracker as FPTracker
    from backend_nautilus.indicators.orderflow.footprint_history import seed_footprint_naked

    d0 = _ms(2026, 3, 1)
    rows = _daily_rows(d0, 70_000.0, 69_990.0, 70_010.0)
    rows += _flat(d0 + DAY, 600, 75_000.0)  # incomplete day: no VPOC added, bar still counted
    ref = d0 + 2 * DAY
    tr = FPTracker(max_history=50, touch_tolerance_pct=0.05)
    seed_footprint_naked(tr, _df(rows), ref, timeframes={"1D": 86_400}, tick=FP_TICK)
    naked = tr.get_naked_vpocs("1D", max_distance_pct=0)
    assert [(v["price"], v["bars_ago"]) for v in naked] == [(70_000.0, 2)]
