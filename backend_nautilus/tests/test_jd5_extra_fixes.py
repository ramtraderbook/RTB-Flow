"""T50 extra correction: JD5 final look points (L166) of ff83cead."""
from __future__ import annotations

import pytest

import scripts.run_live_nautilus as runner
from backend_nautilus.signals.execution_config import ExecutionConfig
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R8
from backend_nautilus.tests import test_t47_algo_finished_terminal as T
from backend_nautilus.tests._t9_live_venue_double import B

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


def _session(tmp_path, monkeypatch, direction, entry=None):
    s, v, ledger = T._session(
        tmp_path, direction, monkeypatch,
        entry=entry or [(5, 0.004)], mode="bar_close",
    )
    s.__dict__["_live_mass_status_reconciler"]._exposure_interval_ms = 5_000.0
    v.lat = v.ack = 125
    for spec in s._strategies.values():
        spec.execution = ExecutionConfig()
    return s, v, ledger


def _open(s, v):
    T._open(s, v)
    R8._run(s, v, v.t + 1_000, v.px)


def _live_stops(v):
    return [o for o in v.o.values() if o.get("algo") and o["live"] and not o.get("oid")]


def _run(s, v, until_ms, px=None):
    while v.t < until_ms:
        D.run(s, v, v.t, v.t + 10, px, 10)


# ── (1a) false expiry notice of a target: answer "open" for ever ─────────────
@DIRS
def test_false_expiry_notice_of_target_open_forever_no_stop_no_replay(
    tmp_path, monkeypatch, direction, caplog,
):
    s, v, ledger = _session(tmp_path, monkeypatch, direction)
    try:
        _open(s, v)
        stop = _live_stops(v)[0]
        target = next(
            o for o in v.o.values()
            if o.get("k") == "LIMIT" and o.get("r") and o.get("live")
        )
        t0 = v.t
        # Notice only: the venue still holds the target, and its REST answer
        # stays NEW ("open") for ever.
        v.otu(target, "EXPIRED", "EXPIRED")
        _run(s, v, t0 + 8_000, v.px)
        assert target.get("live") is True, v.reqt
        assert len(_live_stops(v)) == 1, (v.reqt, _live_stops(v))
        assert not [r for r in v.reqt if r[0] >= t0 and r[1] == "stop"], v.reqt
        assert stop["c"] == _live_stops(v)[0]["c"]
        assert abs(v.pos) == pytest.approx(0.004)
        assert s._current_position is not None
        assert not any(r.levelname == "CRITICAL" for r in caplog.records)
    finally:
        ledger.close()


# ── (1b) false cancel notice of the stop: answer "open", read lists it ──────
@DIRS
def test_false_cancel_notice_of_stop_open_read_lists_it_single_stop_cleanup(
    tmp_path, monkeypatch, direction, caplog,
):
    s, v, ledger = _session(tmp_path, monkeypatch, direction)
    try:
        _open(s, v)
        stop = _live_stops(v)[0]
        t0 = v.t
        # Notice only: the venue keeps the stop open; REST and the complete
        # read both list it as working.
        v.algo(stop, "CANCELED")
        _run(s, v, t0 + 8_000, v.px)
        assert len(_live_stops(v)) == 1, (v.reqt, _live_stops(v))
        assert not [r for r in v.reqt if r[0] >= t0 and r[1] == "stop"], v.reqt
        assert not any(r.levelname == "CRITICAL" for r in caplog.records)
        # Position closes by its targets; the false-canceled stop must not stay
        # behind on the flat account.
        for o in list(v.o.values()):
            if o.get("k") == "LIMIT" and o.get("r") and o.get("live"):
                v.fill(o, o["q"] - o["z"])
        _run(s, v, t0 + 45_000, v.px)
        assert abs(v.pos) <= 1e-9, (v.pos, v.reqt)
        assert not _live_stops(v), (v.reqt, _live_stops(v))
    finally:
        ledger.close()


# ── (1c) stop really gone while the first answers say "open" ────────────────
@DIRS
def test_stop_really_gone_while_first_answers_open_places_exactly_one_new_stop(
    tmp_path, monkeypatch, direction,
):
    s, v, ledger = _session(tmp_path, monkeypatch, direction)
    try:
        _open(s, v)
        stop = _live_stops(v)[0]
        orig = v.query_algo_order
        opens = []

        async def first_open(algo_id=None, client_algo_id=None, **k):
            if client_algo_id == stop["c"] and not opens:
                opens.append(v.t)
                import msgspec
                from nautilus_trader.adapters.binance.futures.schemas.account import (
                    BinanceFuturesAlgoOrder,
                )
                rep = await orig(algo_id=algo_id, client_algo_id=client_algo_id, **k)
                d = msgspec.to_builtins(rep)
                d["algoStatus"] = "NEW"
                return msgspec.convert(d, BinanceFuturesAlgoOrder)
            return await orig(algo_id=algo_id, client_algo_id=client_algo_id, **k)

        v.query_algo_order = first_open
        t0 = v.t
        stop["live"] = False  # really gone at the venue, no report
        v.algo(stop, "CANCELED")
        _run(s, v, t0 + 12_000, v.px)
        assert opens, v.reqt
        new_stops = [
            o for o in _live_stops(v) if o["c"] != stop["c"]
        ]
        assert len(new_stops) == 1, (v.reqt, [o["c"] for o in _live_stops(v)])
        assert new_stops[0]["q"] - new_stops[0]["z"] + 1e-9 >= abs(v.pos)
        assert len([r for r in v.reqt if r[0] >= t0 and r[1] == "stop"]) == 1, v.reqt
    finally:
        ledger.close()


# ── (2) ceiling: stop refused -2021 with all closes refused -2022 ──────────
@DIRS
def test_ceiling_stop_refused_2021_closes_refused_2022_bounded_one_critical(
    tmp_path, monkeypatch, direction, caplog,
):
    s, v, ledger = _session(tmp_path, monkeypatch, direction)
    try:
        v.fail["stop"] = lambda cid: D.err(-2021, "Order would immediately trigger.")
        v.fail["close"] = lambda cid: D.err(-2022, "ReduceOnly Order is rejected.")
        T._open(s, v)
        t0 = v.t
        wedged_at = None
        closes_at_wedge = None
        while v.t < t0 + 60_000:
            D.run(s, v, v.t, v.t + 10, None, 10)
            if wedged_at is None and s.is_exit_wedged():
                wedged_at = v.t
                closes_at_wedge = len([r for r in v.reqt if r[0] >= t0 and r[1] == "close"])
        assert wedged_at is not None, v.reqt
        closes = [r for r in v.reqt if r[0] >= t0 and r[1] == "close"]
        assert closes_at_wedge is not None
        assert len(closes) == closes_at_wedge, (
            [(r[0] - t0, r[1]) for r in v.reqt if r[0] >= t0],
        )
        assert len(closes) <= s._MAX_EXIT_REJECTION_RETRIES + 1, closes
        assert s.is_exit_wedged()
        ceiling_crit = [
            r for r in caplog.records
            if r.levelname == "CRITICAL" and "retry ceiling" in r.getMessage()
        ]
        assert len(ceiling_crit) == 1, [
            r.getMessage()[:120] for r in ceiling_crit
        ]
        # At most the ceiling's own single stop attempt (the initial placement
        # was already refused).
        assert len([r for r in v.reqt if r[0] >= t0 and r[1] == "stop"]) <= 1, v.reqt
    finally:
        ledger.close()


# ── (3) stop fires during the close of Ctrl+C ────────────────────────────────
@DIRS
def test_stop_fires_during_shutdown_close_no_new_stop_flat_nothing_left(
    tmp_path, monkeypatch, direction,
):
    s, v, ledger = _session(
        tmp_path, monkeypatch, direction, entry=[(5, 0.1)],
    )
    try:
        _open(s, v)
        stop = _live_stops(v)[0]
        beyond = float(stop["sp"]) - v.sign * 50.0
        v.close_plan = [(600, 0.1)]
        t0 = v.t
        s.on_stop()
        s.stop()
        v.at(300, lambda: v.price(beyond))
        v.at(330, lambda: v.price(50_000.0))
        _run(s, v, t0 + 15_000, None)
        reason = runner._wait_for_shutdown_close_booking(s, wait_s=0.0)
        assert not [r for r in v.reqt if r[0] >= t0 and r[1] == "stop"], [
            (r[0] - t0, r[1]) for r in v.reqt if r[0] >= t0
        ]
        assert abs(v.pos) <= 1e-9, (v.pos, v.reqt)
        assert not [o for o in v.o.values() if o.get("live")], _live_stops(v)
        assert reason is None, reason
    finally:
        ledger.close()


# ── (3) close refused at Ctrl+C with a real position: the stop is there ─────
@DIRS
def test_close_refused_at_shutdown_with_real_position_stop_is_there(
    tmp_path, monkeypatch, direction,
):
    s, v, ledger = _session(tmp_path, monkeypatch, direction)
    try:
        _open(s, v)
        v.fail["close"] = lambda cid: D.err(-2022, "ReduceOnly Order is rejected.")
        t0 = v.t
        s.on_stop()
        s.stop()
        _run(s, v, t0 + 8_000, None)
        reason = runner._wait_for_shutdown_close_booking(s, wait_s=0.0)
        assert abs(v.pos) > 1e-9, (v.pos, v.reqt)
        assert len(_live_stops(v)) >= 1, (v.pos, v.reqt)
        assert v.stops() + 1e-9 >= abs(v.pos), (v.pos, v.stops(), v.reqt)
        assert reason and "protective_stop_kept=true" in reason, reason
    finally:
        ledger.close()


# ── (2 follow-up) ceiling mark must not survive into the next position ──────
@DIRS
def test_ceiling_stop_placed_once_again_for_second_position_same_session(
    tmp_path, monkeypatch, direction,
):
    s, v, ledger = _session(tmp_path, monkeypatch, direction)
    try:
        for spec in s._strategies.values():
            spec.cooldown_seconds = 0
        v.fail["stop"] = lambda cid: D.err(-2021, "Order would immediately trigger.")
        v.fail["close"] = lambda cid: D.err(-2022, "ReduceOnly Order is rejected.")
        T._open(s, v)
        t0 = v.t
        while v.t < t0 + 5_000 and not s.is_exit_wedged():
            D.run(s, v, v.t, v.t + 10, None, 10)
        assert s.is_exit_wedged(), v.reqt
        def created_stops():
            return [
                o for o in s.cache.orders()
                if "RTB-LEG:stop_loss" in {str(t) for t in (o.tags or ())}
            ]
        assert len(created_stops()) == 2, v.reqt  # initial + one ceiling retry
        # End the first position flat: a close accepted and filled at the venue.
        v.fail.pop("close", None)
        s.close_all_positions(s._instrument_id)
        v.pump()
        R8._run(s, v, v.t + 500, v.px)
        assert abs(v.pos) <= 1e-9, (v.pos, v.reqt)
        assert s._current_position is None
        assert not s.is_exit_wedged()
        # Second position of the same session: same stop/close refusals.
        v.fail["close"] = lambda cid: D.err(-2022, "ReduceOnly Order is rejected.")
        s._bridge._adapter.set("ohlcv_close", v.px)
        s._evaluate(float(B + v.t + 1_000))
        v.pump()
        R8._run(s, v, v.t + 500, v.px)
        assert abs(v.pos) > 1e-9, v.reqt
        t1 = v.t
        while v.t < t1 + 5_000 and not s.is_exit_wedged():
            D.run(s, v, v.t, v.t + 10, None, 10)
        assert s.is_exit_wedged(), v.reqt
        assert len(created_stops()) == 4, (
            len(created_stops()), v.reqt,
        )
    finally:
        ledger.close()
