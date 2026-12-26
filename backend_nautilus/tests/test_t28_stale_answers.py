"""T28/S19: a stale position answer never strips or refuses a live stop.

Binance documents positionRisk as possibly late.  A booked fill makes the
cache nonzero; an old row that still says zero, or less than the truth, must
not cancel the stop of the real position nor leave protection disabled.
"""
from __future__ import annotations

import msgspec
import pytest

from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R8

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


def _signed_pos_at(v, t_ms):
    total = 0.0
    for _tid, tt, order, qty, _px in v.trades:
        if tt <= t_ms:
            total += qty if order["S"] == "BUY" else -qty
    return round(total, 3)


def _live_stops(v):
    return [
        o for o in v.o.values()
        if o.get("algo") and o["live"] and not str(o["c"]).startswith("web")
    ]


def _protected(tmp_path, direction, *, entry=None):
    kw = {"entry": entry} if entry is not None else {}
    s, v = R8._make(tmp_path, direction, cool=10**7, **kw)
    m = s._live_mass_status_reconciler
    D.enter(s, v)
    D.run(s, v, v.t, 1_100, 50_000.0, 20)
    assert abs(v.pos) > 1e-9
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(v.pos, abs=1e-9)
    assert v.stops() + 1e-9 >= abs(v.pos)
    assert _live_stops(v)
    return s, v, m


def _install_stale_position(v, lag_ms, answers, *, fixed_value=None):
    orig = v.query_futures_position_risk
    state = {"left": int(answers), "old": fixed_value, "served": []}

    async def stale(symbol=None, **k):
        rows = await orig(symbol)
        if state["left"] > 0:
            if state["old"] is None:
                state["old"] = _signed_pos_at(v, v.t - lag_ms)
            state["left"] -= 1
            state["served"].append(state["old"])
            return [
                msgspec.structs.replace(row, positionAmt="%.3f" % state["old"])
                for row in rows
            ]
        return rows
    v.query_futures_position_risk = stale
    return state


def _run_reads(s, v, m, count, *, ms=2_000):
    before = m.status()["counted_reads"]
    m._exposure_interval_ms = 300.0
    m._interval_ms = 300.0
    m._last_attempt_ms = None
    m.request_read()
    end = v.t + ms
    stopped = False
    while v.t < end and not stopped:
        D.tick(s, v, v.t + 20, 50_000.0)
        stats = m.status()
        if stats["counted_reads"] - before >= count:
            stopped = True
    return m.status()["counted_reads"] - before


@DIRS
@pytest.mark.parametrize("lag_ms", [500, 1_500, 3_000, 6_000])
@pytest.mark.parametrize("answers", [1, 2])
def test_stale_zero_position_answer_never_cancels_or_refuses_the_stop(
    tmp_path, direction, lag_ms, answers,
):
    s, v, m = _protected(tmp_path, direction)
    fill_ts = max(tt for _tid, tt, _o, _q, _px in v.trades)
    stale = _install_stale_position(v, lag_ms, answers)
    cancels = len(v.reqt)
    before_cancel = v.req["cancel_stop"]
    served = _run_reads(s, v, m, answers)
    assert served >= answers, (served, stale)
    assert stale["served"] == [0.0] * answers, (lag_ms, stale, fill_ts, v.t)
    assert v.t > fill_ts
    assert v.req["cancel_stop"] == before_cancel
    assert len(_live_stops(v)) >= 1
    assert v.stops() + 1e-9 >= abs(v.pos)
    during = [
        (t, kind, c) for t, kind, c in v.reqt[cancels:]
        if kind == "cancel_stop"
    ]
    assert not during, during


@DIRS
@pytest.mark.parametrize("answers", [1, 2])
def test_stale_partial_position_answer_never_strips_the_stop(
    tmp_path, direction, answers,
):
    s, v, m = _protected(
        tmp_path, direction, entry=[(5, 0.05), (300, 0.05)],
    )
    D.run(s, v, v.t, 1_700, 50_000.0, 20)
    assert abs(v.pos) == pytest.approx(0.1)
    assert v.stops() + 1e-9 >= 0.1
    stale = _install_stale_position(v, 500, answers)
    cancels = len(v.reqt)
    before_cancel = v.req["cancel_stop"]
    served = _run_reads(s, v, m, answers)
    assert served >= answers, (served, stale)
    old = stale["served"][0]
    assert abs(old) == pytest.approx(0.05), stale["served"]
    assert abs(old) < abs(v.pos)
    assert stale["served"] == [old] * answers
    assert v.req["cancel_stop"] == before_cancel
    assert len(_live_stops(v)) >= 1
    assert v.stops() + 1e-9 >= abs(v.pos)
    during = [
        (t, kind, c) for t, kind, c in v.reqt[cancels:]
        if kind == "cancel_stop"
    ]
    assert not during, during


@DIRS
@pytest.mark.parametrize("answers", [1, 2])
def test_stale_zero_answer_just_after_a_reverse_never_strips_the_stop(
    tmp_path, direction, answers,
):
    s, v = R8._make(tmp_path, direction, cool=10**7)
    m = s._live_mass_status_reconciler
    D.enter(s, v)
    D.run(s, v, v.t, 1_100, 50_000.0, 20)
    # Reverse the real position by hand; the bot protects the real venue side
    # while a close cannot take the reversed exposure away.
    v.fail["close"] = lambda _c: D.err(-1008, "injected close failure")
    v.px = 50_000.0 - v.sign * 8.0
    side = "SELL" if v.sign > 0 else "BUY"
    qty = round(abs(v.pos) + 0.05, 3)
    hand = dict(
        c="web_rev", S=side, k="MARKET", q=qty, z=0.0, r=False, p=None,
        f="GTC", oid=next(v.oid), live=True,
    )
    v.o["web_rev"] = hand
    v.otu(hand, "NEW", "NEW")
    v.at(5, lambda: v.fill(hand, qty))
    for _ in range(120):
        D.tick(s, v, v.t + 20, v.px)
        real_side = "SELL" if v.pos > 0 else ("BUY" if v.pos < 0 else None)
        stops_now = _live_stops(v)
        if (
            abs(v.pos) > 1e-9
            and v.stops() + 1e-9 >= abs(v.pos)
            and any(o["S"] == real_side for o in stops_now)
            and len(stops_now) == 1
        ):
            break
    assert abs(v.pos) > 1e-9
    live_stops = _live_stops(v)
    assert live_stops
    real_side = "SELL" if v.pos > 0 else "BUY"
    assert any(o["S"] == real_side for o in live_stops)
    stops_before = {o["c"] for o in _live_stops(v)}
    stale = _install_stale_position(v, 100, answers, fixed_value=0.0)
    cancels = len(v.reqt)
    before_cancel = v.req["cancel_stop"]
    served = _run_reads(s, v, m, answers)
    assert served >= answers, (served, stale)
    assert stale["served"] == [0.0] * answers
    assert v.req["cancel_stop"] == before_cancel
    live = _live_stops(v)
    assert any(o["S"] == real_side for o in live), live
    assert stops_before <= {o["c"] for o in live}, (stops_before, live)
    assert v.stops() + 1e-9 >= abs(v.pos)
    during = [
        (t, kind, c) for t, kind, c in v.reqt[cancels:]
        if kind == "cancel_stop"
    ]
    assert not during, during
