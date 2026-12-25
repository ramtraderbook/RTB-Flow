"""Ninth verifier round (target: backend_nautilus/tests/). S6, S19, S20, S21: one booking per venue
trade, a clock that moves during the session, and a cancel of an order that the venue already knew."""
import asyncio
import json
from types import SimpleNamespace as NS

import pytest
from nautilus_trader.adapters.binance.futures.execution import BinanceFuturesExecutionClient
from nautilus_trader.model.events import OrderFilled

from backend_nautilus.live import binance_exec_client as BC
from backend_nautilus.live.data_pump import DataDelayMonitor
from backend_nautilus.signals.exit_manager import ExitSignal
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R8

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


def _is_trade(m):
    return m["e"] == "ORDER_TRADE_UPDATE" and m["o"]["x"] == "TRADE"


def _assert_booked_like_the_venue(v):
    """Order by order: the same trades, quantities, prices and fees, each once."""
    seen = []
    for order in v.cache.orders():
        fills = [e for e in order.events if isinstance(e, OrderFilled)]
        venue = {str(t): (q, px) for t, _, o, q, px in v.trades if o["c"] == str(order.client_order_id)}
        assert {str(e.trade_id) for e in fills} == set(venue), order
        for e in fills:
            seen.append(str(e.trade_id))
            qty, px = venue[str(e.trade_id)]
            assert (float(e.last_qty), float(e.last_px)) == pytest.approx((qty, px))
            assert float(e.commission) == pytest.approx(qty * px * .0005)
    assert len(seen) == len(set(seen)) == len(v.trades)


@DIRS
@pytest.mark.parametrize("when", ["before_the_answer", "after_the_answer", "after_the_repair"])
def test_the_stream_and_the_read_bring_the_same_trade(tmp_path, direction, when):  # S20
    s, v = R8._open(tmp_path, direction, 16_500)
    kept, delivered, query = [], [], v.query_user_trades
    v.drop = lambda m: _is_trade(m) and (kept.append(m) or True)
    v.px = 50_000.0 + v.sign * 77.0
    v.fill(R8._targets(v)[0], .02)
    R8._run(s, v, v.t + 50)
    v.drop = None

    def deliver():
        delivered.append(1)
        for m in kept:
            v.client._handle_user_ws_message(json.dumps(m).encode())

    async def read(*a, **k):
        if when == "before_the_answer" and not delivered:
            deliver()
        rows = await query(*a, **k)
        if when == "after_the_answer" and not delivered:
            deliver()
        return rows
    v.query_user_trades = read
    R8._run(s, v, 60_000)
    if when == "after_the_repair":
        deliver()
        v.pump()
    assert delivered
    R8._run(s, v, 61_000, 50_000.0 - v.sign * 300.0)
    R8._run(s, v, 100_000)
    assert v.pos == 0 and not D.problems(s, v), D.problems(s, v)
    _assert_booked_like_the_venue(v)


@DIRS
@pytest.mark.parametrize("part", [.02, None])
def test_an_order_canceled_in_the_cache_that_had_filled(tmp_path, direction, part):  # S20
    s, v = R8._open(tmp_path, direction, 16_500)
    order, owner = R8._targets(v)[0], s._protection_owner()
    v.drop = _is_trade
    v.fill(order, part or order["q"])
    R8._run(s, v, v.t + 50)
    v.drop = None
    order["live"] = False
    v.otu(order, "CANCELED", "CANCELED")
    for _ in range(60):
        R8._run(s, v, v.t + 1_000)
        ids = [sorted(str(o.client_order_id) for o in f()) for f in (owner._all_cache_orders, owner._full_cache_orders)]
        assert ids[0] == ids[1]  # the live order index follows an order that comes back
    assert R8._net(v) == pytest.approx(v.pos)
    R8._run(s, v, v.t + 1_000, 50_000.0 - v.sign * 300.0)
    R8._run(s, v, v.t + 40_000)
    assert v.pos == 0 and not D.problems(s, v), D.problems(s, v)
    _assert_booked_like_the_venue(v)


@DIRS
def test_the_hold_ends_with_the_difference(tmp_path, direction):  # S19
    import msgspec
    s, v = R8._open(tmp_path, direction, 16_500)
    query, held = v.query_futures_position_risk, s._live_mass_status_reconciler.entry_hold_reason

    async def half(symbol=None, **_):
        rows = await query(symbol)
        return [msgspec.structs.replace(rows[0], positionAmt="%.3f" % (v.pos / 2))] if v.t < 60_000 else rows
    v.query_futures_position_risk = half
    R8._run(s, v, 59_000)
    assert held() == "mass_status_unproved"
    R8._run(s, v, 75_000)
    assert held() is None


@DIRS
def test_unknown_order_of_an_accepted_stop_means_gone(tmp_path, direction):  # S20
    s, v = R8._open(tmp_path, direction, 2_000)
    stop = next(o for o in v.o.values() if o.get("algo") and o["live"])
    stop["live"] = False  # accepted a second ago; the venue has just dropped it
    s._submit_native_exit(ExitSignal("max_hold_time", v.px), v.px, D.B + v.t)
    v.pump()
    R8._run(s, v, 25_000)
    assert len([1 for _, k, c in v.reqt if k == "cancel_stop" and c == stop["c"]]) == 1
    assert v.pos == 0 and not D.problems(s, v), D.problems(s, v)


class _Client(BC.RTBBinanceFuturesExecutionClient):
    """The production client without a network: exchange clock, local clock and server time."""

    def __init__(self, local_minus_exchange=0, there=50, back=50, wrong_by=0):
        self.exchange, self.local = 10**12, local_minus_exchange
        self.there, self.back, self.wrong_by = there, back, wrong_by
        self._http_market = NS(request_server_time=self._server_time)

    _log = NS(info=lambda *a: None)

    @property
    def _clock(self):
        return NS(timestamp_ms=lambda: self.exchange + self.local)

    async def _server_time(self):
        self.exchange += self.there
        now = self.exchange + self.wrong_by
        self.exchange += self.back
        return now


@pytest.fixture
def connect(monkeypatch):
    async def base(self):
        await self._http_market.request_server_time()
    monkeypatch.setattr(BinanceFuturesExecutionClient, "_connect", base)
    return lambda client: asyncio.run(client._connect())


def _delays(monitor, clock, client, seconds, real_ms):
    held = []
    for _ in range(int(seconds * 10)):
        clock[0] += .1
        exchange = 10**18 + int(clock[0] * 1e9)
        monitor.record("quote", exchange, exchange + int((real_ms + client.local) * 1e6))
        held.append(monitor.entry_hold_active())
    return held


@pytest.mark.parametrize("there,back", [(50, 3_000), (3_000, 50), (50, 10_000)])
def test_a_slow_server_time_answer_is_not_a_clock_offset(connect, there, back):  # S21
    client, clock = _Client(there=there, back=back), [0.0]
    connect(client)
    monitor = DataDelayMonitor(now_fn=lambda: clock[0], clock_offset_fn=client.rtb_clock_offset_ms)
    assert not any(_delays(monitor, clock, client, 30, 150)), "normal data must not hold entries"
    assert all(_delays(monitor, clock, client, 5, 1_650)), "a real delay of 1.5 s must hold entries"


@pytest.mark.parametrize("step", [900, 2_000, -2_000])
def test_a_clock_step_does_not_last_for_the_session(connect, step):  # S21
    client, clock = _Client(), [0.0]
    connect(client)
    monitor = DataDelayMonitor(now_fn=lambda: clock[0], clock_offset_fn=client.rtb_clock_offset_ms)
    _delays(monitor, clock, client, 30, 150)
    client.local = step
    assert asyncio.run(client.rtb_refresh_clock_offset())
    assert not any(_delays(monitor, clock, client, 30, 150)[5:])
    assert all(_delays(monitor, clock, client, 5, 1_650))


def test_a_wrong_server_time_answer_keeps_the_last_good_offset(connect):  # S21
    client = _Client(local_minus_exchange=300)
    connect(client)
    assert client.rtb_clock_offset_ms() == pytest.approx(300)
    client.wrong_by = -10**12  # zero, or any time more than the receive window away
    assert not asyncio.run(client.rtb_refresh_clock_offset())
    client._http_market = NS(request_server_time=lambda: (_ for _ in ()).throw(RuntimeError("timeout")))
    assert not asyncio.run(client.rtb_refresh_clock_offset())
    assert client.rtb_clock_offset_ms() == pytest.approx(300)


def test_the_session_measures_its_clock_every_minute(tmp_path):  # S21
    s, v = R8._make(tmp_path, "LONG")
    asked = []

    async def refresh():
        asked.append(v.t)
    v.client.rtb_refresh_clock_offset = refresh
    s._live_mass_status_reconciler.request_read()
    D.enter(s, v)
    R8._run(s, v, 200_000)
    assert 3 <= len(asked) <= 4, asked
    assert min(b - a for a, b in zip(asked, asked[1:])) >= 60_000
