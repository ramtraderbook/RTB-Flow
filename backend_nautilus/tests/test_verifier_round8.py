"""Eighth verifier round (target: backend_nautilus/tests/). S6, S19, S20: lost slices of a live order,
late position answers, first read of a session and read cadence after an entry."""
from types import SimpleNamespace as NS

import msgspec
import pytest

from backend_nautilus.tests import _t9_live_venue_double as D

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


def _make(tmp_path, direction, **k):
    """Venue double whose userTrades endpoint filters like Binance."""
    D.EXQ.clear()
    s, v = D.make(tmp_path, direction, **k)
    v.sign = 1 if direction == "LONG" else -1
    everything = v.query_user_trades

    async def query_user_trades(symbol=None, order_id=None, start_time=None,
                                end_time=None, from_id=None, limit=None, **_):
        rows = [
            r for r in await everything(symbol)
            if (order_id is None or int(r.orderId) == int(order_id))
            and (start_time is None or r.time >= start_time)
            and (end_time is None or r.time <= end_time)
            and (from_id is None or r.id >= from_id)
        ]
        n = min(limit or 500, 1000)
        return rows[:n] if (start_time or from_id) else rows[-n:]
    v.query_user_trades = query_user_trades
    return s, v


def _run(s, v, until, px=50_000.0):
    D.run(s, v, v.t, until, px, 50)


def _open(tmp_path, direction, until):
    s, v = _make(tmp_path, direction)
    D.enter(s, v)
    _run(s, v, until)
    return s, v


def _targets(v):
    return sorted((o for o in v.o.values() if o["k"] == "LIMIT" and o["r"] and o["live"]), key=lambda o: o["c"])


def _lose_slice(v, order, qty):
    """The venue fills ``qty`` of a live order; its report never arrives."""
    v.drop = lambda m: m["e"] == "ORDER_TRADE_UPDATE" and m["o"]["x"] == "TRADE"
    v.fill(order, qty)
    v.at(3, lambda: setattr(v, "drop", None))


def _net(v):
    return float(v.pf.net_position(v.inst.id))


@DIRS
def test_lost_slice_of_a_live_target_is_booked_once(tmp_path, direction):  # S20
    s, v = _open(tmp_path, direction, 16_500)
    _lose_slice(v, _targets(v)[0], .02)
    _run(s, v, 45_000)
    assert _net(v) == pytest.approx(v.pos), "the lost slice was not repaired"
    v.price(50_000.0 + v.sign * 510.0)  # the target completes, every report arrives
    v.px, v.mx = 50_000.0, 0
    _run(s, v, 100_000)
    assert _net(v) == pytest.approx(v.pos)
    assert v.stops() + 1e-9 >= abs(v.pos) and v.mx <= 1_000
    _run(s, v, 101_000, 50_000.0 - v.sign * 300.0)
    _run(s, v, 130_000)
    assert v.pos == 0 and not D.problems(s, v), D.problems(s, v)  # ledger included


@DIRS
def test_late_position_answer_does_not_spoil_the_proof(tmp_path, direction):  # S19
    s, v = _open(tmp_path, direction, 20_500)
    query, late, since = v.query_futures_position_risk, v.pos, v.t

    async def old(symbol=None, **_):
        rows = await query(symbol)
        if v.t < since + 3_000:
            return [msgspec.structs.replace(rows[0], positionAmt="%.3f" % late)]
        return rows
    v.query_futures_position_risk = old
    _lose_slice(v, _targets(v)[0], .02)
    _run(s, v, v.t + 1_500)
    s._live_mass_status_reconciler.request_read()  # reconnect: this read agrees with the wrong cache
    _run(s, v, 60_000)
    assert _net(v) == pytest.approx(v.pos)


@DIRS
def test_a_flat_schedule_does_not_delay_the_first_read_of_a_position(tmp_path, direction):  # S6
    s, v = _make(tmp_path, direction)
    D.tick(s, v, 1_000, 50_000.0)
    _run(s, v, 31_500)  # a flat read was just made: the next one would be 30 s later
    D.enter(s, v, 31_510)
    _run(s, v, 32_000)
    next(o for o in v.o.values() if o.get("algo") and o["live"])["live"] = False  # report lost
    _run(s, v, 60_000)
    assert v.stops() + 1e-9 >= abs(v.pos) > 0
    assert v.mx <= 14_000, v.mx


def test_launcher_asks_for_the_first_read_at_once(monkeypatch):  # S19: no anchor, no proof
    from backend_nautilus.live import mass_status
    from scripts.run_live_nautilus import _install_intrabar_mass_status

    asked = []
    monkeypatch.setattr(mass_status, "install_periodic_mass_status",
                        lambda *a, **k: NS(request_read=lambda: asked.append(1)))
    node = NS(kernel=NS(exec_engine=object()), get_event_loop=lambda: None)
    log = NS(info=lambda *a: None, warning=lambda *a: None)
    _install_intrabar_mass_status(NS(), node, [object()], None, log)
    assert asked == [1]


@DIRS
def test_lost_entry_slice_in_the_first_seconds_is_repaired(tmp_path, direction):  # S6, S19
    s, v = _make(tmp_path, direction, entry=[(5, .05), (40, .03)])
    s._live_mass_status_reconciler.request_read()  # as the launcher does
    D.tick(s, v, 1_000, 50_000.0)
    _run(s, v, 3_000)
    seen = []

    def second_slice(m):
        if m["e"] == "ORDER_TRADE_UPDATE" and m["o"]["x"] == "TRADE" and not m["o"]["R"]:
            seen.append(1)
            return len(seen) == 2
        return False
    v.drop = second_slice
    D.enter(s, v, 3_010)
    _run(s, v, 45_000)
    assert abs(v.pos) == pytest.approx(.08) and _net(v) == pytest.approx(v.pos)
    _run(s, v, 46_000, 50_000.0 - v.sign * 300.0)
    _run(s, v, 90_000)
    assert v.pos == 0 and not D.problems(s, v), D.problems(s, v)


@DIRS
def test_a_difference_without_proof_is_said_aloud(tmp_path, direction, monkeypatch):  # S19
    from backend_nautilus.live import mass_status

    said = []
    monkeypatch.setattr(mass_status.logger, "critical", lambda m, *a: said.append(m % a))
    s, v = _open(tmp_path, direction, 12_000)
    query = v.query_futures_position_risk

    async def half(symbol=None, **_):
        return [msgspec.structs.replace((await query(symbol))[0], positionAmt="%.3f" % (v.pos / 2))]
    v.query_futures_position_risk = half
    _run(s, v, 90_000)
    assert _net(v) == pytest.approx(v.pos)  # never repaired without a proof
    assert len(said) == 1 and "venue_net" in said[0], said


def test_pump_logs_with_the_real_nautilus_logger():  # S21: a full buffer must warn, not raise
    import asyncio

    from nautilus_trader.common.component import Logger
    from backend_nautilus.live.data_pump import install_data_pump

    class Engine:
        def __init__(self):
            self._data_queue, self._sentinel = asyncio.Queue(maxsize=2), None
            self._log, self.handled, self.errors = Logger("T"), [], []

        async def _run_data_queue(self):
            raise AssertionError("stock loop")

        def data_qsize(self):
            return self._data_queue.qsize()

        def _handle_data(self, data):
            self.handled.append(data)

        def _handle_queue_exception(self, exc, name):
            self.errors.append(repr(exc))  # production: os._exit(1)

    async def go():
        engine = Engine()
        pump = install_data_pump(engine)

        async def feed():
            for item in (*range(1, 9), None, 99):  # 99 arrives after the stop
                await engine._data_queue.put(item)
        await asyncio.wait_for(asyncio.gather(engine._run_data_queue(), feed()), 5)
        assert engine.errors == [] and engine.handled == list(range(1, 9))
        assert pump.stats()["capacity_warnings"] >= 1
    asyncio.run(go())


@DIRS
def test_a_cancel_never_overtakes_the_submission_of_its_order(tmp_path, direction):  # S20
    """Close decided in the loop turn in which the resized stop was handed to the engine."""
    from backend_nautilus.signals.exit_manager import ExitSignal

    s, v = _open(tmp_path, direction, 16_500)
    call, submit, done = v.call, s.submit_order, []

    async def slow_refusal(kind, cid, f):
        try:
            return await call(kind, cid, f)
        except Exception:
            gate = v.loop.create_future()
            v.at(60, lambda: (gate.set_result(None), v.pump()))
            await gate
            raise
    v.call = slow_refusal

    def submit_order(order, *a, **k):
        out = submit(order, *a, **k)
        if not done and "RTB-LEG:stop_loss" in (order.tags or []):
            done.append(1)
            v.loop.call_soon(lambda: s._submit_native_exit(
                ExitSignal("max_hold_time", v.px), v.px, D.B + v.t))
        return out
    s.submit_order = submit_order
    v.price(50_000.0 + v.sign * 505.0)  # TP1
    v.px = 50_000.0
    _run(s, v, 60_000)
    assert done and v.pos == 0 and not D.problems(s, v), D.problems(s, v)
