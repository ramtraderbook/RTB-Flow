"""T45/S31: a bar_close/maker entry filled while the user stream is deaf."""
from __future__ import annotations

import asyncio
import json

import pytest
from types import SimpleNamespace

import scripts.run_live_nautilus as runner
from backend_nautilus.live.user_stream import UserStreamWatcher
from backend_nautilus.signals.execution_config import ExecutionConfig
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests._t9_live_venue_double import B
from backend_nautilus.tests.test_t31_support import (
    make_t31_session,
    silence_with_watch,
    watch_poll,
)


def _bar_close(tmp_path, monkeypatch, direction="LONG", **kwargs):
    from backend_nautilus.tests import test_intrabar_partial_entries as H

    build = H._build
    monkeypatch.setattr(
        H, "_build", lambda *a, **k: build(*a, **{**k, "mode": "bar_close"}),
    )
    s, v, watcher, fake = make_t31_session(tmp_path, direction, cool=10**7, eo="market", **kwargs)
    assert not s._live_intrabar_protection_active()
    return s, v, watcher, fake


def _maker_timeout_one_second(s):
    for spec in s._strategies.values():
        spec.execution = ExecutionConfig(
            entry_order="limit", entry_offset_bps=1.0,
            entry_timeout_seconds=1,
        )


def _open_maker(s, v, t=1000):
    D.tick(s, v, t, 50_000.0)
    s._bridge._adapter.set("ohlcv_close", 50_000.0)
    s._evaluate(float(B + v.t))
    v.pump()


def _run(s, v, watcher, ms, px=50_000.0, dt=50):
    end = v.t + ms
    while v.t < end:
        watch_poll(v, watcher)
        D.tick(s, v, min(end, v.t + dt), px)


def _cash(v):
    return sum(
        (1 if o["S"] == "SELL" else -1) * q * px - q * px * .0005
        for _, _, o, q, px in v.trades
    )


def _booked(s):
    return sum(float(r.get("realized_pnl") or 0) for r in s.native_trade_history)


def test_maker_cancel_2011_asks_fill_protects_and_books(tmp_path, monkeypatch):
    s, v, watcher, fake = _bar_close(
        tmp_path, monkeypatch, entry=[(5, 0.1)],
    )
    _maker_timeout_one_second(s)
    # Accept reaches the strategy; the fill and expiry reports are lost.
    v.drop = lambda m: (
        m.get("e") == "ORDER_TRADE_UPDATE"
        and m.get("o", {}).get("c", "").endswith("-1")
        and m.get("o", {}).get("x") != "NEW"
    )
    _open_maker(s, v)
    _run(s, v, watcher, 3500)
    assert v.pos == pytest.approx(0.1)  # the venue filled it
    assert s._native_open_trade is not None, "the filled entry was not learned"
    assert s._current_position is not None
    assert v.stops() + 1e-9 >= abs(v.pos), v.reqt
    assert s._limit_entry is None


def test_maker_cancel_2011_for_canceled_order_frees_the_slot(tmp_path, monkeypatch):
    s, v, watcher, fake = _bar_close(
        tmp_path, monkeypatch, entry=[(999_999, 0.1)],
    )
    _maker_timeout_one_second(s)
    v.drop = lambda m: (
        m.get("e") == "ORDER_TRADE_UPDATE"
        and m.get("o", {}).get("c", "").endswith("-1")
    )
    _open_maker(s, v)
    v.run_to(v.t + 50)
    v.pump()
    entry = next(o for o in v.o.values() if not o["r"])
    # The venue dropped it before our timeout; no report is delivered.
    v.at(1800, lambda: entry.update(live=False))
    _run(s, v, watcher, 3500)
    assert v.pos == 0
    assert s._limit_entry is None
    assert s._check_maker_drain(at_replay_end=False) is None
    assert not s.native_trade_history


def test_maker_cancel_2011_retries_a_transient_lookup_with_backoff(
    tmp_path, monkeypatch,
):
    s, v, watcher, fake = _bar_close(
        tmp_path, monkeypatch, entry=[(5, 0.1)],
    )
    _maker_timeout_one_second(s)
    v.drop = lambda m: (
        m.get("e") == "ORDER_TRADE_UPDATE"
        and m.get("o", {}).get("c", "").endswith("-1")
        and m.get("o", {}).get("x") != "NEW"
    )
    _open_maker(s, v)
    original = v.query_order
    calls = []

    async def flaky(**k):
        calls.append(v.t)
        if len(calls) <= 2:
            raise TimeoutError("venue lookup failed")
        return await original(**k)

    v.query_order = flaky
    _run(s, v, watcher, 8000)
    assert len(calls) >= 3, calls
    assert calls[1] - calls[0] >= 1000, calls
    assert s._native_open_trade is not None
    assert v.pos == pytest.approx(0.1)
    assert v.stops() + 1e-9 >= abs(v.pos)
    assert s._current_position is not None


def test_watcher_does_not_count_a_dropped_trade_lite_as_order_seen():
    class Handle:
        def is_closed(self): return False
        def is_disconnecting(self): return False
        def is_reconnecting(self): return False
        def is_active(self): return True

    class Ws:
        _use_rest_listen_key = True
        _is_recovery_failed = False
        _subscription_id = "key0"
        _stream_client = Handle()

        def _handle_stream_message(self, raw):
            pass

    now = {"t": 10.0}
    watcher = UserStreamWatcher(
        Ws(), time_fn=lambda: now["t"], wall_fn=lambda: now["t"] * 1000.0,
        deaf_proof_s=0.5, ignore_trade_lite=True,
    )
    watcher.arm()
    assert watcher.is_alive()
    watcher.note_rest_order_status("O-1", "NEW")
    raw = json.dumps({
        "e": "TRADE_LITE", "E": 1, "T": 1, "s": "BTCUSDT", "c": "O-1",
        "S": "BUY", "q": "0.010", "p": "50000.0", "i": 1,
        "l": "0.010", "L": "50000.0", "t": 1, "m": True,
    }).encode()
    watcher.note_stream_message(raw)
    now["t"] += 0.6
    status = asyncio.run(watcher.poll_once())
    assert status["state"] == "down", status


def test_accepted_resting_entry_is_requeried_within_seconds_with_stream_deaf(
    tmp_path, monkeypatch,
):
    s, v, watcher, fake = _bar_close(
        tmp_path, monkeypatch, entry=[(3000, 0.1)],
    )
    _maker_timeout_one_second(s)
    for spec in s._strategies.values():
        spec.execution = ExecutionConfig(
            entry_order="limit", entry_offset_bps=1.0,
            entry_timeout_seconds=10,
        )
    reconciler = s._live_mass_status_reconciler
    reconciler._exposure_interval_ms = reconciler._interval_ms = 30_000.0
    v.drop = lambda m: True  # stream delivers nothing at all
    _open_maker(s, v)
    v.run_to(v.t + 50)
    v.pump()
    entry_cid = next(o["c"] for o in v.o.values() if not o["r"])
    # The stream is connected but silent and must not reopen.
    fake.allow_connect = lambda: False
    _run(s, v, watcher, 2500)
    assert not watcher.is_alive()
    before = v.req.get("query_entry", 0)
    queries = []
    original = v.query_order

    async def counting_query(**k):
        queries.append(v.t)
        return await original(**k)

    v.query_order = counting_query
    _run(s, v, watcher, 4500)
    assert len(queries) >= 2, queries
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(v.pos)
    assert v.pos == pytest.approx(0.1)
    assert v.stops() + 1e-9 >= abs(v.pos), v.reqt


def test_bar_close_market_entry_deaf_stream_seconds_without_stop(tmp_path, monkeypatch):
    s, v, watcher, fake = _bar_close(
        tmp_path, monkeypatch, entry=[(3000, 0.1)],
    )
    s._native_bracket_exits = True
    v.drop = lambda m: True
    _open_maker(s, v)
    _run(s, v, watcher, 8000)
    fills = [t for _tid, t, o, _q, _px in v.trades if not o["r"]]
    stops = [t for t, k, _c in v.reqt if k == "stop"]
    assert fills and stops, (fills, stops, v.reqt)
    gap = min(stops) - min(fills)
    print("T45_MARKET_NAKED_MS", gap)
    assert gap <= 2000, gap
    assert v.stops() + 1e-9 >= abs(v.pos)
    assert s._native_open_trade is not None
    assert v.pos == pytest.approx(0.1)


def test_bar_close_shutdown_refused_cancel_asks_protects_and_closes(tmp_path, monkeypatch):
    s, v, watcher, fake = _bar_close(
        tmp_path, monkeypatch, entry=[(5, 0.1)],
    )
    _maker_timeout_one_second(s)
    v.drop = lambda m: (
        m.get("e") == "ORDER_TRADE_UPDATE"
        and m.get("o", {}).get("c", "").endswith("-1")
        and m.get("o", {}).get("x") != "NEW"
    )
    _open_maker(s, v)
    # Venue lookups are unavailable while the cancel is refused.
    original_query = v.query_order

    async def unavailable(*a, **k):
        raise TimeoutError("venue lookup failed")

    v.query_order = unavailable
    _run(s, v, watcher, 1300)  # cancels at ~2.0 s, answers -2011
    assert v.pos == pytest.approx(0.1)
    # Venue comes back at shutdown; the session must ask and clean up.
    v.query_order = original_query
    s.stop()
    v.pump()
    _run(s, v, watcher, 9000)
    reason = runner._wait_for_shutdown_close_booking(s, wait_s=0)
    assert v.pos == 0 and not [o for o in v.o.values() if o["live"]], (
        v.pos, v.reqt, reason,
    )
    assert reason is None, (reason, v.reqt)
    assert _booked(s) == pytest.approx(_cash(v), abs=0.02)


# ── T45 round 2: dropped TRADE_LITE frames ask the venue, never book ──────


def _wire_dropped_trade_lite(s, watcher):
    watcher._ignore_trade_lite = True
    handler = getattr(s._live_mass_status_reconciler, "note_trade_lite", None)
    setattr(watcher, "_on_trade_lite", handler)


def _trade_lite(entry, qty, trade_id, price=50_000.0, t_ms=0):
    return dict(
        e="TRADE_LITE", E=B + t_ms, T=B + t_ms, s="BTCUSDT",
        c=entry["c"], S=entry["S"], q="%.3f" % entry["q"],
        p="%.1f" % (entry.get("p") or price), i=entry["oid"],
        l="%.3f" % qty, L="%.1f" % price, t=trade_id, m=True,
    )


def _schedule_dropped_frames(v, entry, plan, base_t, start_t):
    """plan: [(offset_ms_from_base, qty, trade_id)] -> schedule TRADE_LITE frames."""
    frames = []

    def schedule(offset_ms, qty, trade_id):
        target = base_t + offset_ms

        def send():
            frames.append(v.t)
            v.ws(_trade_lite(entry, qty, trade_id, t_ms=int(v.t)), dt=0)

        v.at(max(0, target - v.t), send)

    for offset_ms, qty, trade_id in plan:
        schedule(offset_ms, qty, trade_id)
    return frames


def test_run3_dropped_trade_lite_frames_find_fill_and_stop_now(tmp_path, monkeypatch):
    s, v, watcher, fake = _bar_close(
        tmp_path, monkeypatch,
        entry=[(1000, 0.049), (1550, 0.049), (1800, 0.002)],
    )
    for spec in s._strategies.values():
        spec.execution = ExecutionConfig(
            entry_order="limit", entry_offset_bps=1.0,
            entry_timeout_seconds=10,
        )
    _wire_dropped_trade_lite(s, watcher)
    created = {}
    original_new_order = v.new_order

    async def tracking_new_order(**k):
        created["t"] = v.t
        return await original_new_order(**k)

    v.new_order = tracking_new_order
    v.drop = lambda m: m.get("e") == "ORDER_TRADE_UPDATE"
    _open_maker(s, v)
    v.run_to(v.t + 50)
    v.pump()
    entry = next(o for o in v.o.values() if not o["r"])
    assert created["t"] <= v.t
    base = created["t"]
    # Run3 second entry: TRADE_LITE at +1103, +1647, +1905 ms from submit;
    # fills land ~130 ms earlier.  Scale to the simulated .1 BTC order.
    frames = _schedule_dropped_frames(
        v, entry,
        [(1132, 0.049, 101), (1682, 0.049, 102), (1932, 0.002, 103)],
        base, v.t,
    )
    queries = []
    original_query = v.query_order

    async def tracked_query(**k):
        queries.append(v.t)
        return await original_query(**k)

    v.query_order = tracked_query
    _run(s, v, watcher, 3000)
    assert len(frames) == 3, frames
    stops = [t for t, k, _c in v.reqt if k == "stop"]
    if queries and stops:
        print("T45_RUN3_STOP_GAP_MS", min(stops) - frames[0],
              "first_query_ms", min(q for q in queries if q >= frames[0]) - frames[0],
              "old_test_ms", 368, "old_run3_ms", 3100)
    assert queries, "no REST query was made for the dropped TRADE_LITE"
    first_query_after_frame = min(q for q in queries if q >= frames[0]) - frames[0]
    assert first_query_after_frame <= 150, (frames, queries)
    assert stops, v.reqt
    gap_ms = min(stops) - frames[0]
    assert gap_ms <= 500, (gap_ms, frames, queries, v.reqt)
    assert s._native_open_trade is not None
    assert v.pos == pytest.approx(0.1)
    assert v.stops() > 0, v.reqt
    assert any(k == "target" for _t, k, _c in v.reqt), v.reqt


def test_dropped_trade_lite_ten_slices_ask_now_and_once_more_after_last(
    tmp_path, monkeypatch,
):
    s, v, watcher, fake = _bar_close(
        tmp_path, monkeypatch,
        entry=[(1000 + i * 80, 0.01) for i in range(10)],
    )
    for spec in s._strategies.values():
        spec.execution = ExecutionConfig(
            entry_order="limit", entry_offset_bps=1.0,
            entry_timeout_seconds=10,
        )
    watcher._deaf_proof_s = 60.0
    _wire_dropped_trade_lite(s, watcher)
    created = {}
    original_new_order = v.new_order

    async def tracking_new_order(**k):
        created["t"] = v.t
        return await original_new_order(**k)

    v.new_order = tracking_new_order
    v.drop = lambda m: m.get("e") == "ORDER_TRADE_UPDATE"
    _open_maker(s, v)
    v.run_to(v.t + 50)
    v.pump()
    entry = next(o for o in v.o.values() if not o["r"])
    base = created["t"]
    plan = [(1100 + i * 80, 0.01, 200 + i) for i in range(10)]
    plan.insert(1, (1140, 0.01, 200))  # duplicate trade id must not ask again
    frames = _schedule_dropped_frames(v, entry, plan, base, v.t)
    queries = []
    original_query = v.query_order

    async def tracked_query(**k):
        if k.get("orig_client_order_id") == entry["c"]:
            queries.append(v.t)
        return await original_query(**k)

    v.query_order = tracked_query
    _run(s, v, watcher, 2900)
    assert len(frames) == 11, frames
    assert queries, "ten slices made no query"
    assert 0 <= queries[0] - frames[0] <= 150, (frames, queries)
    assert len(queries) == 2, (frames, queries)
    assert queries[1] >= frames[-1], (frames, queries)
    # The trailing answer also catches all slices; no fill came from a frame.
    _run(s, v, watcher, 800)
    assert v.pos == pytest.approx(0.1)
    assert s._native_open_trade is not None
    assert float(s._native_open_trade["entry_quantity"]) == pytest.approx(0.1)
    assert v.stops() > 0, v.reqt


@pytest.mark.parametrize("kind", ["stop_loss", "take_profit_1"])
def test_dropped_trade_lite_for_reduce_only_order_asks_mass_status_now(
    tmp_path, monkeypatch, kind,
):
    s, v, watcher, fake = _bar_close(
        tmp_path, monkeypatch, entry=[(5, 0.1)],
    )
    s._native_bracket_exits = True
    _open_maker(s, v)
    _run(s, v, watcher, 500)
    assert abs(v.pos) == pytest.approx(0.1)
    target = next(
        o for o in s.cache.orders_open()
        if kind.replace("_", ":") in [str(t) for t in (o.tags or ())]
        or ("RTB-LEG:" + kind) in [str(t) for t in (o.tags or ())]
    )
    cid = str(target.client_order_id)
    _wire_dropped_trade_lite(s, watcher)
    reconciler = s._live_mass_status_reconciler
    entry_queries = []
    original_now = reconciler.query_entry_now

    def spy_now(c):
        entry_queries.append(str(c))
        return original_now(c)

    reconciler.query_entry_now = spy_now
    before_reads = v.position_queries
    before_trades = len(v.trades)
    o = next(o for o in v.o.values() if o["c"] == cid)
    v.ws(dict(
        e="TRADE_LITE", E=B + v.t + 1, T=B + v.t + 1, s="BTCUSDT",
        c=cid, S=o["S"], q="%.3f" % o["q"], p="%.1f" % (o.get("p") or 0),
        i=o.get("oid") or o.get("aid") or 0, l="%.3f" % o["q"],
        L="50000.0", t=777, m=True,
    ), dt=1)
    _run(s, v, watcher, 200)
    assert cid not in entry_queries
    assert v.position_queries > before_reads, (before_reads, v.position_queries, v.reqt)
    assert len(v.trades) == before_trades
    assert abs(v.pos) == pytest.approx(0.1)


@pytest.mark.parametrize("order", ["frame_first", "event_first"])
def test_healthy_stream_frame_and_order_update_no_double_fill_or_extra_queries(
    tmp_path, monkeypatch, order,
):
    s, v, watcher, fake = _bar_close(
        tmp_path, monkeypatch, entry=[(200, 0.1)],
    )
    _wire_dropped_trade_lite(s, watcher)
    created = {}
    original_new_order = v.new_order

    async def tracking_new_order(**k):
        created["t"] = v.t
        return await original_new_order(**k)

    v.new_order = tracking_new_order
    frames = []

    def send_frame(entry, tid):
        frames.append(v.t)
        v.ws(_trade_lite(entry, 0.1, tid, t_ms=int(v.t)), dt=0)

    original_otu = v.otu

    def delayed_or_normal_otu(o, x, X, l=0.0, L=0.0, t=0, dt=1):
        if order == "frame_first" and x == "TRADE":
            dt += 200
        return original_otu(o, x, X, l, L, t, dt=dt)

    v.otu = delayed_or_normal_otu
    _open_maker(s, v)
    v.run_to(v.t + 50)
    v.pump()
    entry = next(o for o in v.o.values() if not o["r"])
    base = created["t"]
    offset = base + (220 if order == "frame_first" else 400)
    v.at(max(0, offset - v.t), lambda: send_frame(entry, 301))
    queries = []
    original_query = v.query_order

    async def tracked_query(**k):
        queries.append(v.t)
        return await original_query(**k)

    v.query_order = tracked_query
    _run(s, v, watcher, 600)
    assert v.pos == pytest.approx(0.1), (v.pos, v.trades)
    entry_rows = [r for r in s.native_trade_history if r.get("status") == "OPEN"]
    assert len(entry_rows) == 1, s.native_trade_history
    assert entry_rows[0]["entry_quantity"] == pytest.approx(0.1)
    assert len(v.trades) == 1
    if order == "event_first":
        assert queries == [], queries
    else:
        assert len(queries) <= 1, queries


def test_runner_wires_dropped_trade_lite_callback_for_real_lanes(monkeypatch):
    import scripts.run_live_nautilus as live
    from backend_nautilus.live import position_net

    monkeypatch.setattr(position_net, "install_position_net", lambda *a, **k: None)

    class Loop:
        def call_soon_threadsafe(self, fn, *a):
            fn(*a)

    class Ws:
        _use_rest_listen_key = True
        _is_recovery_failed = False
        _subscription_id = "key0"
        _stream_client = SimpleNamespace(
            is_closed=lambda: False, is_disconnecting=lambda: False,
            is_reconnecting=lambda: False, is_active=lambda: True,
        )
        _on_resubscribe = None

        def _handle_stream_message(self, raw):
            pass

    strategy = SimpleNamespace(_live_status_poll_now=None)
    client = SimpleNamespace(_ws_client=Ws(), _use_trade_lite=False)
    node = SimpleNamespace(get_event_loop=lambda: Loop())
    log = SimpleNamespace(info=lambda *a, **k: None)
    watcher = live._install_user_stream_watch(strategy, node, [client], log)
    assert watcher is strategy._live_user_stream_watcher
    assert watcher._ignore_trade_lite is True
    seen = []
    strategy._live_mass_status_reconciler = SimpleNamespace(
        note_trade_lite=lambda cid, tid: seen.append((cid, tid)),
    )
    watcher._on_trade_lite("O-1", "7")
    assert seen == [("O-1", "7")]
