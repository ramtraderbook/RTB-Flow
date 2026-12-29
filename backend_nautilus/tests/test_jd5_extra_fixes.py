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
    return [
        o for o in v.o.values()
        if o.get("algo") and o["live"] and not o.get("oid") and not o.get("cp")
    ]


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


# ── L169: a false cancel notice must keep watching the working stop ──────────
def _wait_reads(s, v, ms, dt=10):
    t1 = v.t + ms
    while v.t < t1:
        D.run(s, v, v.t, min(t1, v.t + dt), v.px, dt)


def _false_cancel(s, v, stop):
    v.algo(stop, "CANCELED")  # notice only: the venue keeps the stop live


def _watch_shown(s, v, stop):
    # The false notice's 2 s proof bound expires, the watch begins and a
    # complete read shows the stop working at the venue.
    _wait_reads(s, v, 3_000)
    assert s.__dict__.get("_bar_close_unproven_stop"), v.reqt
    assert stop["live"] is True


def _silent_loss(s, v, stop, delay_ms=0):
    if delay_ms:
        _wait_reads(s, v, delay_ms, dt=50)
    stop["live"] = False  # gone without any report
    t0 = v.t
    _wait_reads(s, v, 9_000, dt=10)
    new = [o for o in _live_stops(v) if o["c"] != stop["c"]]
    return t0, new


@DIRS
@pytest.mark.parametrize("delay_ms", [3_000, 30_000, 300_000])
def test_false_cancel_read_shows_then_silent_loss_restores_exactly_one(
    tmp_path, monkeypatch, direction, delay_ms,
):
    s, v, ledger = _session(tmp_path, monkeypatch, direction)
    try:
        _open(s, v)
        stop = _live_stops(v)[0]
        _false_cancel(s, v, stop)
        _watch_shown(s, v, stop)
        # delay_ms counts from the notice; the first 3 s already elapsed.
        t0, new = _silent_loss(s, v, stop, max(0, delay_ms - 3_000))
        assert len(new) == 1, (delay_ms, v.reqt, [o["c"] for o in _live_stops(v)])
        assert new[0]["q"] - new[0]["z"] + 1e-9 >= abs(v.pos)
        stops = [r for r in v.reqt if r[0] >= t0 and r[1] == "stop"]
        assert len(stops) == 1, (delay_ms, stops, v.reqt)
        assert abs(v.pos) == pytest.approx(0.004)
        assert s._current_position is not None
    finally:
        ledger.close()


@DIRS
def test_false_cancel_watch_restores_twice_in_one_position(
    tmp_path, monkeypatch, direction,
):
    s, v, ledger = _session(tmp_path, monkeypatch, direction)
    try:
        _open(s, v)
        stop = _live_stops(v)[0]
        _false_cancel(s, v, stop)
        _watch_shown(s, v, stop)
        t0, new = _silent_loss(s, v, stop)
        assert len(new) == 1, (v.reqt, _live_stops(v))
        second = new[0]
        _false_cancel(s, v, second)
        _wait_reads(s, v, 3_000)
        assert s.__dict__.get("_bar_close_unproven_stop"), v.reqt
        t1, new2 = _silent_loss(s, v, second)
        assert len(new2) == 1 and new2[0]["c"] != stop["c"], (
            v.reqt, [o["c"] for o in _live_stops(v)],
        )
        assert [r for r in v.reqt if r[0] >= t0 and r[1] == "stop"] == [
            r for r in v.reqt if r[0] >= t0 and r[1] == "stop" and r[0] < t1
        ] + [r for r in v.reqt if r[0] >= t1 and r[1] == "stop"]
        assert len([r for r in v.reqt if r[0] >= t0 and r[1] == "stop"]) == 2, v.reqt
        assert abs(v.pos) == pytest.approx(0.004)
    finally:
        ledger.close()


@DIRS
def test_false_cancel_one_stale_flat_read_never_cancels_working_stop(
    tmp_path, monkeypatch, direction,
):
    s, v, ledger = _session(tmp_path, monkeypatch, direction)
    try:
        _open(s, v)
        stop = _live_stops(v)[0]
        _false_cancel(s, v, stop)
        _watch_shown(s, v, stop)
        rec = s._live_mass_status_reconciler
        orig = v.query_futures_position_risk
        stale = {"left": 1}
        import msgspec
        from nautilus_trader.adapters.binance.futures.schemas.account import (
            BinanceFuturesPositionRisk,
        )

        async def one_flat(symbol=None, **k):
            rows = await orig(symbol=symbol, **k)
            if stale["left"]:
                stale["left"] -= 1
                return [msgspec.convert(dict(
                    symbol="BTCUSDT", positionSide="BOTH", positionAmt="0.000",
                    entryPrice="50000", markPrice="50000", unRealizedProfit="0",
                    liquidationPrice="0", isolatedMargin="0", updateTime=B + v.t,
                ), BinanceFuturesPositionRisk)]
            return rows

        v.query_futures_position_risk = one_flat
        t0 = v.t
        rec.request_read()
        _wait_reads(s, v, 12_000, dt=10)
        rec.request_read()
        _wait_reads(s, v, 2_000, dt=10)
        assert stale["left"] == 0
        assert not [r for r in v.reqt if r[0] >= t0 and r[1] == "cancel_stop"], v.reqt
        assert stop["live"] is True
        assert [o["c"] for o in _live_stops(v)] == [stop["c"]], v.reqt
    finally:
        ledger.close()


@DIRS
@pytest.mark.parametrize("notice", ["normal", "late", "lost", "read_between"])
def test_false_cancel_then_stop_fires_flat_one_closed_row_nothing_left(
    tmp_path, monkeypatch, direction, notice,
):
    s, v, ledger = _session(tmp_path, monkeypatch, direction)
    try:
        _open(s, v)
        stop = _live_stops(v)[0]
        _false_cancel(s, v, stop)
        _watch_shown(s, v, stop)
        held = []
        if notice != "normal":
            def hold(m):
                o = m.get("o") or {}
                cid = o.get("c") or o.get("caid")
                if cid == stop["c"]:
                    held.append(m)
                    return True
                return False
            v.drop = hold
        v.px = float(stop["sp"]) - v.sign * 120.0
        v.trigger(stop)
        _wait_reads(s, v, 5_500, dt=10)
        if notice in ("late", "read_between"):
            # A complete read after the fill must not place a new stop.
            assert not [r for r in v.reqt if r[1] == "stop" and r[0] >= v.t - 6_000], v.reqt
            v.drop = None
            for m in held:
                v.client._handle_user_ws_message(__import__("json").dumps(m).encode())
            v.pump()
        elif notice == "lost":
            v.drop = None  # reports are gone for ever
        _wait_reads(s, v, 15_000, dt=10)
        assert abs(v.pos) <= 1e-9, (v.pos, v.reqt)
        assert s._current_position is None
        assert not _live_stops(v), _live_stops(v)
        assert not [o for o in v.o.values() if o.get("algo") and o["live"]], v.reqt
        rows = [r for r in s.native_trade_history if r.get("status") == "CLOSED"]
        assert len(rows) == 1, rows
        booked = sum(float(r.get("realized_pnl") or 0) for r in rows)
        venue = sum(
            (1 if o["S"] == "SELL" else -1) * q * px - q * px * 0.0005
            for _tid, _t, o, q, px in v.trades
        )
        assert booked == pytest.approx(venue, abs=1e-6), (booked, venue, rows)
    finally:
        ledger.close()


@DIRS
def test_false_expiry_of_target_then_close_leaves_nothing(
    tmp_path, monkeypatch, direction,
):
    s, v, ledger = _session(tmp_path, monkeypatch, direction)
    try:
        _open(s, v)
        target = next(
            o for o in v.o.values()
            if o.get("k") == "LIMIT" and o.get("r") and o.get("live")
        )
        v.otu(target, "EXPIRED", "EXPIRED")  # notice only; venue still has it
        _wait_reads(s, v, 3_000, dt=10)
        assert target["live"] is True
        t0 = v.t
        s._submit_native_exit(
            __import__("backend_nautilus.signals.exit_manager", fromlist=["ExitSignal"]).ExitSignal(
                "max_hold_time", v.px,
            ),
            v.px, B + v.t,
        )
        v.pump()
        _wait_reads(s, v, 18_000, dt=10)
        assert abs(v.pos) <= 1e-9, (v.pos, v.reqt)
        assert s._current_position is None
        assert not [o for o in v.o.values() if o.get("live")], (
            [(o["k"], o["c"], o["z"], o["q"]) for o in v.o.values() if o.get("live")],
            v.reqt,
        )
        assert target["live"] is False, v.reqt
    finally:
        ledger.close()


@DIRS
def test_false_cancel_then_ordinary_stop_move_keeps_one_stop(
    tmp_path, monkeypatch, direction,
):
    from nautilus_trader.model.enums import OrderSide

    s, v, ledger = _session(tmp_path, monkeypatch, direction)
    try:
        _open(s, v)
        stop = _live_stops(v)[0]
        _false_cancel(s, v, stop)
        _watch_shown(s, v, stop)
        rec = s._live_mass_status_reconciler
        assert stop["c"] not in rec._final_absence_cids  # nothing while open
        # Bar_close live never amends a STOP_MARKET; an ordinary replacement
        # changes the bracket id (old stop cancelled, new stop submitted).
        old = s.cache.order(__import__(
            "nautilus_trader.model.identifiers", fromlist=["ClientOrderId"],
        ).ClientOrderId(stop["c"]))
        inst = s.cache.instrument(s._instrument_id)
        side = OrderSide.SELL if direction == "LONG" else OrderSide.BUY
        trigger = s._stop_trigger_price(s._current_position.current_sl, inst)
        old_live = stop["live"]
        stop["live"] = False  # ordinary move retired the old order at the venue
        assert s._submit_bracket_sl(
            side, s._safe_native_quantity(abs(v.pos)), trigger,
        ) is True
        rec.request_read()
        _wait_reads(s, v, 8_000, dt=10)
        assert len(_live_stops(v)) == 1, (v.reqt, [o["c"] for o in _live_stops(v)])
        new = _live_stops(v)[0]
        assert new["c"] != stop["c"]
        assert not s.__dict__.get("_bar_close_unproven_stop"), v.reqt
        assert old_live is True  # the false notice had never retired it
        assert old is not None and new["q"] - new["z"] + 1e-9 >= abs(v.pos)
        # The old id is handed over only when the position really closes.
        from backend_nautilus.signals.exit_manager import ExitSignal
        s._submit_native_exit(ExitSignal("max_hold_time", v.px), v.px, B + v.t)
        v.pump()
        _wait_reads(s, v, 12_000, dt=10)
        assert abs(v.pos) <= 1e-9, v.reqt
        assert stop["c"] in rec._final_absence_cids, v.reqt
        assert not _live_stops(v)
    finally:
        ledger.close()


@DIRS
def test_false_cancel_with_fixed_close_position_net_keeps_net_working(
    tmp_path, monkeypatch, direction,
):
    from backend_nautilus.live import position_net as PN
    from backend_nautilus.tests.test_t38_position_net import NetVenue

    original, D.Venue = D.Venue, NetVenue
    try:
        s, v, ledger = _session(tmp_path, monkeypatch, direction)
    finally:
        D.Venue = original
    try:
        PN.install_position_net(s, v.client, v.loop)
        _open(s, v)
        assert len(s._live_position_net and v.nets()) == 1
        net = v.nets()[0]
        stop = _live_stops(v)[0]
        _false_cancel(s, v, stop)
        _watch_shown(s, v, stop)
        assert net["live"] is True and s._live_position_net.state == "working"
        t0, new = _silent_loss(s, v, stop)
        assert len(new) == 1, v.reqt
        assert net["live"] is True, v.reqt
        assert s._live_position_net.state == "working", v.reqt
        assert abs(v.pos) == pytest.approx(0.004)
    finally:
        ledger.close()


@DIRS
def test_on_stop_backtest_cancels_all_brackets_then_closes_live_keeps_stop(
    tmp_path, monkeypatch, direction,
):
    # Backtest: same requests and order as on master (stop + targets, then close).
    s, v, ledger = _session(tmp_path, monkeypatch, direction)
    try:
        _open(s, v)
        stop = _live_stops(v)[0]
        target_ids = [
            str(getattr(s, a))
            for a in ("_bracket_tp1_id", "_bracket_tp2_id")
            if getattr(s, a, None) is not None
        ]
        assert target_ids, v.reqt
        s._config.live_mode = False
        s._native_bracket_exits = True
        v.lat = v.ack = 1
        t0, n0 = v.t, len(v.reqt)
        s.on_stop()
        _run(s, v, t0 + 50, None)
        reqs = [(k, c) for _t, k, c in v.reqt[n0:] if k in ("cancel_stop", "cancel", "close")]
        assert reqs[:1] == [("cancel_stop", stop["c"])], reqs
        assert reqs[1:1 + len(target_ids)] == [
            ("cancel", cid) for cid in target_ids
        ], reqs
        assert reqs[1 + len(target_ids):2 + len(target_ids)] and reqs[
            1 + len(target_ids)
        ][0] == "close", reqs
    finally:
        ledger.close()

    # Live: the working stop stays until the close fills; targets are cancelled.
    s, v, ledger = _session(tmp_path, monkeypatch, direction)
    try:
        _open(s, v)
        stop = _live_stops(v)[0]
        v.fail["close"] = lambda cid: D.err(-2022, "ReduceOnly Order is rejected.")
        v.lat = v.ack = 1
        t0, n0 = v.t, len(v.reqt)
        s.on_stop()
        _run(s, v, t0 + 50, None)
        reqs = [(k, c) for _t, k, c in v.reqt[n0:] if k in ("cancel_stop", "cancel", "close")]
        assert not [r for r in reqs if r[0] == "cancel_stop"], reqs
        assert stop["live"] is True, v.reqt
        assert s.__dict__.get("_shutdown_keep_stop") is True
    finally:
        ledger.close()
