"""T9 fast suite subset: real Binance adapter + live engine venue-double scenarios."""
from __future__ import annotations

import random
from collections import Counter

import pytest

from backend_nautilus.tests import _t9_live_venue_double as bd
from backend_nautilus.tests import test_intrabar_partial_entries as h
from backend_nautilus.tests._t9_live_venue_double import enter, make, problems, run

from nautilus_trader.model.identifiers import ClientOrderId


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
    # The venue had accepted this stop: "unknown order" means gone, at any age.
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
    # T10 (W1): Nautilus' position check reads a failed/empty position answer
    # as flat and invents a closing fill under another position id; the
    # Binance adapter swallows the failed query into [].  Never enable it.
    assert cfg.position_check_interval_secs is None
    # T10 (W2 decision): the open-only check never resolves a missing order;
    # lost reports are repaired by the periodic full execution mass status.
    assert cfg.open_check_interval_secs is None
    assert cfg.open_check_open_only is True
    assert cfg.reconciliation is True


def _live_orders(v):
    return [(o["k"], round(o["q"] - o["z"], 3)) for o in v.o.values() if o["live"]]


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_rejected_cancels_leave_no_order_once_the_venue_recovers(tmp_path, direction):
    sg = 1 if direction == "LONG" else -1
    s, v = make(tmp_path / direction, direction, cool=1)
    for kind in ("cancel", "cancel_stop"):
        v.fail[kind] = lambda c: bd.err(-1008, "overloaded") if v.t < 10_000 else None
    enter(s, v)
    run(s, v, 1010, 2000, 50000.0)
    run(s, v, 2000, 2200, 50000 + sg * 760)
    run(s, v, 2200, 3400, 50000.0)
    assert abs(v.pos) < 1e-9, v.log[-10:]
    s._last_signal_time.clear()
    enter(s, v, 3500)
    run(s, v, 3510, 30_000, 50000.0)
    assert not problems(s, v), (problems(s, v), v.log[-10:])
    if abs(v.pos) < 1e-9:
        assert not _live_orders(v)


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_entry_unseen_until_reconciliation_gets_one_stop_and_one_target_set(
    tmp_path, direction,
):
    s, v = make(tmp_path / direction, direction)
    v.drop = lambda m: True
    enter(s, v)
    run(s, v, 1010, 3000, 50000.0)
    v.drop = None
    t_reconnect = v.t
    v.reconnect()
    run(s, v, 3010, 12_000, 50000.0)
    # T13/Z1+item3: the reconnect asks for a detection read at once (no stock
    # mass status) and confirms with the next available read; the stop is
    # placed right after reconnect (new figure: ~20 ms, never the old 2 s /
    # 11 s wait).
    stop_times = [t for t, kind, _c in v.reqt if kind == "stop"]
    assert stop_times and stop_times[0] - t_reconnect <= 2_000, (t_reconnect, stop_times)
    assert not problems(s, v), (problems(s, v), v.log[-10:])
    assert v.req["stop"] == 1 and v.req["target"] == 2, v.req
    assert v.stops() == pytest.approx(abs(v.pos), abs=1e-9)
    targets = [q for kind, q in _live_orders(v) if kind == "LIMIT"]
    assert len(targets) == 2 and sum(targets) == pytest.approx(abs(v.pos), abs=1e-9)


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_executing_stop_does_not_resize_targets(tmp_path, direction):
    sg = 1 if direction == "LONG" else -1
    s, v = make(
        tmp_path / direction, direction,
        stop=lambda q: [(4, .03), (500, .03), (900, round(q - .06, 3))],
    )
    enter(s, v)
    run(s, v, 1010, 2000, 50000.0)
    assert v.req["target"] == 2
    modifies = v.req["modify"]
    run(s, v, 2000, 6000, 50000 - sg * 300)
    assert v.req["modify"] == modifies and v.req["target"] == 2, v.reqt
    assert abs(v.pos) < 1e-9
    assert not problems(s, v), (problems(s, v), v.log[-10:])


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_fault_fallback_places_the_missing_stop(tmp_path, direction):
    s, v = make(tmp_path / direction, direction)
    v.fail["stop"] = lambda c: bd.err(-1008, "overloaded") if v.t < 2000 else None
    enter(s, v)
    run(s, v, 1010, 1100, 50000.0)
    assert abs(v.pos) > 1e-9 and v.stops() == 0
    v.run_to(2500)
    owner = s._protection_owner()
    owner.stop_submit_times = []
    owner.stop_retry_at_ms = None
    s._last_trade_ts_ns = (bd.B + 2500) * 1_000_000
    stops_before = v.req["stop"]
    owner.record_fault("t9", RuntimeError("injected"))
    v.pump()
    v.run_to(2600)
    assert v.req["stop"] == stops_before + 1, v.reqt
    assert v.stops() == pytest.approx(abs(v.pos), abs=1e-9)


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_fault_fallback_does_not_duplicate_a_working_close(tmp_path, direction):
    s, v = make(tmp_path / direction, direction, close=[(8000, .1)])
    enter(s, v)
    run(s, v, 1010, 2000, 50000.0)
    s._submit_native_exit(bd.ExitSignal("max_hold_time", 50000.0), 50000.0, bd.B + 2000)
    v.pump()
    run(s, v, 2000, 4000, 50000.0)
    assert v.closes() == pytest.approx(abs(v.pos), abs=1e-9)
    owner = s._protection_owner()
    owner.record_fault("t9", RuntimeError("injected"))
    v.pump()
    v.run_to(4500)
    assert v.req["close"] == 1, v.reqt
    assert owner.close_in_flight and len(owner.active_close_ids) == 1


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
    for t in range(1600, 3000, 100):
        s.on_trade_tick(h._trade_tick(t, 50_000.0))
        s.on_quote_tick(h._quote(t + 5, 50_000.0))
    assert len(v.active_tps()) == 2, [str(o.client_order_id) for o in v.active_tps()]
    v.auto_cancel_ack = False
    return s, v


def _assert_stop_covers(v, stop):
    assert v.active_stops() == [stop], v.lifecycle[-6:]
    assert float(stop.quantity) == pytest.approx(abs(v.net), abs=1e-9)
    assert str(stop.client_order_id) not in v.cancel_calls, v.lifecycle[-6:]


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_rejected_close_restores_the_stop_despite_the_venue_throttle(tmp_path, direction):
    s, v = _throttled_position(tmp_path, direction)
    (stop,) = v.active_stops()
    _assert_stop_covers(v, stop)
    s._submit_native_exit(
        bd.ExitSignal("max_hold_time", 50_000.0), 50_000.0, h._BASE_MS + 3000,
    )
    _assert_stop_covers(v, stop)
    v.reject_order(v.close_orders[-1], 3010, '{"code":-1008,"msg":"overloaded"}')
    _assert_stop_covers(v, stop)
    for t in range(3100, 9000, 100):
        s.on_trade_tick(h._trade_tick(t, 50_000.0))
        s.on_quote_tick(h._quote(t + 5, 50_000.0))
        _assert_stop_covers(v, stop)
        if len(v.close_orders) > 1:
            break
    assert len(v.close_orders) == 2, v.lifecycle[-6:]
    v.accept_all(t + 10)
    close = v.close_orders[-1]
    v.fill_order(close, float(close.quantity), 50_000.0, t + 20)
    assert abs(v.net) < 1e-9
    assert str(stop.client_order_id) in v.cancel_calls, v.lifecycle[-6:]
    v.ack_cancel(stop, t + 30)
    assert not v.active_stops()


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_first_cancel_does_not_wait_for_the_venue_throttle(tmp_path, direction):
    s, v = _throttled_position(tmp_path, direction)
    owner = s._protection_owner()
    owner._note_venue_error(float(h._BASE_MS + 3000), '{"code":-1008}')
    (stop,) = v.active_stops()
    targets = sorted(str(o.client_order_id) for o in v.active_tps())
    before = len(v.cancel_calls)
    s._cancel_bracket_orders()
    assert sorted(v.cancel_calls[before:]) == targets, v.lifecycle[-6:]
    _assert_stop_covers(v, stop)


# ── S18: late entry slice after its position was closed ──────────────────
def _tags(v, order_id):
    order = v.cache.order(ClientOrderId(order_id))
    return [str(t) for t in (getattr(order, "tags", None) or ())]


def _live_stops(v):
    return [
        o for o in v.o.values()
        if o.get("algo") and o["live"] and not o.get("oid")
    ]


def _corrective_stops(v):
    return [
        o for o in _live_stops(v)
        if "RTB-LEG:corrective_stop" in _tags(v, o["c"])
    ]


def _late_slice_flat(tmp_path, direction):
    sg = 1 if direction == "LONG" else -1
    s, v = make(
        tmp_path / direction, direction, entry=[(5, .04), (2500, .06)],
    )
    enter(s, v)
    run(s, v, 1010, 1800, 50000.0)
    assert abs(v.pos) == pytest.approx(0.04)
    s._submit_native_exit(bd.ExitSignal("max_hold_time", 50000.0), 50000.0, bd.B + 1800)
    v.pump()
    run(s, v, 1800, 2400, 50000.0)
    assert abs(v.pos) < 1e-9
    return s, v, sg


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_late_slice_close_rejected_gets_its_episode_stop(tmp_path, direction):
    s, v, sg = _late_slice_flat(tmp_path, direction)
    v.fail["close"] = lambda c: (
        bd.err(-1008, "overloaded") if 2400 <= v.t < 7000 else None
    )
    run(s, v, 2400, 4000, 50000.0)
    assert abs(v.pos) == pytest.approx(0.06)
    stops = _corrective_stops(v)
    assert len(stops) == 1, v.log[-12:]
    stop = stops[0]
    assert stop["S"] == ("SELL" if direction == "LONG" else "BUY")
    assert stop["q"] == pytest.approx(0.06, abs=1e-9)
    assert stop["sp"] == pytest.approx(50000.0 - sg * 250.0, abs=0.01)
    assert stop["r"] is True
    assert v.req["close"] >= 1
    assert not problems(s, v), (problems(s, v), v.log[-10:])
    run(s, v, 4000, 12000, 50000.0)
    assert abs(v.pos) < 1e-9
    assert not v.o or all(not o["live"] for o in v.o.values()), v.o
    assert not problems(s, v), (problems(s, v), v.log[-10:])


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_late_slice_close_fills_by_its_stop_and_leaves_no_orphan(tmp_path, direction):
    s, v, sg = _late_slice_flat(tmp_path, direction)
    v.fail["close"] = lambda c: (
        bd.err(-1008, "overloaded") if 2400 <= v.t < 9000 else None
    )
    run(s, v, 2400, 4000, 50000.0)
    assert _corrective_stops(v), v.log[-12:]
    run(s, v, 4000, 6000, 50000.0 - sg * 300.0)
    assert abs(v.pos) < 1e-9
    run(s, v, 6000, 12000, 50000.0)
    live = [(o["k"], o["q"] - o["z"]) for o in v.o.values() if o["live"]]
    assert not live, live
    assert not problems(s, v), (problems(s, v), v.log[-10:])


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_late_slice_price_beyond_stop_retries_only_the_close(tmp_path, direction):
    s, v, sg = _late_slice_flat(tmp_path, direction)
    v.fail["close"] = lambda c: (
        bd.err(-1008, "overloaded") if 2400 <= v.t < 9000 else None
    )
    beyond = 50000.0 - sg * 300.0
    run(s, v, 2400, 3520, 50000.0)
    run(s, v, 3520, 5000, lambda t: 50000.0 if t < 3540 else beyond)
    assert abs(v.pos) == pytest.approx(0.06)
    assert not _corrective_stops(v), v.log[-12:]
    assert v.req["stop"] == 1  # only the original episode's stop
    assert v.req["close"] >= 2
    run(s, v, 5000, 6000, 50000.0)
    assert len(_corrective_stops(v)) == 1, v.log[-12:]
    assert not problems(s, v), (problems(s, v), v.log[-10:])
    run(s, v, 6000, 12000, 50000.0)
    assert abs(v.pos) < 1e-9 and not problems(s, v)


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_late_slice_close_not_accepted_within_spacing_gets_a_stop(tmp_path, direction):
    s, v, sg = _late_slice_flat(tmp_path, direction)
    orig_call = v.call
    held = []

    async def call(kind, c, f):
        if kind == "close" and not held:
            v.req[kind] += 1
            v.reqt.append((v.t, kind, c))
            fut = v.loop.create_future()
            held.append(fut)

            def go():
                try:
                    res = f()
                except Exception as x:
                    fut.set_exception(x)
                    v.pump()
                    return
                v.at(v.ack, lambda: (fut.set_result(res), v.pump()))
            v.at(1500, go)
            return await fut
        return await orig_call(kind, c, f)

    v.call = call
    v.fail["close"] = lambda c: (
        bd.err(-1008, "overloaded") if 4000 <= v.t < 7000 else None
    )
    run(s, v, 2400, 5000, 50000.0)
    assert abs(v.pos) == pytest.approx(0.06)
    assert len(_corrective_stops(v)) == 1, v.log[-12:]
    assert not problems(s, v), (problems(s, v), v.log[-10:])
    run(s, v, 5000, 12000, 50000.0)
    assert abs(v.pos) < 1e-9
    live = [(o["k"], o["q"] - o["z"]) for o in v.o.values() if o["live"]]
    assert not live, live
    assert not problems(s, v), (problems(s, v), v.log[-10:])


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_late_slice_while_another_position_is_open_keeps_its_stop(tmp_path, direction):
    sg = 1 if direction == "LONG" else -1
    s, v = make(
        tmp_path / direction, direction, cool=1,
        entry=[(5, .04), (3600, .06)],
    )
    enter(s, v)
    run(s, v, 1010, 1800, 50000.0)
    s._submit_native_exit(bd.ExitSignal("max_hold_time", 50000.0), 50000.0, bd.B + 1800)
    v.pump()
    run(s, v, 1800, 2300, 50000.0)
    assert abs(v.pos) < 1e-9
    v.entry_plan = [(5, .1)]
    s._last_signal_time.clear()
    enter(s, v, 2300)
    run(s, v, 2310, 3200, 50000.0)
    assert abs(v.pos) == pytest.approx(0.1)
    active = [o for o in _live_stops(v) if o["S"] == ("SELL" if direction == "LONG" else "BUY")]
    assert len(active) == 1, v.log[-12:]
    active_cid = active[0]["c"]
    v.fail["close"] = lambda c: (
        bd.err(-1008, "overloaded") if 3000 <= v.t < 9000 else None
    )
    peak = {"over": 0.0}

    def cb(t):
        total = sum(o["q"] - o["z"] for o in _live_stops(v))
        peak["over"] = max(peak["over"], total - abs(v.pos))
    run(s, v, 3200, 6000, 50000.0, cb=cb)
    assert abs(v.pos) == pytest.approx(0.16)
    corr = _corrective_stops(v)
    assert len(corr) == 1, v.log[-12:]
    assert corr[0]["q"] == pytest.approx(0.06, abs=1e-9)
    assert corr[0]["sp"] == pytest.approx(50000.0 - sg * 250.0, abs=0.01)
    assert active_cid in v.o and v.o[active_cid]["live"]
    assert v.o[active_cid]["q"] == pytest.approx(0.1, abs=1e-9)
    assert peak["over"] <= 1e-9, peak
    touched = [t for t, k, c in v.reqt if c == active_cid and t >= 3000]
    assert not touched, touched
    assert not problems(s, v), (problems(s, v), v.log[-10:])
    run(s, v, 6000, 10000, 50000.0)
    assert abs(v.pos) == pytest.approx(0.1)
    assert not _corrective_stops(v), v.log[-12:]
    assert v.o[active_cid]["live"]
    assert not problems(s, v), (problems(s, v), v.log[-10:])
    run(s, v, 10000, 13000, 50000.0 - sg * 300.0)
    assert abs(v.pos) < 1e-9
    run(s, v, 13000, 15000, 50000.0)
    live = [(o["k"], o["q"] - o["z"]) for o in v.o.values() if o["live"]]
    assert not live, live
    assert not problems(s, v), (problems(s, v), v.log[-10:])


# ── request budget: fallback counts and keeps priority ───────────────────
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_fallback_requests_are_counted_in_the_budget(tmp_path, direction):
    s, v = make(tmp_path / direction, direction)
    v.fail["stop"] = lambda c: bd.err(-1008, "overloaded") if v.t < 2000 else None
    enter(s, v)
    run(s, v, 1010, 1100, 50000.0)
    v.run_to(2500)
    owner = s._protection_owner()
    owner.stop_submit_times = []
    owner.stop_retry_at_ms = None
    s._last_trade_ts_ns = (bd.B + 2500) * 1_000_000
    now = float(bd.B + 2500)
    owner.request_times = [now - 100.0] * 12
    stops_before = v.req["stop"]
    owner.record_fault("t9", RuntimeError("injected"))
    v.pump()
    v.run_to(2600)
    assert v.req["stop"] == stops_before, v.reqt
    owner.request_times = [now - 100.0] * 4
    owner.stop_retry_at_ms = None
    owner.record_fault("t9", RuntimeError("injected"))
    v.pump()
    v.run_to(2700)
    assert v.req["stop"] == stops_before + 1, v.reqt
    assert len(owner.request_times) >= 5
    assert v.stops() == pytest.approx(abs(v.pos), abs=1e-9)


# ── protection priority in a fast trade ─────────────────────────────────
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_protection_is_never_denied_by_targets_in_a_fast_trade(tmp_path, direction):
    sg = 1 if direction == "LONG" else -1
    s, v = make(
        tmp_path / direction, direction,
        stop=lambda q: [(4, .03), (600, .03), (900, round(q - .06, 3))],
    )
    enter(s, v)
    run(s, v, 1010, 1150, 50000.0)
    assert abs(v.pos) == pytest.approx(0.1)
    requested = {"close": False}

    def cb(t):
        if t >= 1300 and not requested["close"]:
            requested["close"] = True
            s._submit_native_exit(
                bd.ExitSignal("max_hold_time", v.px), v.px, bd.B + t,
            )
            v.pump()
    run(s, v, 1150, 1400, 50000.0 + sg * 510.0, cb=cb)
    assert requested["close"]
    assert v.req["close"] >= 1, v.reqt
    new_orders = [
        k for t, k, c in v.reqt
        if k in ("entry", "stop", "close", "target")
    ]
    assert len(new_orders) <= 5, new_orders
    run(s, v, 1400, 2500, 50000.0 + sg * 510.0)
    assert abs(v.pos) < 1e-9
    run(s, v, 2500, 4000, 50000.0)
    live = [(o["k"], o["q"] - o["z"]) for o in v.o.values() if o["live"]]
    assert not live, live
    assert not problems(s, v), (problems(s, v), v.log[-10:])


def test_seed_1801248_never_submits_two_stops_in_the_same_millisecond(tmp_path):
    """L50/two4.txt: a late-slice row is both active and corrective.

    Its close and stop retries are refused by the venue; the corrective path
    and the active stop path must not each submit a stop for the same
    exposure in the same millisecond (S20).
    """
    v = _fuzz_one(tmp_path, 1801248, two=True)
    stop_times = [t for t, kind, _c in v.reqt if kind == "stop"]
    assert len(stop_times) == len(set(stop_times)), stop_times
    assert v.mx <= 2_000, v.mx
