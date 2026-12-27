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
            for net in self.nets():
                if not net.get("oid"):
                    net["live"] = False
                    self.algo(net, "EXPIRED")

    def _algo_report(self, o):
        report = super()._algo_report(o)
        if not o.get("cp"):
            return report
        row = msgspec.to_builtins(report)
        row.update(quantity=None, reduceOnly=False, closePosition=True)
        return msgspec.convert(row, BinanceFuturesAlgoOrder)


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
