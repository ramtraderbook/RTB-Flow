"""Seventh verifier round (target: backend_nautilus/tests/). S6, S19, S20: reconnect, lost entry reports, stale answers, activity during a repair."""
import json

import msgspec
import pytest

from backend_nautilus.signals.exit_manager import ExitSignal
from backend_nautilus.tests import _t9_live_venue_double as D

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


def _make(tmp_path, direction, **k):
    D.EXQ.clear()
    s, v = D.make(tmp_path, direction, **k)
    v.sign, v.due = (1 if direction == "LONG" else -1), 2_000
    return s, v


def _run(s, v, until, px=50_000.0, dt=100, cb=None):
    """Ticks plus Nautilus' stock in-flight order check (2 s), which production keeps on."""
    def step(t):
        if v.t >= v.due + 2_000:
            v.due = v.t
            v.loop.create_task(v.ee._check_inflight_orders())
            for _ in range(6):
                v.pump()
        if cb:
            cb(t)
    D.run(s, v, v.t, until, px, dt, step)


def _open(tmp_path, direction, until=12_000):
    s, v = _make(tmp_path, direction)
    D.enter(s, v)
    _run(s, v, until, dt=50)
    return s, v


def _close(s, v):
    s._submit_native_exit(ExitSignal("max_hold_time", v.px), v.px, D.B + v.t)
    v.pump()


def _stop(v):
    return next(o for o in v.o.values() if o.get("algo") and o["live"])


def _invented(v):
    return [str(o.client_order_id) for o in v.cache.orders()
            if str(o.strategy_id) == "EXTERNAL" or str(o.client_order_id).startswith("RTB-RECON-POS-")]


@DIRS
def test_reconnect_with_a_healthy_position_creates_nothing(tmp_path, direction):  # Z1 / S19
    s, v = _open(tmp_path, direction)
    v.reconnect()
    _run(s, v, 25_000)
    assert not _invented(v)
    assert all(str(p.strategy_id) != "EXTERNAL" for p in v.cache.positions())


@DIRS
@pytest.mark.parametrize("exit_by", ["stop", "targets"])
def test_entry_with_lost_reports_exits_cleanly(tmp_path, direction, exit_by):  # Z2 / S6
    s, v = _make(tmp_path, direction)
    D.tick(s, v, 11_000, 50_000.0)
    v.drop = lambda m: m["e"] == "ORDER_TRADE_UPDATE" and not m["o"]["R"]
    D.enter(s, v, 12_000)
    _run(s, v, 27_000, dt=50)
    v.drop = None
    assert abs(v.pos) == pytest.approx(.1)
    _run(s, v, 27_500, 50_000.0 + v.sign * (-300 if exit_by == "stop" else 1_200), 50)
    _run(s, v, 70_000, v.px)
    assert v.pos == 0 and not D.problems(s, v)


@DIRS
def test_empty_position_answers_never_remove_a_live_stop(tmp_path, direction):  # Z3 / S19
    s, v = _open(tmp_path, direction)
    query = v.query_futures_position_risk

    async def empty(symbol=None, **k):
        return [] if 20_000 <= v.t <= 25_000 else await query(symbol)
    v.query_futures_position_risk = empty
    _run(s, v, 32_000, dt=50)
    assert v.stops() + 1e-9 >= abs(v.pos) and not _invented(v)


@DIRS
def test_a_close_during_a_repair_invents_no_position(tmp_path, direction):  # Z4 / S19
    s, v = _open(tmp_path, direction)
    _stop(v)["live"] = False  # its report is lost
    query, calls = v.query_algo_order, []

    async def slow(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            v.at(150, lambda: _close(s, v))
        gate = v.loop.create_future()
        v.at(300, lambda: (gate.set_result(None), v.pump()))
        await gate
        return await query(*a, **k)
    v.query_algo_order = slow
    _run(s, v, 45_000, dt=50)
    assert calls and v.pos == 0 and not _invented(v)
    assert v.req["close"] <= 3, v.req


@DIRS
def test_held_finished_is_released_on_the_event_loop(tmp_path, direction, monkeypatch):  # Z5 / S20
    """LiveClock runs alert callbacks on its own thread: the release must be handed to the loop."""
    s, v = _open(tmp_path, direction, 2_600)
    scheduled = []
    monkeypatch.setattr(v.loop, "call_soon_threadsafe",
                        lambda fn, *a, _o=v.loop.call_soon_threadsafe, **k: (scheduled.append(fn), _o(fn, *a, **k))[1])
    v.drop = lambda m: m["e"] == "ORDER_TRADE_UPDATE" and m["o"]["x"] == "TRADE"
    _run(s, v, 2_700, 50_000.0 - v.sign * 300, 20)
    assert v.client.rtb_held_finished_ids()
    scheduled.clear()
    v.run_to(v.t + 1_200)
    assert any("release" in getattr(fn, "__qualname__", "") for fn in scheduled)
