"""T9 fast suite subset: real Binance adapter + live engine venue-double scenarios."""
from __future__ import annotations

import random
from collections import Counter

import pytest

from backend_nautilus.tests import _t9_live_venue_double as bd
from backend_nautilus.tests import test_intrabar_partial_entries as h
from backend_nautilus.tests._t9_live_venue_double import enter, make, problems, run


def _stop_plan(q):
    return [(4, round(q * .3, 3)), (30, round(q * .3, 3)),
            (200, round(q - 2 * round(q * .3, 3), 3))]


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_stop_triggered_during_entry_both_directions(tmp_path, direction):
    sg = 1 if direction == "LONG" else -1
    lo = 50000 - sg * 300
    s, v = make(tmp_path / direction, direction, entry=[(5, .04), (120, .03), (300, .03)],
                stop=_stop_plan)
    enter(s, v)
    run(s, v, 1010, 1080, 50000.0)
    run(s, v, 1080, 6000, lo)
    assert not problems(s, v), (problems(s, v), v.log[-10:])
    assert abs(v.pos) < 1e-9


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_duplicate_reports_are_idempotent(tmp_path, direction):
    sg = 1 if direction == "LONG" else -1
    lo = 50000 - sg * 300
    hi = 50000 + sg * 510
    s, v = make(tmp_path / direction, direction, dup=True,
                entry=[(5, .04), (30, .06)], stop=_stop_plan)
    enter(s, v)
    run(s, v, 1010, 3000, 50000.0)
    run(s, v, 3000, 3100, hi)
    run(s, v, 3100, 8000, lo)
    assert not problems(s, v), (problems(s, v), v.log[-10:])
    assert abs(v.pos) < 1e-9


@pytest.mark.parametrize("lat", [20, 100])
def test_stop_gone_at_venue_cancels_once(tmp_path, lat):
    s, v = make(tmp_path / f"storm{lat}", "LONG", lat=lat, ack=lat)
    enter(s, v)
    run(s, v, 1010, 2000, 50000.0)
    stop = [o for o in v.o.values() if o.get("algo")][0]
    stop["live"] = False
    s._submit_native_exit(bd.ExitSignal("max_hold_time", 50000.0), 50000.0, bd.B + 2010)
    v.pump()
    run(s, v, 2010, 25010, 50000.0, dt=100)
    cancels = [t for t, k, c in v.reqt if k == "cancel_stop"]
    assert len(cancels) <= 2, cancels
    assert not problems(s, v), (problems(s, v), v.log[-10:])


def _fuzz_one(tmp_path, seed, late=False, two=False):
    r = random.Random(seed)
    direction = r.choice(["LONG", "SHORT"])
    sg = 1 if direction == "LONG" else -1
    eo = r.choice(["market", "limit_ioc", "limit_fok"])
    q = .1
    plan = []
    t = 5
    left = q if r.random() < .7 or eo != "limit_ioc" else .06
    for _ in range(r.choice([1, 2, 3, 5])):
        x = round(min(left, r.choice([.01, .02, .04])), 3)
        plan.append((t, x))
        left = round(left - x, 3)
        t += r.choice([0, 3, 20]) if not late else r.choice([0, 20, 200, 900])
    if left > 0:
        plan.append((t, left))
    sl = lambda qq: [(4, round(qq * .4, 3)),
                     (4 + r.choice([1, 30, 300]), round(qq - round(qq * .4, 3), 3))]
    s, v = make(
        tmp_path / f"f{seed}", direction, eo=eo, tp=r.choice([30., 50., 100.]),
        cool=1 if two else 3600, entry=plan, stop=sl,
        close=[(3, .05), (3 + r.choice([1, 50, 300]), .05)],
        trig=r.choice(["normal", "normal", "trades_first", "finished_first", "expired", "rejected"]),
        dup=r.random() < .2, ack=r.choice([1, 20, 150]),
    )
    p = {k: r.choice([0, 0, .2, .6]) for k in ("stop", "close", "target", "cancel", "cancel_stop", "modify")}
    end = r.choice([4000, 9000])
    E = [bd.err(-1008, "overloaded"), bd.err(-1015, "Too many new orders."), bd.err(-1003, "Too many requests")]
    for k in p:
        v.fail[k] = lambda c, k=k: r.choice(E) if v.t < end and r.random() < p[k] else None
    orig_call = v.call

    async def call(kind, c, f):
        v.lat = r.choice([5, 20, 60, 250])
        return await orig_call(kind, c, f)
    v.call = call
    enter(s, v)
    shape = r.choice(["cross", "dip", "target", "walk"])
    px = 50000.0

    def price(t):
        nonlocal px
        if t >= end:
            return 50000.0
        px += r.gauss(0, 6)
        if shape == "cross" and r.random() < .02:
            px = 50000 - sg * r.choice([255, 400])
        if shape == "dip" and r.random() < .05:
            px = 50000 - sg * (255 if r.random() < .5 else 150)
        if shape == "target" and r.random() < .04:
            px = 50000 + sg * r.choice([505, 760])
        if r.random() < .03:
            px = 50000.0
        return round(px, 1)

    def cb(t):
        if t < end and r.random() < .004 and s._current_position is not None and s._native_open_trade is not None and not s._pending_native_exit_blocks_conditions():
            s._submit_native_exit(bd.ExitSignal("max_hold_time", v.px), v.px, bd.B + t)
            v.pump()
        if two and r.random() < .02:
            s._last_signal_time.clear()
            s._bridge._adapter.set("ohlcv_close", 50000.0 + t % 9)
        if not two and t > 1500:
            s._bridge._adapter.set("ohlcv_close", 50001.0)
    t_end = run(s, v, 1010, end, price, 20, cb)
    run(s, v, t_end, t_end + 45000, 50000.0, 100)
    assert not problems(s, v), (seed, problems(s, v), v.log[-10:])
    assert abs(v.pos) < 1e-9 or v.stops() + v.closes() + 1e-9 >= abs(v.pos)
    if abs(v.pos) < 1e-9:
        assert s._current_position is None and s._native_open_trade is None
    return v


@pytest.mark.parametrize("seed,late", [(5, False), (528, True), (2188, True), (1045, True)])
def test_fuzz_regressions_type_state_and_late(tmp_path, seed, late):
    _fuzz_one(tmp_path, seed, late=late)


def test_intrabar_real_venue_reconciliation_config():
    from scripts import run_live_nautilus as runner
    cfg = runner._intrabar_real_venue_exec_engine_config()
    assert cfg.open_check_interval_secs == 5.0
    assert cfg.position_check_interval_secs == 30.0
    assert cfg.open_check_open_only is True
    assert cfg.reconciliation is True


def _throttled_position(tmp_path, direction):
    """Accepted stop and targets, cancel acks deferred, venue errors -1008."""
    s, v, _ = h._build(
        tmp_path, f"t9_thr_{direction}", entry_order="market",
        direction=direction, live=True, tp1_close_pct=50.0,
    )
    v.enforce_reduce_only = True
    entry = h._place_entry(s, v)
    v.fill_order(entry, float(entry.quantity), 50_000.0, 1500)
    v.accept_all(1500)
    v.auto_cancel_ack = False
    return s, v


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_rejected_close_restores_the_stop_despite_the_venue_throttle(tmp_path, direction):
    s, v = _throttled_position(tmp_path, direction)
    s._submit_native_exit(
        bd.ExitSignal("max_hold_time", 50_000.0), 50_000.0, h._BASE_MS + 3000,
    )
    close = v.close_orders[-1]
    v.reject_order(close, 3010, '{"code":-1008,"msg":"overloaded"}')
    restored = [o for o in v.active_stops() if not o._accepted]
    assert len(restored) == 1, v.lifecycle[-6:]
    assert float(restored[0].quantity) == pytest.approx(abs(v.net), abs=1e-9)


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_first_cancel_does_not_wait_for_the_venue_throttle(tmp_path, direction):
    s, v = _throttled_position(tmp_path, direction)
    owner = s._protection_owner()
    owner._note_venue_error(float(h._BASE_MS + 3000), '{"code":-1008}')
    before = len(v.cancel_calls)
    s._cancel_bracket_orders()
    assert len(v.cancel_calls) - before == 3, v.lifecycle[-6:]
