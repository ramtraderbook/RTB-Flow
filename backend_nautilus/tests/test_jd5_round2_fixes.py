"""JD-A-001..004 round 2: stop kept until flat and hand positions untouched."""
from __future__ import annotations

import pytest

import scripts.run_live_nautilus as runner
from backend_nautilus.signals.execution_config import ExecutionConfig
from backend_nautilus.signals.exit_manager import ExitSignal
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R8
from backend_nautilus.tests import test_t47_algo_finished_terminal as T
from backend_nautilus.tests._t9_live_venue_double import B

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


def _session(tmp_path, monkeypatch, direction, entry=None, *, maker=False):
    s, v, ledger = T._session(
        tmp_path, direction, monkeypatch,
        entry=entry or [(5, 0.004)], mode="bar_close",
    )
    s.__dict__["_live_mass_status_reconciler"]._exposure_interval_ms = 5_000.0
    v.lat = v.ack = 125
    for spec in s._strategies.values():
        if not maker:
            spec.execution = ExecutionConfig()
    return s, v, ledger


def _live_stops(v):
    return [o for o in v.o.values() if o.get("algo") and o["live"] and not o.get("oid")]


def _hand(v, side, qty):
    o = dict(
        c="web_hand_%d" % len(v.o), S=side, k="MARKET", q=qty, r=False,
        z=0.0, oid=next(v.oid), live=True, f="GTC",
    )
    v.o[o["c"]] = o
    v.otu(o, "NEW", "NEW")
    v.at(2, lambda: v.fill(o, qty))
    R8._run_hand = o
    return o


def _open(s, v):
    T._open(s, v)
    R8._run(s, v, v.t + 1_000, v.px)


def _flat_own_trade(s, v):
    v.price(v.px - v.sign * 400.0)
    v.px = 50_000.0
    R8._run(s, v, v.t + 8_000, 50_000.0)
    assert v.pos == 0 and s._current_position is None


def _shutdown(s, v, run_ms=12_000):
    t0 = v.t
    n0 = len(v.reqt)
    s.on_stop()
    s.stop()
    while v.t < t0 + run_ms:
        D.run(s, v, v.t, v.t + 10, None, 10)
    reason = runner._wait_for_shutdown_close_booking(s, wait_s=0.0)
    return t0, n0, reason


# ── RULE 2: the hand position is never closed, in every relation/size ──────
def _assert_new_closes_reduce_only(v, before_order_ids):
    for o in v.o.values():
        if o.get("c") in before_order_ids:
            continue
        if o.get("k") == "MARKET":
            assert o.get("r") is True, o


@DIRS
@pytest.mark.parametrize("side", ["BUY", "SELL"])
@pytest.mark.parametrize("qty", [0.01, 0.002])
def test_hand_position_untouched_after_bot_closed_own_trade(
    tmp_path, monkeypatch, direction, side, qty, caplog,
):
    s, v, ledger = _session(tmp_path, monkeypatch, direction)
    try:
        _open(s, v)
        _flat_own_trade(s, v)
        hand = _hand(v, side, qty)
        R8._run(s, v, v.t + 3_000, v.px)
        before = v.pos
        before_orders = set(v.o)
        t0, n0, reason = _shutdown(s, v, run_ms=6_000)
        assert reason is None, reason
        assert v.pos == pytest.approx(before)
        assert hand["z"] == pytest.approx(qty)
        assert len(v.reqt) == n0, [(r[0] - t0, r[1]) for r in v.reqt[n0:]]
        _assert_new_closes_reduce_only(v, before_orders)
        assert not any(r.levelname == "CRITICAL" for r in caplog.records)
    finally:
        ledger.close()


@DIRS
@pytest.mark.parametrize("side", ["BUY", "SELL"])
@pytest.mark.parametrize("qty", [0.01, 0.002])
def test_hand_position_untouched_when_bot_never_traded(
    tmp_path, monkeypatch, direction, side, qty, caplog,
):
    s, v, ledger = _session(tmp_path, monkeypatch, direction)
    try:
        D.tick(s, v, 1_000, 50_000.0)
        hand = _hand(v, side, qty)
        R8._run(s, v, v.t + 3_000, v.px)
        before = v.pos
        before_orders = set(v.o)
        t0, n0, reason = _shutdown(s, v, run_ms=6_000)
        assert reason is None, reason
        assert v.pos == pytest.approx(before)
        assert hand["z"] == pytest.approx(qty)
        assert len(v.reqt) == n0, [(r[0] - t0, r[1]) for r in v.reqt[n0:]]
        _assert_new_closes_reduce_only(v, before_orders)
        assert not any(r.levelname == "CRITICAL" for r in caplog.records)
    finally:
        ledger.close()


@DIRS
@pytest.mark.parametrize("maker", [False, True])
def test_ordinary_close_keeps_stop_until_flat(
    tmp_path, monkeypatch, direction, maker,
):
    s, v, ledger = _session(tmp_path, monkeypatch, direction, maker=maker)
    try:
        _open(s, v)
        assert len(_live_stops(v)) == 1
        v.close_plan = [(3, 0.002), (3, 0.002)]
        t0 = v.t
        before_orders = set(v.o)
        s._submit_native_exit(ExitSignal("max_hold_time", v.px), v.px, B + v.t)
        v.pump()
        while v.t < t0 + 6_000 and v.pos:
            D.run(s, v, v.t, v.t + 10, None, 10)
            assert len(_live_stops(v)) <= 1
        assert abs(v.pos) <= 1e-9, (v.pos, v.reqt)
        R8._run(s, v, v.t + 1_000, v.px)
        assert not _live_stops(v)
        assert s._current_position is None
        _assert_new_closes_reduce_only(v, before_orders)
    finally:
        ledger.close()


@DIRS
@pytest.mark.parametrize("maker", [False, True])
def test_unknown_stop_keeps_single_stop_and_cancels_after_flat(
    tmp_path, monkeypatch, direction, maker,
):
    s, v, ledger = _session(
        tmp_path, monkeypatch, direction, maker=maker,
    )
    first = []

    def lost(cid):
        if not first:
            first.append(str(cid))
            return D.err(-1007, "unknown")
        return None

    v.fail["stop:after"] = lost
    v.drop = lambda m: bool(first) and (
        m.get("o", {}).get("c", m.get("o", {}).get("caid")) == first[0]
    )
    orig_query = v.query_algo_order

    async def busy(**k):
        cid = k.get("client_algo_id") or k.get("algo_id")
        if first and str(cid) == first[0]:
            raise D.err(-1008, "busy")
        return await orig_query(**k)

    v.query_algo_order = busy
    try:
        T._open(s, v)
        before_orders = set(v.o)
        t0 = v.t
        max_stops = 0
        while v.t < t0 + 12_000:
            D.run(s, v, v.t, v.t + 10, 50_000.0, 10)
            max_stops = max(max_stops, len(_live_stops(v)))
            if max_stops:
                assert abs(v.pos) <= 1e-9 or v.stops() + 1e-9 >= abs(v.pos)
        assert max_stops <= 1, (max_stops, v.reqt)
        assert abs(v.pos) <= 1e-9, (v.pos, v.reqt)
        R8._run(s, v, v.t + 1_000, v.px)
        assert not _live_stops(v)
        _assert_new_closes_reduce_only(v, before_orders)
    finally:
        ledger.close()


@DIRS
def test_stop_fires_with_close_flat_nothing_left_ledger_matches(
    tmp_path, monkeypatch, direction,
):
    s, v, ledger = _session(tmp_path, monkeypatch, direction, entry=[(5, 0.004)])
    try:
        _open(s, v)
        stop = _live_stops(v)[0]
        t0 = v.t
        before_orders = set(v.o)
        s._submit_native_exit(ExitSignal("max_hold_time", v.px), v.px, B + v.t)
        v.pump()
        # The working stop fires while the close is still on its way.
        v.px = float(stop["sp"]) - v.sign * 100.0
        v.trigger(stop)
        R8._run(s, v, v.t + 6_000, v.px)
        assert abs(v.pos) <= 1e-9, (v.pos, v.reqt)
        assert not _live_stops(v)
        assert not [o for o in v.o.values() if o.get("live")]
        rows = [r for r in s.native_trade_history if r.get("status") == "CLOSED"]
        booked = sum(float(r.get("realized_pnl") or 0) for r in rows)
        venue = sum(
            (1 if o["S"] == "SELL" else -1) * q * px - q * px * 0.0005
            for _tid, _t, o, q, px in v.trades
        )
        assert booked == pytest.approx(venue, abs=1e-6)
        _assert_new_closes_reduce_only(v, before_orders)
    finally:
        ledger.close()
