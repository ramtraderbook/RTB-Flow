"""T38/S30: one `closePosition` net per episode, against the live venue double."""
import asyncio
import logging
from types import SimpleNamespace as NS

import msgspec
import pytest
from nautilus_trader.adapters.binance.futures.schemas.account import BinanceFuturesAlgoOrder

from backend_nautilus.live import position_net as PN
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R8
from backend_nautilus.tests.test_t22_live import _booked, _cash

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


class NetVenue(D.Venue):
    """Adds Binance's closePosition rules: one per direction (-4130), no
    reduceOnly or quantity with it, size when it fires, cancelled when flat."""

    net_fail = None  # code of a refusal, or "unknown" (applied, answer lost)
    net_sends = 0
    auto_cancel = True
    auto_cancel_delay = 0  # ms; the probe measured 596 at Binance

    def nets(self, live=True):
        return [o for o in self.o.values() if o.get("cp") and (o["live"] or not live)]

    async def new_algo_order(self, **k):
        if k.get("close_position") != "true":
            return await super().new_algo_order(**k)
        assert k.get("reduce_only") is None and k.get("quantity") is None
        o = dict(c=k["client_algo_id"], S=k["side"].value, k="STOP_MARKET", cp=True,
                 q=0.0, q0=0.0, r=True, sp=float(k["trigger_price"]), z=0.0, algo=True,
                 wt=k["working_type"])
        self.net_sends += 1

        def f():
            if isinstance(self.net_fail, int):
                raise D.err(self.net_fail)
            if abs(self.pos) <= 1e-9:  # probe: refused while flat (-4509)
                raise D.err(-4509, "Time in Force (TIF) GTE can only be used with open positions.")
            if any(x["S"] == o["S"] and not x.get("oid") for x in self.nets()):
                raise D.err(-4130)
            if self.beyond(o):
                raise D.err(-2021)
            o["aid"] = next(self.aid)
            o["live"] = True
            self.o[o["c"]] = o
            self.algo(o, "NEW")
            if self.net_fail == "unknown":
                raise D.err(-1007)
            return NS(algoId=o["aid"])
        return await self.call("net", o["c"], f)

    def trigger(self, o):
        if o.get("cp"):
            o["q"] = o["q0"] = round(abs(self.pos), 3)
        super().trigger(o)

    def fill(self, o, q):
        super().fill(o, q)
        if self.auto_cancel and abs(self.pos) <= 1e-9:
            if self.auto_cancel_delay:
                self.at(self.auto_cancel_delay, self._expire_nets)
            else:
                self._expire_nets()

    def _expire_nets(self):
        if abs(self.pos) > 1e-9:
            return
        for net in self.nets():
            if not net.get("oid") and net["live"]:
                net["live"] = False
                self.algo(net, "EXPIRED")

    def _algo_report(self, o):
        report = super()._algo_report(o)
        if not o.get("cp"):
            return report
        # Wire format of the probe: quantity "0.0000"/"0.0", actualOrderId "",
        # side plain text, reduceOnly true.
        status = "NEW" if o["live"] else ("FINISHED" if o.get("oid") else "EXPIRED")
        qty = "%.4f" % o["q0"] if o.get("oid") or not o["live"] else "0.0000"
        return msgspec.convert(dict(
            algoId=o["aid"], clientAlgoId=o["c"], algoType="CONDITIONAL",
            orderType="STOP_MARKET", symbol="BTCUSDT", side=o["S"],
            positionSide="BOTH", timeInForce="GTE_GTC", quantity=qty,
            algoStatus=status, triggerPrice="%.1f" % o["sp"], price="0.00",
            workingType="CONTRACT_TRIGGER", priceMatch="NONE",
            closePosition=True, priceProtect=False, reduceOnly=True,
            selfTradePreventionMode="EXPIRE_MAKER",
            createTime=D.B + 1000, updateTime=D.B + self.t,
            triggerTime=0, goodTillDate=0,
            actualOrderId=str(o["oid"]) if o.get("oid") else "",
        ), BinanceFuturesAlgoOrder)


def _open(tmp_path, direction, t=16_500, **attrs):
    original, D.Venue = D.Venue, NetVenue
    try:
        s, v = D.make(tmp_path, direction)
    finally:
        D.Venue = original
    v.sign = 1 if direction == "LONG" else -1
    for name, value in attrs.items():
        setattr(v, name, value)
    PN.install_position_net(s, v.client, v.loop)
    D.enter(s, v)
    R8._run(s, v, t, 50_000.0)
    assert v.pos != 0
    return s, v


def _working_stops(v):
    return [o for o in v.o.values() if o.get("algo") and not o.get("cp") and o["live"]]


@DIRS
def test_one_net_beyond_the_initial_stop_and_the_working_stop_untouched(tmp_path, direction):
    s, v = _open(tmp_path, direction)
    [net] = v.nets(live=False)
    [stop] = _working_stops(v)
    assert net["c"].startswith("RTBNET-") and net["wt"] == "CONTRACT_PRICE"
    assert net["S"] == stop["S"] == ("SELL" if v.sign > 0 else "BUY")
    initial = s._current_position.initial_sl
    assert net["sp"] == pytest.approx(initial * (1 - v.sign * .002), abs=.1)
    R8._run(s, v, v.t + 20_000, v.px)
    assert v.nets(live=False) == [net] and net["live"] and _working_stops(v) == [stop]
    assert s._live_position_net.state == "working"
    assert s.live_episode_status()["intervened"] is False
    assert s.live_episode_status()["foreign_position"] is None


@DIRS
def test_cancelled_when_the_bot_closes(tmp_path, direction):
    s, v = _open(tmp_path, direction)
    s._submit_native_exit(D.ExitSignal("max_hold_time", v.px), v.px, D.B + v.t)
    R8._run(s, v, v.t + 15_000, v.px)
    assert v.pos == 0 and not v.nets()
    assert s._live_position_net.state == "none"
    assert [r["exit_reason"] for r in s.native_trade_history] == ["max_hold_time"]


@DIRS
def test_hand_add_without_working_stop_the_net_closes_all(tmp_path, direction):
    from backend_nautilus.tests.test_t22_live import _hand

    s, v = _open(tmp_path, direction)
    _hand(v, "BUY" if v.sign > 0 else "SELL", .05, "web_add", price=v.px)
    R8._run(s, v, v.t + 15_000, v.px)
    v.drop = lambda m: True
    for stop in _working_stops(v):
        stop["live"] = False
    v.price(v.nets()[0]["sp"] - v.sign * 1.0)
    v.drop = None
    R8._run(s, v, v.t + 30_000, v.px)
    assert v.pos == 0 and s._current_position is None
    assert not [o for o in v.o.values() if o["live"]]
    assert _booked(s) == pytest.approx(_cash(v), abs=.02)


@DIRS
@pytest.mark.parametrize("stream", ["delivered", "lost"])
def test_a_fired_net_is_an_own_exit_of_the_episode(tmp_path, direction, stream):
    s, v = _open(tmp_path, direction)
    for stop in _working_stops(v):  # vanished without notice
        stop["live"] = False
    if stream == "lost":
        v.drop = lambda m: True
    v.price(v.nets()[0]["sp"] - v.sign * 1.0)
    R8._run(s, v, v.t + 100, v.px)
    v.drop = None
    R8._run(s, v, v.t + 30_000, v.px)
    assert v.pos == 0 and s._current_position is None
    assert not [o for o in v.o.values() if o["live"]]
    assert [r["exit_reason"] for r in s.native_trade_history] == ["position_net"]
    assert not any(r.get("intervened") for r in s.native_trade_history)
    assert _booked(s) == pytest.approx(_cash(v), abs=.02)
    assert s._live_position_net.state == "none"


@DIRS
def test_both_stops_firing_together_end_flat(tmp_path, direction):
    s, v = _open(tmp_path, direction)
    v.price(v.nets()[0]["sp"] - v.sign * 50.0)
    R8._run(s, v, v.t + 30_000, v.px)
    assert v.pos == 0 and all(row[3] * v.sign >= -1e-9 for row in v.hist)
    assert not [o for o in v.o.values() if o["live"]]
    assert _booked(s) == pytest.approx(_cash(v), abs=.02)


@pytest.mark.parametrize("fail,state,sends", [(-4003, "refused", 2), ("unknown", "working", 2)])
def test_refusal_or_unknown_answer_one_retry(tmp_path, caplog, fail, state, sends):
    caplog.set_level(logging.WARNING, logger=PN.__name__)
    s, v = _open(tmp_path, "LONG", net_fail=fail)
    R8._run(s, v, v.t + 15_000, v.px)
    assert (s._live_position_net.state, v.net_sends) == (state, sends)
    assert ("position net refused" in caplog.text) == (state == "refused")
    [stop] = _working_stops(v)
    assert stop["q"] == pytest.approx(abs(v.pos))


def test_a_foreign_close_position_stop_is_not_adopted(tmp_path):
    s, v = _open(tmp_path, "LONG", net_fail=-4130)
    R8._run(s, v, v.t + 5_000, v.px)
    assert s._live_position_net.state == "refused" and len(_working_stops(v)) == 1


def test_the_net_is_not_the_cover_of_the_working_stop(tmp_path):
    s, v = _open(tmp_path, "LONG")
    rows = [v._algo_report(o) for o in v.o.values() if o.get("algo") and o["live"]]
    positions = v.loop.run_until_complete(v.client._http_account.__class__
                                          .query_futures_position_risk(v))
    stop = _working_stops(v)[0]["c"]
    rec = s._live_mass_status_reconciler
    assert rec._other_stops_cover(stop, rows, positions) is False


@DIRS
def test_no_net_on_a_hand_position(tmp_path, direction):
    from backend_nautilus.tests.test_t22_live import _hand

    original, D.Venue = D.Venue, NetVenue
    try:
        s, v = D.make(tmp_path, direction)
    finally:
        D.Venue = original
    PN.install_position_net(s, v.client, v.loop)
    _hand(v, "BUY", .05, "web_hand", price=50_000.0)
    R8._run(s, v, 30_000, 50_000.0)
    assert v.net_sends == 0 and s._live_position_net.state == "none"


@DIRS
@pytest.mark.parametrize("how", ["close", "session_end"])
def test_our_own_cancel_when_flat(tmp_path, direction, how):
    """Without relying on the venue cancelling it."""
    s, v = _open(tmp_path, direction, auto_cancel=False)
    if how == "close":
        s._submit_native_exit(D.ExitSignal("max_hold_time", v.px), v.px, D.B + v.t)
    else:
        s.stop()
    R8._run(s, v, v.t + 15_000, v.px)
    for _ in range(3):  # the stop-time check polls on the real loop
        v.loop.run_until_complete(asyncio.sleep(0.15))
        R8._run(s, v, v.t + 1_000, v.px)
    assert v.pos == 0 and not v.nets()


def test_an_armed_start_refuses_with_the_net_resting(tmp_path):
    import scripts.run_live_nautilus as runner

    s, v = _open(tmp_path, "LONG")
    net = v._algo_report(v.nets()[0])

    class Api:
        async def query_open_orders(self, symbol):
            return []

        async def query_open_algo_orders(self, symbol):
            return [net]

        async def query_futures_position_risk(self, symbol):
            return []

    reason = runner._native_bracket_venue_precheck("k", "s", None, api_factory=Api)
    assert "1 open algo order" in reason


def test_paper_installs_nothing():
    strategy = NS(_instrument_id=None)
    PN.install_position_net(strategy, NS(), object())
    assert not hasattr(strategy, "_live_position_net")


def test_a_read_older_than_the_net_never_cancels_it(tmp_path):
    s, v = _open(tmp_path, "LONG")
    s._live_position_net.on_venue_read([], False)
    R8._run(s, v, v.t + 2_000, v.px)
    assert len(v.nets()) == 1 and s._live_position_net.state == "working"


def test_a_stale_close_event_keeps_the_net_of_the_open_position(tmp_path):
    s, v = _open(tmp_path, "LONG")
    s._live_position_net.on_flat()
    R8._run(s, v, v.t + 2_000, v.px)
    assert len(v.nets()) == 1 and s._live_position_net.state == "working"


def _slow_query(v, delay_ms):
    """query_algo_order answers after ``delay_ms`` of simulated time."""
    original = v.query_algo_order

    async def slow(**k):
        fut = v.loop.create_future()

        async def go():
            try:
                fut.set_result(await original(**k))
            except Exception as exc:
                fut.set_exception(exc)

        v.at(delay_ms, lambda: v.loop.create_task(go()))
        return await fut

    v.query_algo_order = slow


def _close_then_enter(s, v):
    """Bot closes, venue flat; the session can enter again at once."""
    s._submit_native_exit(D.ExitSignal("max_hold_time", v.px), v.px, D.B + v.t)
    t = v.t + 100
    while v.pos != 0 and t < v.t + 5_000:
        t += 10
        D.tick(s, v, t, v.px)
    assert v.pos == 0 and s._current_position is None, v.pos
    for x in s._strategies.values():
        x.cooldown_seconds = 0.0
    s._last_signal_time.clear()
    s._bridge._adapter.set("ohlcv_close", 50_000.0 + (t % 9) + 1)
    t += 30
    D.tick(s, v, t, 50_000.0)
    t += 30
    D.tick(s, v, t, 50_000.0)
    return t


@DIRS
def test_real_4509_flat_is_none_not_refused(tmp_path, direction, caplog):
    caplog.set_level(logging.WARNING, logger=PN.__name__)
    s, v = _open(tmp_path, direction, net_fail=-4509)
    R8._run(s, v, v.t + 2_000, 50_000.0)
    assert s._live_position_net.state == "none"
    assert v.net_sends == 1  # no retry
    assert "position net refused" not in caplog.text


@DIRS
def test_manual_position_after_close_is_not_touched_by_leftover_net(tmp_path, direction):
    from backend_nautilus.tests.test_t22_live import _hand

    s, v = _open(tmp_path, direction, cool=0.0)
    v.auto_cancel_delay = 596
    net = v.nets(live=False)[0]
    _slow_query(v, 300)
    s._submit_native_exit(D.ExitSignal("max_hold_time", v.px), v.px, D.B + v.t)
    t = v.t + 100
    while v.pos != 0 and t < v.t + 5_000:
        t += 10
        D.tick(s, v, t, v.px)
    assert v.pos == 0 and s._current_position is None and v.nets()
    t += 10
    _hand(v, "BUY" if v.sign > 0 else "SELL", .05, "web_after", price=v.px)
    t += 30
    D.tick(s, v, t, v.px)
    t += 10
    v.px = net["sp"] - v.sign * 1.0
    v.price(v.px)
    D.tick(s, v, t, v.px)
    R8._run(s, v, t + 2_000, v.px)
    assert abs(v.pos) == pytest.approx(.05)
    assert v.o["web_after"]["z"] == pytest.approx(.05)
    assert not [o for o in v.nets() if o.get("oid")]


@DIRS
def test_restart_with_slow_settle_does_not_lose_the_new_net(tmp_path, direction):
    s, v = _open(tmp_path, direction, cool=0.0)
    v.auto_cancel_delay = 596
    net1 = v.nets(live=False)[0]["c"]
    _slow_query(v, 500)
    t = _close_then_enter(s, v)
    assert v.pos != 0
    R8._run(s, v, t + 3_000, 50_000.0)
    live = v.nets()
    assert len(live) == 1
    assert live[0]["c"] != net1 and s._live_position_net.cid == live[0]["c"]
    assert s._live_position_net.state == "working"


@DIRS
def test_net_gone_at_venue_while_open_is_not_still_working(tmp_path, direction):
    s, v = _open(tmp_path, direction)
    net = v.nets()[0]
    net["live"] = False  # vanished without our cancel
    R8._run(s, v, v.t + 5_000, 50_000.0)
    assert s._live_position_net.state != "working"


@DIRS
def test_missed_flat_retires_the_old_net_before_the_new_one(tmp_path, direction):
    """Flat missed (no on_flat, no venue read): the old net is retired and
    replaced by one with the trigger of the second episode."""
    s, v = _open(tmp_path, direction, cool=0.0)
    v.auto_cancel_delay = 600
    net = s._live_position_net
    net1 = v.nets(live=False)[0]
    trigger1 = net1["sp"]
    net.on_flat = lambda: None  # the flat of episode 1 is missed
    s._submit_native_exit(D.ExitSignal("max_hold_time", v.px), v.px, D.B + v.t)
    t = v.t + 100
    while v.pos != 0 and t < v.t + 5_000:
        t += 10
        D.tick(s, v, t, v.px)
    assert v.pos == 0 and s._current_position is None and v.nets()
    for x in s._strategies.values():
        x.cooldown_seconds = 0.0
    s._last_signal_time.clear()
    v.px = 50_200.0
    s._bridge._adapter.set("ohlcv_close", 50_201.0)
    t += 30
    D.tick(s, v, t, v.px)
    t += 30
    D.tick(s, v, t, v.px)
    del net.on_flat
    assert v.pos != 0
    assert s._current_position.initial_sl != 50_200.0 - (50_000.0 - 50_000.0)
    expected = float(s._current_position.initial_sl) * (1 - v.sign * .002)
    R8._run(s, v, t + 5_000, v.px)
    nets = v.nets()
    assert len(nets) == 1 and nets[0]["c"] != net1["c"]
    assert nets[0]["sp"] == pytest.approx(expected, abs=.1)
    assert net.state == "working" and net.cid == nets[0]["c"]


@DIRS
def test_retired_ids_do_not_grow_over_episodes(tmp_path, direction):
    s, v = _open(tmp_path, direction, cool=0.0)
    net = s._live_position_net
    old_cids = {v.nets(live=False)[0]["c"]}
    for _ in range(4):
        t = _close_then_enter(s, v)
        R8._run(s, v, t + 2_000, 50_000.0)
        old_cids.add(v.nets(live=False)[-1]["c"])
    gone = old_cids - {o["c"] for o in v.nets()}
    assert len(net._retired) <= 1, net._retired
    assert not (net._retired & gone), (net._retired, gone)


@DIRS
def test_4130_wait_is_bounded_in_requests(tmp_path, direction):
    s, v = _open(tmp_path, direction, cool=0.0)
    v.auto_cancel_delay = 600
    net = s._live_position_net
    net1 = v.nets(live=False)[0]
    rec = s.__dict__.get("_live_mass_status_reconciler")

    async def _no_read(now_ms):  # only the net's queries are counted
        return {"discarded": True, "reason": "test"}

    if rec is not None:
        rec._read_venue = _no_read
    v.fail["cancel_stop"] = (
        lambda c: D.err(-1008, "overloaded") if str(c).startswith(PN.NET_PREFIX) else None
    )  # the old net keeps resting
    calls = []
    original = v.query_open_algo_orders

    async def counted(**k):
        calls.append(1)
        return await original(**k)

    v.query_open_algo_orders = counted
    t = _close_then_enter(s, v)
    assert v.pos != 0
    for _ in range(26):  # the 2 s wait runs while the venue queue advances
        v.loop.run_until_complete(asyncio.sleep(0.1))
        t += 20
        D.tick(s, v, t, v.px)
    assert 1 <= len(calls) <= 12, len(calls)
    assert net.state == "refused" and net.cid != net1["c"]


# ── T45: maker LIMIT entry net parity (single slice, query path, market) ──


def _bar_close_net_session(tmp_path, direction, monkeypatch, *, eo="market",
                           entry=None, brackets=True, maker=True):
    from backend_nautilus.signals.execution_config import ExecutionConfig
    from backend_nautilus.tests import test_intrabar_partial_entries as H

    original_venue, D.Venue = D.Venue, NetVenue
    build = H._build
    monkeypatch.setattr(
        H, "_build", lambda *a, **k: build(*a, **{**k, "mode": "bar_close"}),
    )
    try:
        s, v = D.make(tmp_path, direction, eo=eo, entry=entry)
    finally:
        D.Venue = original_venue
    v.sign = 1 if direction == "LONG" else -1
    s._native_bracket_exits = brackets
    if maker:
        for spec in s._strategies.values():
            spec.execution = ExecutionConfig(
                entry_order="limit", entry_offset_bps=1.0,
                entry_timeout_seconds=10,
            )
    PN.install_position_net(s, v.client, v.loop)
    D.tick(s, v, 1_000, 50_000.0)
    s._bridge._adapter.set("ohlcv_close", 50_000.0)
    s._evaluate(float(D.B + v.t))
    v.pump()
    return s, v


def _assert_one_net(s, v):
    nets = v.nets(live=False)
    assert len(nets) == 1, (len(nets), v.reqt)
    [net] = nets
    initial = s._current_position.initial_sl
    assert net["sp"] == pytest.approx(initial * (1 - v.sign * .002), abs=.1)
    assert v.net_sends == 1
    return net


@DIRS
def test_maker_limit_entry_single_fill_places_the_net_once(tmp_path, direction, monkeypatch):
    s, v = _bar_close_net_session(
        tmp_path, direction, monkeypatch, entry=[(5, 0.1)],
    )
    R8._run(s, v, v.t + 2_000, 50_000.0)
    assert v.pos == pytest.approx(v.sign * 0.1)
    _assert_one_net(s, v)
    assert s._live_position_net.state == "working"
    assert len(_working_stops(v)) == 1


@DIRS
def test_maker_limit_entry_filled_in_slices_places_one_net(tmp_path, direction, monkeypatch):
    s, v = _bar_close_net_session(
        tmp_path, direction, monkeypatch,
        entry=[(5, 0.049), (50, 0.049), (120, 0.002)],
    )
    R8._run(s, v, v.t + 2_500, 50_000.0)
    assert v.pos == pytest.approx(v.sign * 0.1)
    _assert_one_net(s, v)
    assert len(_working_stops(v)) == 1


@DIRS
def test_maker_limit_entry_fill_found_by_query_places_the_net(tmp_path, direction, monkeypatch):
    s, v = _bar_close_net_session(
        tmp_path, direction, monkeypatch, entry=[(5, 0.1)],
    )
    v.drop = lambda m: m.get("e") == "ORDER_TRADE_UPDATE"
    R8._run(s, v, v.t + 3_000, 50_000.0)
    assert v.pos == pytest.approx(v.sign * 0.1)
    assert s._native_open_trade is not None
    _assert_one_net(s, v)
    assert len(_working_stops(v)) == 1


@DIRS
def test_bar_close_market_entry_native_brackets_places_the_net(tmp_path, direction, monkeypatch):
    s, v = _bar_close_net_session(
        tmp_path, direction, monkeypatch, eo="market", entry=[(5, 0.1)],
        maker=False,
    )
    R8._run(s, v, v.t + 2_000, 50_000.0)
    assert v.pos == pytest.approx(v.sign * 0.1)
    _assert_one_net(s, v)
    assert len(_working_stops(v)) == 1


def test_maker_single_slice_net_is_cancelled_when_position_ends(tmp_path, monkeypatch):
    s, v = _bar_close_net_session(
        tmp_path, "LONG", monkeypatch, entry=[(5, 0.1)],
    )
    R8._run(s, v, v.t + 2_000, 50_000.0)
    _assert_one_net(s, v)
    s._submit_native_exit(D.ExitSignal("max_hold_time", v.px), v.px, D.B + v.t)
    R8._run(s, v, v.t + 15_000, v.px)
    assert v.pos == 0 and not v.nets()
    assert s._live_position_net.state == "none"


@DIRS
def test_maker_without_native_brackets_places_no_net(tmp_path, direction, monkeypatch):
    s, v = _bar_close_net_session(
        tmp_path, direction, monkeypatch, entry=[(5, 0.1)], brackets=False,
    )
    R8._run(s, v, v.t + 2_000, 50_000.0)
    assert v.pos == pytest.approx(v.sign * 0.1)
    assert v.nets(live=False) == []
    assert v.net_sends == 0
    assert s._live_position_net.state == "none"
