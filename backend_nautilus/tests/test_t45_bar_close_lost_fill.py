"""T45/S31: a bar_close/maker entry filled while the user stream is deaf."""
from __future__ import annotations

import asyncio
import json

import pytest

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
