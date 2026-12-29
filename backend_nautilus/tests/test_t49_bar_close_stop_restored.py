"""T49 (S32): a bar_close/maker working stop lost at the venue is placed again."""
from __future__ import annotations

import pytest

from backend_nautilus.signals.execution_config import ExecutionConfig
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R8
from backend_nautilus.tests import test_t47_algo_finished_terminal as T

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])
ENTRIES = pytest.mark.parametrize("entry_kind", ["market", "maker"])
RTT = 125  # request + response = 250 ms round trip


def _session(tmp_path, monkeypatch, direction, entry_kind="market", entry=None,
             single_target=False):
    s, v, ledger = T._session(
        tmp_path, direction, monkeypatch,
        entry=entry or [(5, 0.004)], mode="bar_close",
    )
    v.lat = v.ack = RTT
    for spec in s._strategies.values():
        if entry_kind == "market":
            spec.execution = ExecutionConfig()
        if single_target:
            spec.exit_config.tp1_close_pct = 100.0
    return s, v, ledger


def _live_stops(v):
    return [o for o in v.o.values() if o.get("algo") and o["live"] and not o.get("oid")]


def _wait(s, v, until_ms, cond, px=50_000.0, dt=10):
    while v.t < until_ms:
        D.run(s, v, v.t, min(until_ms, v.t + dt), px, dt)
        if cond():
            return v.t
    return None


def _cancel_event(v, stop):
    stop["live"] = False
    v.algo(stop, "CANCELED")


def _restored(v, old_cid, bare=None):
    stops = _live_stops(v)
    if len(stops) != 1:
        return False
    o = stops[0]
    if o["c"] == old_cid:
        return False
    need = abs(v.pos) if bare is None else bare
    return o["q"] - o["z"] + 1e-9 >= need and float(o["q0"]) == pytest.approx(need)


@DIRS
@ENTRIES
def test_venue_cancels_stop_with_position_replaces_it(
    tmp_path, monkeypatch, direction, entry_kind, caplog,
):
    s, v, ledger = _session(tmp_path, monkeypatch, direction, entry_kind)
    try:
        T._open(s, v)
        stop = _live_stops(v)[0]
        t0 = v.t
        _cancel_event(v, stop)
        got = _wait(s, v, v.t + 5_000, lambda: _restored(v, stop["c"]))
        elapsed = (got - t0) / 1000.0 if got is not None else None
        assert got is not None, v.reqt
        assert elapsed <= 2.5, elapsed
        assert not any("UNPROTECTED" in r.getMessage() for r in caplog.records)
    finally:
        ledger.close()


@DIRS
@ENTRIES
def test_hand_cancel_in_venue_web_places_stop_again(
    tmp_path, monkeypatch, direction, entry_kind,
):
    s, v, ledger = _session(tmp_path, monkeypatch, direction, entry_kind)
    try:
        T._open(s, v)
        stop = _live_stops(v)[0]
        # A cancel made by hand in the venue web: no bot request, venue report.
        t0 = v.t
        stop["live"] = False
        v.algo(stop, "CANCELED")
        got = _wait(s, v, v.t + 5_000, lambda: _restored(v, stop["c"]))
        elapsed = (got - t0) / 1000.0 if got is not None else None
        assert got is not None, v.reqt
        assert elapsed <= 3.0, elapsed
    finally:
        ledger.close()


@DIRS
@ENTRIES
def test_stop_missing_in_complete_read_places_it_again(
    tmp_path, monkeypatch, direction, entry_kind,
):
    s, v, ledger = _session(tmp_path, monkeypatch, direction, entry_kind)
    try:
        T._open(s, v)
        stop = _live_stops(v)[0]
        t0 = v.t
        # The venue no longer lists the stop and sends no report for it.
        stop["live"] = False
        got = _wait(s, v, v.t + 25_000, lambda: _restored(v, stop["c"]))
        elapsed = (got - t0) / 1000.0 if got is not None else None
        assert got is not None, v.reqt
        assert elapsed <= 20.0, elapsed
    finally:
        ledger.close()


@DIRS
def test_partial_after_target1_restores_whole_open_quantity(
    tmp_path, monkeypatch, direction,
):
    s, v, ledger = _session(tmp_path, monkeypatch, direction, entry=[(5, 0.1)])
    try:
        T._open(s, v)
        target = next(
            o for o in v.o.values()
            if o.get("k") == "LIMIT" and o.get("r") and o.get("live")
        )
        qty = min(float(target["q"]) - float(target["z"]), 0.025)
        v.fill(target, qty)
        R8._run(s, v, v.t + 1_500, 50_000.0)
        assert 0.0 < abs(v.pos) < 0.1, v.pos
        opened = abs(v.pos)
        stop = _live_stops(v)[0]
        t0 = v.t
        _cancel_event(v, stop)
        got = _wait(s, v, v.t + 5_000, lambda: _restored(v, stop["c"], bare=opened), v.px)
        elapsed = (got - t0) / 1000.0 if got is not None else None
        assert got is not None, (v.pos, v.reqt, [o for o in v.o.values() if o.get("algo")])
        assert _live_stops(v)[0]["q"] == pytest.approx(opened)
        assert elapsed <= 3.0, elapsed
    finally:
        ledger.close()


@DIRS
def test_stop_price_already_passed_closes_reduce_only_at_market(
    tmp_path, monkeypatch, direction,
):
    s, v, ledger = _session(tmp_path, monkeypatch, direction)
    try:
        T._open(s, v)
        stop = _live_stops(v)[0]
        sp = float(stop["sp"])
        t0 = v.t
        _cancel_event(v, stop)
        v.px = sp - v.sign * 100.0
        got = _wait(s, v, v.t + 6_000, lambda: v.pos == 0 and not v.closes(), v.px)
        elapsed = (got - t0) / 1000.0 if got is not None else None
        assert got is not None, v.reqt
        assert elapsed <= 4.0, elapsed
        assert not _live_stops(v)
        assert any(o["k"] == "MARKET" and o["r"] for o in v.o.values())
    finally:
        ledger.close()


@DIRS
def test_venue_cancels_three_stops_in_60s_closes_at_market(
    tmp_path, monkeypatch, direction,
):
    s, v, ledger = _session(tmp_path, monkeypatch, direction)
    try:
        T._open(s, v)
        initial = _live_stops(v)[0]
        orig = v.new_algo_order
        added = []

        async def cancelling(**k):
            res = await orig(**k)
            cid = k["client_algo_id"]
            o = v.o.get(cid)
            if o is not None and o.get("algo"):
                added.append(cid)

                def kill(o=o):
                    if o.get("live") and not o.get("oid"):
                        o["live"] = False
                        v.algo(o, "CANCELED")
                        v.pump()

                v.at(40, kill)
            return res

        v.new_algo_order = cancelling
        t0 = v.t
        _cancel_event(v, initial)
        got = _wait(s, v, v.t + 25_000, lambda: v.pos == 0 and not v.closes())
        elapsed = (got - t0) / 1000.0 if got is not None else None
        assert got is not None, (v.reqt, added)
        assert len(added) <= 2, added
        assert not _live_stops(v)
        R8._run(s, v, v.t + 2_000, v.px)
        assert len(added) <= 2, added
    finally:
        ledger.close()


@DIRS
def test_stop_that_really_fired_places_nothing(tmp_path, monkeypatch, direction):
    s, v, ledger = _session(tmp_path, monkeypatch, direction)
    try:
        v.drop = lambda m: (
            (m.get("e") == "ALGO_UPDATE" and m["o"].get("X") == "NEW")
            or (m.get("e") == "ORDER_TRADE_UPDATE"
                and m["o"].get("k") == "STOP_MARKET")
        )
        T._open(s, v)
        stop = _live_stops(v)[0]
        before = {o["c"] for o in v.o.values() if o.get("algo")}
        qty = abs(v.pos)
        T._finish_stop_raw(v, stop, qty, v.px - v.sign * 300.0)
        R8._run(s, v, v.t + 6_000, v.px)
        assert v.pos == 0
        assert s._current_position is None
        assert {o["c"] for o in v.o.values() if o.get("algo")} == before
        assert not _live_stops(v)
    finally:
        ledger.close()


@DIRS
def test_first_placement_stop_rejected_once_is_placed_again(
    tmp_path, monkeypatch, direction,
):
    s, v, ledger = _session(tmp_path, monkeypatch, direction)
    calls = []

    def fail(c):
        calls.append(v.t)
        return D.err(-1008, "busy") if len(calls) == 1 else None

    v.fail["stop"] = fail
    try:
        T._open(s, v)
        got = _wait(
            s, v, v.t + 4_000,
            lambda: len(_live_stops(v)) == 1 and float(_live_stops(v)[0]["q0"]) == pytest.approx(0.004),
        )
        assert got is not None, v.reqt
        assert len(calls) == 2, calls
        assert abs(v.pos) == pytest.approx(0.004)
    finally:
        ledger.close()


@DIRS
def test_first_placement_stop_rejected_twice_closes_reduce_only(
    tmp_path, monkeypatch, direction,
):
    s, v, ledger = _session(tmp_path, monkeypatch, direction, single_target=True)
    calls = []

    def fail(c):
        calls.append(v.t)
        return D.err(-1008, "busy")

    v.fail["stop"] = fail
    try:
        T._open(s, v)
        got = _wait(s, v, v.t + 6_000, lambda: v.pos == 0 and not v.closes())
        assert got is not None, (v.reqt, calls)
        assert len(calls) == 2, calls
        assert not _live_stops(v)
    finally:
        ledger.close()
