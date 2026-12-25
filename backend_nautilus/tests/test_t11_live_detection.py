"""T11 (S19): detection-first periodic reconciliation on a real venue.

A healthy session pays only for what the comparison needs (position, open
algo orders, open normal orders), writes nothing, and never creates EXTERNAL
orders, positions or fills.  A read counts only when every query succeeded and
no order activity of the session happened while it was in flight; a difference
needs two counted reads in a row and is repaired only for that order/position.
"""
from __future__ import annotations

import asyncio
import importlib.util

import msgspec
from nautilus_trader.core.uuid import UUID4
from nautilus_trader.execution.reports import OrderStatusReport
from nautilus_trader.model.enums import OrderSide, OrderStatus, OrderType, TimeInForce
from nautilus_trader.model.identifiers import PositionId, VenueOrderId
import logging
from collections import Counter
from pathlib import Path

import pytest
from nautilus_trader.model.identifiers import ClientOrderId

from backend_nautilus.signals.exit_manager import ExitSignal
from backend_nautilus.tests import _t9_live_venue_double as D

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


def _runner_config():
    path = Path(__file__).resolve().parents[2] / "scripts" / "run_live_nautilus.py"
    spec = importlib.util.spec_from_file_location("_t11_runner", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module._intrabar_real_venue_exec_engine_config()


@pytest.fixture
def make(tmp_path, monkeypatch):
    config, engine = _runner_config(), D.LiveExecutionEngine
    monkeypatch.setattr(D, "LiveExecutionEngine", lambda **k: engine(config=config, **k))

    def build(direction="LONG", **k):
        D.EXQ.clear()
        s, v = D.make(tmp_path, direction, **k)
        v.sign = 1 if direction == "LONG" else -1
        return s, v
    return build


def _run(s, v, until, px=50_000.0, dt=100):
    return D.run(s, v, v.t, until, px, dt)


def _open(make, direction="LONG"):
    s, v = make(direction)
    D.enter(s, v)
    _run(s, v, 2_000)
    return s, v


def _stop(v):
    return next(o for o in v.o.values() if o.get("algo") and o["live"])


def _external(v):
    orders = [
        o for o in v.cache.orders()
        if "EXTERNAL" in str(getattr(o, "strategy_id", ""))
    ]
    positions = [
        p for p in v.cache.positions()
        if "EXTERNAL" in str(p.id) or "EXTERNAL" in str(p.strategy_id)
    ]
    return orders, positions


@DIRS
def test_healthy_pass_writes_nothing_and_never_creates_external_state(
    make, direction,
):
    s, v = _open(make, direction)
    _run(s, v, 10_500)
    reconciler = s.__dict__["_live_mass_status_reconciler"]
    before_orders = {
        str(o.client_order_id): (o.status_string(), str(o.filled_qty))
        for o in v.cache.orders()
        if "EXTERNAL" not in str(o.strategy_id)
    }
    before_req = Counter(v.req)
    _run(s, v, 12_000)
    status = reconciler.status()
    assert status["count"] >= 1
    assert status["result"] in ("unchanged", "no_difference")
    assert status["reads"] >= 1
    assert status["discarded_reads"] == 0
    assert status["differences"] == 0
    assert status["repairs"] == 0
    assert v.req == before_req  # no orders sent or cancelled
    after_orders = {
        str(o.client_order_id): (o.status_string(), str(o.filled_qty))
        for o in v.cache.orders()
        if "EXTERNAL" not in str(o.strategy_id)
    }
    assert after_orders == before_orders
    orders, positions = _external(v)
    assert orders == [] and positions == []
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(v.pos)
    assert not D.problems(s, v)


@DIRS
def test_counted_read_only_queries_the_three_comparison_endpoints(
    make, direction,
):
    s, v = _open(make, direction)
    calls = Counter()
    for name in (
        "query_open_orders", "query_open_algo_orders",
        "query_futures_position_risk", "query_all_orders",
        "query_all_algo_orders", "query_user_trades",
    ):
        original = getattr(v, name)

        def wrapper(*a, _orig=original, _name=name, **k):
            calls[_name] += 1
            return _orig(*a, **k)

        setattr(v, name, wrapper)
    _run(s, v, 12_000)
    reconciler = s.__dict__["_live_mass_status_reconciler"]
    assert reconciler.status()["count"] == 1
    assert calls["query_open_orders"] == 1
    assert calls["query_open_algo_orders"] == 1
    assert calls["query_futures_position_risk"] == 1
    assert calls["query_all_orders"] == 0
    assert calls["query_all_algo_orders"] == 0
    assert calls["query_user_trades"] == 0
    status = reconciler.status()
    assert status["read_weight"] == 11.0
    assert status["retry_interval_s"] > 0.0


@DIRS
def test_lost_stop_needs_two_counted_reads_and_is_repaired_once(
    make, direction, caplog,
):
    s, v = _open(make, direction)
    reconciler = s.__dict__["_live_mass_status_reconciler"]
    _run(s, v, 12_000)  # first healthy pass at ~11 s
    stop = _stop(v)
    stop["live"] = False  # its cancel/fill report is lost at the venue
    t0 = v.t
    caplog.clear()
    # First pass that sees the difference: not repaired yet.
    _run(s, v, 21_500)
    status = reconciler.status()
    assert v.stops() + 1e-9 < abs(v.pos)
    assert status["differences"] >= 1
    assert status["repairs"] == 0
    assert status["result"] in ("difference_pending", "difference")
    # Second counted read in a row confirms it: repair that stop only.
    _run(s, v, 24_500)
    assert v.stops() + 1e-9 >= abs(v.pos)
    status = reconciler.status()
    assert status["repairs"] == 1
    assert status["repaired_count"] == 1
    assert v.t - t0 < 25_000  # worst uncovered time target
    warnings = [
        r for r in caplog.records
        if r.levelno == logging.WARNING and "mass status" in r.getMessage().lower()
    ]
    assert len(warnings) == 1, [r.getMessage() for r in warnings]
    orders, positions = _external(v)
    assert orders == [] and positions == []
    assert not D.problems(s, v)


@DIRS
def test_order_activity_during_a_read_discards_it_and_repeats_soon(
    make, direction,
):
    s, v = _open(make, direction)
    reconciler = s.__dict__["_live_mass_status_reconciler"]
    _run(s, v, 12_000)
    # Slow one comparison query so the next pass spans a trade event.
    original = v.query_open_algo_orders

    async def slow_query(symbol=None, **k):
        result = await original(symbol)
        fut = v.loop.create_future()
        v.at(400, lambda: (fut.set_result(None), v.pump()))
        await fut
        return result
    v.query_open_algo_orders = slow_query
    # Activity inside the pass: a fill event on a target.
    target = next(
        o for o in v.o.values()
        if o["k"] == "LIMIT" and o["r"] and o["live"]
    )
    v.at(21_100 - v.t, lambda: v.fill(target, 0.01))
    _run(s, v, 21_800, px=50_000.0, dt=50)
    status = reconciler.status()
    assert status["discarded_reads"] >= 1
    assert status["repairs"] == 0
    # It repeats soon after the discarded read (not waiting the 10 s cadence).
    assert status["next_due_ts"] is not None
    assert status["next_due_ts"] - D.B <= 22_500
    orders, positions = _external(v)
    assert positions == []


@DIRS
def test_lost_stop_fill_is_resolved_from_its_own_report_and_trades_once(
    make, direction,
):
    s, v = _open(make, direction)
    v.drop = lambda m: True  # all user-stream reports for the stop are lost
    # Price crosses the stop: it executes at the venue, nobody tells us.
    _run(s, v, 14_000, px=50_000.0 - v.sign * 300.0, dt=50)
    _run(s, v, 40_000, px=50_000.0 - v.sign * 300.0, dt=100)
    assert v.pos == 0
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(0.0)
    assert s._current_position is None
    orders, positions = _external(v)
    assert orders == [] and positions == []
    stop = next(
        o for o in v.o.values() if o.get("algo") and o["z"] > 0
    )
    cache_order = v.cache.order(ClientOrderId(stop["c"]))
    assert float(cache_order.filled_qty) == pytest.approx(stop["z"])
    trade_ids = [
        str(e.trade_id) for e in cache_order.events
        if hasattr(e, "trade_id")
    ]
    assert len(trade_ids) == len(set(trade_ids))
    # Strategy is free to enter again.
    v.drop = None
    before = v.req["entry"]
    s._last_signal_time.clear()
    s._bridge._adapter.set("ohlcv_close", 50_002.0)
    _run(s, v, 42_000, px=50_000.0, dt=20)
    assert v.req["entry"] > before
    assert not D.problems(s, v)

def _slow_queries(v, delay_ms):
    for name in (
        "query_open_orders", "query_all_orders",
        "query_futures_position_risk", "query_open_algo_orders",
        "query_all_algo_orders", "query_user_trades",
    ):
        original = getattr(v, name)

        async def wrapped(*a, _original=original, **k):
            fut = v.loop.create_future()
            v.at(delay_ms, lambda: (fut.set_result(None), v.pump()))
            await fut
            return await _original(*a, **k)

        setattr(v, name, wrapped)


@DIRS
def test_refused_retries_do_not_starve_the_detection_read(make, direction):
    """S19 liveness: venue-refused retries do not discard every slow read.

    With a 3 s REST and a position whose stop report was lost, the strategy
    retries a refused close/stop every 2 s while uncovered.  Those refused
    requests must not starve the comparison read: a read counts within the
    10 s exposure cadence plus one query round trip (<= 14 s bound), and the
    lost state is repaired afterwards.
    """
    s, v = make(direction, lat=20, ack=20)
    D.enter(s, v)
    _run(s, v, 14_000, dt=50)
    # The stop fills at the venue while all reports are lost.
    v.drop = lambda m: True
    _run(s, v, v.t + 600, px=50_000.0 - v.sign * 300.0, dt=50)
    v.drop = None
    # The venue is flat: its reduce-only stop/close retries are refused.
    v.fail["stop"] = (
        lambda c: D.err(-2022, "ReduceOnly Order is rejected.")
        if v.t > 14_500 else None
    )
    v.fail["close"] = (
        lambda c: D.err(-2022, "ReduceOnly Order is rejected.")
        if v.t > 14_500 else None
    )
    s._submit_native_exit(
        ExitSignal("max_hold_time", 50_000.0), 50_000.0, D.B + v.t,
    )
    v.pump()
    _slow_queries(v, 3_000)
    reconciler = s.__dict__["_live_mass_status_reconciler"]
    counted_before = reconciler.status()["counted_reads"]
    t0 = v.t
    while (
        v.t < t0 + 20_000
        and reconciler.status()["counted_reads"] == counted_before
    ):
        D.tick(s, v, v.t + 50, 50_000.0)
        v.pump()
    status = reconciler.status()
    assert status["counted_reads"] > counted_before, status
    assert v.t - t0 <= 14_000, v.t - t0
    _run(s, v, t0 + 60_000, dt=50)
    status = reconciler.status()
    assert status["repairs"] >= 1, status
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(v.pos, abs=1e-9)
    assert s._current_position is None
    assert not [
        p for p in D.problems(s, v)
        if p not in ("LEDGER",)
    ], D.problems(s, v)


@DIRS
def test_position_difference_is_resolved_towards_the_venue_single_position(
    make, direction,
):
    s, v = _open(make, direction)
    _run(s, v, 12_000)
    sign = 1 if direction == "LONG" else -1
    v.pos = round(v.pos + sign * 0.05, 3)  # venue drifts, no session order
    # The extra venue quantity is a real unbooked venue trade (Z3): without it
    # the position answer is not trusted for a repair.
    v.trades.append((
        next(v.tid), v.t,
        {"oid": next(v.oid), "S": "BUY" if sign > 0 else "SELL"},
        0.05, v.px,
    ))
    _run(s, v, 26_000)
    reconciler = s.__dict__["_live_mass_status_reconciler"]
    assert reconciler.status()["repairs"] == 1
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(v.pos)
    positions = [
        p for p in v.cache.positions()
        if "EXTERNAL" not in str(p.strategy_id)
    ]
    assert len(positions) == 1, positions
    assert all("EXTERNAL" not in str(p.id) for p in positions)
    orders, _ = _external(v)
    assert orders == []
    assert not D.problems(s, v)


@DIRS
def test_recent_order_activity_is_in_flight_and_is_not_missing(make, direction):
    """Mutation: in-flight settle ignored.

    A session order submitted moments ago may not appear in the open-orders
    snapshot yet; it must not be declared missing by two reads while it is
    still inside the in-flight settle window.
    """
    s, v = _open(make, direction)
    reconciler = s.__dict__["_live_mass_status_reconciler"]
    _run(s, v, 12_000)
    stop = _stop(v)
    stop["live"] = False  # absent from the venue open-algo snapshot
    now = float(D.B + v.t + 1_000)
    reconciler._order_activity_ms[stop["c"]] = now - 1_000.0
    reconciler._pending_difference = None
    for step in range(2):
        at = now + step * 100.0
        reconciler._next_due_ms = at
        reconciler.poll(at, exposed=True)
        for _ in range(8):
            v.loop.run_until_complete(asyncio.sleep(0))
        v.pump()
    status = reconciler.status()
    assert status["result"] == "unchanged", status
    assert status["differences"] == 0, status
    assert status["repairs"] == 0, status
    assert v.req["stop"] == 1


@DIRS
def test_excess_trades_for_a_single_order_are_rejected(make, direction):
    """Mutation: excess trades accepted.

    A status report claiming less filled quantity than its trades sum is
    inconsistent; the single-order resolver must refuse it instead of booking
    more than the report says.
    """
    s, v = _open(make, direction)
    reconciler = s.__dict__["_live_mass_status_reconciler"]
    entry = next(o for o in v.o.values() if not o.get("r"))
    entry_cid = entry["c"]
    cache_order = v.cache.order(ClientOrderId(entry_cid))
    now_ms = float(D.B + v.t)
    report, status = v.loop.run_until_complete(
        reconciler._single_order_report(entry_cid, cache_order, now_ms)
    )
    assert status == "ok" and report is not None
    report.filled_qty = v.inst.make_qty(0.05)
    fills, trade_status = v.loop.run_until_complete(
        reconciler._single_order_trades(report, cache_order, now_ms)
    )
    assert fills is None
    assert trade_status == "fills_excess"


def _add_venue_trade(v, order_id, side, qty, time_ms, price=50_000.0, tid=None):
    v.trades.append((
        next(v.tid) if tid is None else int(tid), int(time_ms - D.B),
        {"oid": order_id, "S": side}, float(qty), float(price),
    ))


def _trade_api(v, *, server_cap=500, default_cap=500, fail_after=None,
               max_window_ms=None):
    """Wrap the double's userTrades endpoint like Binance (filters/limit)."""
    original = v.query_user_trades
    calls = []

    async def query_user_trades(
        symbol=None, order_id=None, start_time=None, end_time=None,
        from_id=None, limit=None, **k,
    ):
        calls.append({
            "symbol": symbol, "order_id": order_id,
            "start_time": start_time, "end_time": end_time,
            "from_id": from_id, "limit": limit,
        })
        if fail_after is not None and len(calls) > fail_after:
            raise D.err(-1003, "Too many requests.")
        if (
            max_window_ms is not None
            and start_time is not None and end_time is not None
            and int(end_time) - int(start_time) > int(max_window_ms)
        ):
            raise D.err(-1127, "Time range exceeds 7 days.")
        rows = list(await original(symbol=symbol))
        if order_id is not None:
            rows = [
                tr for tr in rows
                if tr.orderId is not None and int(tr.orderId) == int(order_id)
            ]
        if start_time is not None:
            rows = [tr for tr in rows if tr.time is not None and int(tr.time) >= int(start_time)]
        if end_time is not None:
            rows = [tr for tr in rows if tr.time is not None and int(tr.time) <= int(end_time)]
        if from_id is not None:
            rows = [tr for tr in rows if tr.id is not None and int(tr.id) >= int(from_id)]
        rows.sort(key=lambda tr: (int(tr.id) if tr.id is not None else 0))
        if limit is None:
            lim = default_cap
        else:
            lim = min(int(limit), server_cap)
        if start_time is None and end_time is None and from_id is None and order_id is None:
            rows = rows[-lim:] if lim > 0 else []
        else:
            rows = rows[:lim] if lim > 0 else []
        return rows

    v.query_user_trades = query_user_trades
    return calls


def _drain_loop(v, turns=8):
    for _ in range(turns):
        v.loop.run_until_complete(asyncio.sleep(0))


@DIRS
@pytest.mark.parametrize("server_cap", [1000, 500])
@pytest.mark.parametrize("lost", ["entry", "exit"])
def test_rolling_anchor_ignores_earlier_history_and_start_position(
    make, direction, server_cap, lost,
):
    """Rolling anchor: earlier/manual history and a booked start position."""
    s, v = make(direction, lat=20, ack=20)
    sign = 1 if direction == "LONG" else -1
    side = "BUY" if direction == "LONG" else "SELL"
    for i in range(700):
        side_i = side if i < 350 else ("SELL" if side == "BUY" else "BUY")
        _add_venue_trade(v, 8_000_000 + i, side_i, 0.001, D.B - 100_000 + i)
    _add_venue_trade(v, 8_900_000, side, 0.02, D.B - 1_000)
    _book_startup_position(s, v, direction, 0.02)
    calls = _trade_api(
        v, server_cap=server_cap, default_cap=server_cap,
        max_window_ms=7 * 86_400_000,
    )
    reconciler = s.__dict__["_live_mass_status_reconciler"]
    reconciler.poll(D.B + 1_000, exposed=True)
    reconciler.poll(D.B + 11_000, exposed=True)
    _drain_loop(v)
    assert reconciler.status()["anchor_ts"] == D.B + 11_000
    if lost == "entry":
        _add_venue_trade(v, 8_950_001, side, 0.01, D.B + 12_000)
        v.pos = round(v.pos + sign * 0.01, 3)
    else:
        exit_side = "SELL" if side == "BUY" else "BUY"
        _add_venue_trade(v, 8_950_002, exit_side, 0.01, D.B + 12_000)
        v.pos = round(v.pos - sign * 0.01, 3)
    reconciler.poll(D.B + 21_000, exposed=True)
    _drain_loop(v)
    reconciler.poll(D.B + 22_000, exposed=True)
    _drain_loop(v)
    assert reconciler.status()["repairs"] >= 1, reconciler.status()
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(v.pos, abs=1e-9)
    assert calls and calls[0]["start_time"] is not None, calls[:2]
    assert calls[0]["start_time"] >= D.B + 10_000


@DIRS
def test_unbooked_trades_paginate_all_pages_and_reject_truncation(make, direction):
    """Rolling anchor userTrades paging/truncation protection."""
    s, v = make(direction, lat=20, ack=20)
    D.tick(s, v, 1_000, 50_000.0)
    v.pump()
    reconciler = s.__dict__["_live_mass_status_reconciler"]
    reconciler.poll(D.B + 31_000, exposed=True)
    _drain_loop(v)
    assert reconciler.status()["anchor_ts"] == D.B + 31_000
    side = "BUY" if direction == "LONG" else "SELL"
    for i in range(600):
        _add_venue_trade(v, 8_100_000 + i, side, 0.001, D.B + 32_000 + i)
    calls = _trade_api(
        v, server_cap=500, default_cap=500,
        max_window_ms=7 * 86_400_000,
    )
    value = v.loop.run_until_complete(
        reconciler._unbooked_venue_qty(float(D.B + 40_000))
    )
    assert value == pytest.approx(0.6 if direction == "LONG" else -0.6, abs=1e-9), value
    assert len(calls) >= 2 and calls[0]["start_time"] is not None
    assert any(call["from_id"] is not None for call in calls[1:]), calls
    _trade_api(v, server_cap=500, default_cap=500, fail_after=1)
    value2 = v.loop.run_until_complete(
        reconciler._unbooked_venue_qty(float(D.B + 40_000))
    )
    assert value2 is None
    _trade_api(v, server_cap=500, default_cap=500)
    original = v.query_user_trades

    async def ignoring_from_id(symbol=None, **k):
        k.pop("from_id", None)
        return await original(symbol=symbol, **k)

    v.query_user_trades = ignoring_from_id
    value3 = v.loop.run_until_complete(
        reconciler._unbooked_venue_qty(float(D.B + 40_000))
    )
    assert value3 is None


@DIRS
def test_anchor_finds_order_fill_before_anchor_and_lost_fill_after(
    make, direction,
):
    """Order with one booked fill before anchor and a lost fill after it."""
    s, v = make(direction, lat=20, ack=20, entry=[(5, 0.05), (15_000, 0.05)])
    side = "BUY" if direction == "LONG" else "SELL"
    calls = _trade_api(
        v, server_cap=500, default_cap=500,
        max_window_ms=7 * 86_400_000,
    )
    D.enter(s, v)
    v.run_to(11_000)
    v.pump()
    reconciler = s.__dict__["_live_mass_status_reconciler"]
    reconciler.poll(D.B + 11_000, exposed=True)
    _drain_loop(v)
    status = reconciler.status()
    assert status["anchor_ts"] == D.B + 11_000
    entry = next(o for o in v.o.values() if not o.get("r"))
    cache_order = v.cache.order(
        next(o.client_order_id for o in v.cache.orders()
             if str(o.client_order_id) == str(entry["c"])),
    )
    assert float(cache_order.filled_qty) == pytest.approx(0.05, abs=1e-9)
    # A lost fill after the anchor, at the SAME millisecond as the anchor,
    # on the same order: the pre-anchor booked fill must not be counted.
    _add_venue_trade(v, entry["oid"], side, 0.05, D.B + 11_000, tid=99_001)
    v.pos = round(v.pos + (0.05 if direction == "LONG" else -0.05), 3)
    value = v.loop.run_until_complete(
        reconciler._unbooked_venue_qty(float(D.B + 12_000))
    )
    assert value == pytest.approx(
        0.05 if direction == "LONG" else -0.05, abs=1e-9,
    ), value
    assert calls and calls[0]["start_time"] is not None


@DIRS
def test_position_proof_requires_trades_and_position_answer_to_agree(
    make, direction,
):
    """A trade only in trades query (or only in position) proves nothing."""
    s, v = make(direction, lat=20, ack=20)
    side = "BUY" if direction == "LONG" else "SELL"
    _trade_api(v, server_cap=500, default_cap=500, max_window_ms=7 * 86_400_000)
    reconciler = s.__dict__["_live_mass_status_reconciler"]
    reconciler.poll(D.B + 1_000, exposed=True)
    reconciler.poll(D.B + 31_000, exposed=True)
    _drain_loop(v)
    # Trades query has the lost fill, position answer does not yet.
    _add_venue_trade(v, 9_990_001, side, 0.01, D.B + 32_000)
    reconciler.request_read()
    reconciler.poll(D.B + 33_000, exposed=True)
    _drain_loop(v)
    reconciler.poll(D.B + 34_000, exposed=True)
    _drain_loop(v)
    assert reconciler.status()["repairs"] == 0, reconciler.status()
    # Position answer catches up: the same difference now proves and repairs.
    v.pos = round(v.pos + (0.01 if direction == "LONG" else -0.01), 3)
    reconciler.request_read()
    reconciler.poll(D.B + 45_000, exposed=True)
    _drain_loop(v)
    reconciler.poll(D.B + 46_000, exposed=True)
    _drain_loop(v)
    assert reconciler.status()["repairs"] >= 1, reconciler.status()
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(v.pos, abs=1e-9)


@DIRS
@pytest.mark.parametrize("reconnect_every_ms", [None, 200])
def test_read_rate_is_bounded_when_the_difference_keeps_changing(
    make, direction, reconnect_every_ms,
):
    """Point 2: one fast confirmation per reconnect, normal 1 s retries afterwards."""
    s, v = _open(make, direction)
    reconciler = s.__dict__["_live_mass_status_reconciler"]
    _slow_queries(v, 60)
    base_pos_query = v.query_futures_position_risk
    counter = [0]

    async def changing(symbol=None, **k):
        rows = await base_pos_query(symbol)
        counter[0] += 1
        amount = "0.200" if counter[0] % 2 else "0.300"
        row = msgspec.structs.replace(rows[0], positionAmt=amount)
        return [row]

    v.query_futures_position_risk = changing
    start_counted = reconciler.status()["counted_reads"]
    t0 = v.t
    last_rc = [t0]

    def cb(t):
        if reconnect_every_ms is None:
            if t == t0 + 100:
                reconciler.request_read()
        elif t - last_rc[0] >= reconnect_every_ms:
            last_rc[0] = t
            reconciler.request_read()

    D.run(s, v, v.t, v.t + 60_000, 50_000.0, 50, cb)
    reads = reconciler.status()["counted_reads"] - start_counted
    weight_per_minute = reads * 11.0
    assert weight_per_minute <= 2_400.0, (reads, weight_per_minute)
    assert reads <= 220, reads


@DIRS
def test_slow_rest_confirmation_does_not_leave_the_cache_position_uncovered(
    make, direction,
):
    """Point 3: changing difference must confirm; cover gap bounded by round trips."""
    s, v = make(direction, lat=648, ack=648)
    D.enter(s, v)
    _run(s, v, 14_000, dt=50)
    _slow_queries(v, 1_297)
    v.drop = lambda m: True
    _run(s, v, v.t + 600, px=50_000.0 - v.sign * 300.0, dt=50)
    v.drop = None
    v.fail["stop"] = (
        lambda c: D.err(-2022, "ReduceOnly Order is rejected.")
        if v.t > 14_500 else None
    )
    v.fail["close"] = (
        lambda c: D.err(-2022, "ReduceOnly Order is rejected.")
        if v.t > 14_500 else None
    )
    s._submit_native_exit(
        ExitSignal("max_hold_time", 50_000.0), 50_000.0, D.B + v.t,
    )
    v.pump()
    reconciler = s.__dict__["_live_mass_status_reconciler"]
    t0 = v.t
    ok = [None]
    gap = [0]
    max_gap = [0]
    step = 50

    def cb(t):
        net = abs(float(v.pf.net_position(v.inst.id)))
        covered = v.stops() + v.closes()
        if net > 1e-9 and covered + 1e-9 < net:
            gap[0] += step
            max_gap[0] = max(max_gap[0], gap[0])
        else:
            gap[0] = 0
        if (
            ok[0] is None
            and abs(float(v.pf.net_position(v.inst.id)) - v.pos) < 1e-9
            and s._current_position is None
        ):
            ok[0] = t - t0

    D.run(s, v, v.t, t0 + 60_000, 50_000.0, step, cb)
    assert ok[0] is not None, reconciler.status()
    assert reconciler.status()["repairs"] >= 1
    assert max_gap[0] <= 15_000, (max_gap[0], ok[0], reconciler.status())


def _book_startup_position(s, v, direction, qty=0.1):
    """Simulate Nautilus startup reconciliation: position already in cache."""
    from backend_nautilus.tests import test_intrabar_partial_entries as H
    sign = 1 if direction == "LONG" else -1
    v.pos = round(sign * qty, 3)
    now = (D.B + v.t) * 1_000_000
    inst = v.inst
    report = OrderStatusReport(
        account_id=v.client.account_id,
        instrument_id=inst.id,
        venue_order_id=VenueOrderId("STARTUP-1"),
        order_side=OrderSide.BUY if sign > 0 else OrderSide.SELL,
        order_type=OrderType.MARKET,
        time_in_force=TimeInForce.GTC,
        order_status=OrderStatus.FILLED,
        quantity=inst.make_qty(qty),
        filled_qty=inst.make_qty(qty),
        report_id=UUID4(),
        ts_accepted=now,
        ts_last=now,
        ts_init=now,
        client_order_id=H.ClientOrderId("STARTUP-POS"),
        venue_position_id=PositionId(f"{inst.id}-BOTH"),
        price=inst.make_price(50_000.0),
        avg_px=50_000.0,
    )
    assert v.ee.reconcile_execution_report(report)


@DIRS
def test_rolling_anchor_repairs_lost_fill_after_3000_session_trades(make, direction):
    """Defect: >1,500 session trades since the session anchor must not block proof."""
    s, v = make(direction, lat=20, ack=20)
    sign = 1 if direction == "LONG" else -1
    side = "BUY" if direction == "LONG" else "SELL"
    _trade_api(v, server_cap=500, default_cap=500, max_window_ms=7 * 86_400_000)
    _run(s, v, 2_000, dt=50)
    for i in range(3000):
        qty = 0.0005 if i < 1500 else 0.0005
        s_i = side if i < 1500 else ("SELL" if side == "BUY" else "BUY")
        _add_venue_trade(v, 9_000_000 + i, s_i, qty, D.B + 1_000 + (i % 1500))
    # First healthy counted read anchors after the 3000 booked flat trades.
    _run(s, v, 32_000, dt=100)
    _add_venue_trade(v, 9_950_000, side, 0.01, D.B + v.t + 100)
    v.pos = round(v.pos + sign * 0.01, 3)
    reconciler = s.__dict__["_live_mass_status_reconciler"]
    while v.t < 95_000 and reconciler.status()["repairs"] < 1:
        D.tick(s, v, v.t + 200, 50_000.0)
        v.pump()
    assert reconciler.status()["repairs"] >= 1, reconciler.status()
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(v.pos, abs=1e-9)


@DIRS
def test_rolling_anchor_respects_7_day_user_trades_window(make, direction):
    """Defect: proof after 8 simulated days must not exceed Binance's 7-day query."""
    s, v = make(direction, lat=20, ack=20)
    sign = 1 if direction == "LONG" else -1
    side = "BUY" if direction == "LONG" else "SELL"
    calls = _trade_api(v, server_cap=500, default_cap=500, max_window_ms=7 * 86_400_000)
    D.tick(s, v, 1_000, 50_000.0)
    v.pump()
    t8 = 8 * 86_400_000
    D.tick(s, v, t8, 50_000.0)
    v.pump()
    _add_venue_trade(v, 9_960_001, side, 0.01, D.B + t8 + 100)
    v.pos = round(v.pos + sign * 0.01, 3)
    reconciler = s.__dict__["_live_mass_status_reconciler"]
    while v.t < t8 + 90_000 and reconciler.status()["repairs"] < 1:
        D.tick(s, v, v.t + 200, 50_000.0)
        v.pump()
    assert reconciler.status()["repairs"] >= 1, reconciler.status()
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(v.pos, abs=1e-9)
    assert calls


@DIRS
def test_rolling_anchor_when_the_start_position_read_failed(make, direction):
    """Defect: a failed startup position read must not disable proof forever."""
    s, v = make(direction, lat=20, ack=20)
    sign = 1 if direction == "LONG" else -1
    side = "BUY" if direction == "LONG" else "SELL"
    _trade_api(v, server_cap=500, default_cap=500, max_window_ms=7 * 86_400_000)
    original = v.query_futures_position_risk

    async def early_fail(symbol=None, **k):
        if v.t < 5_000:
            raise D.err(-1021, "Timestamp for this request is outside of the recvWindow.")
        return await original(symbol)
    v.query_futures_position_risk = early_fail
    _run(s, v, 2_000, dt=50)
    _run(s, v, 32_000, dt=100)
    _add_venue_trade(v, 9_970_001, side, 0.01, D.B + v.t + 100)
    v.pos = round(v.pos + sign * 0.01, 3)
    reconciler = s.__dict__["_live_mass_status_reconciler"]
    while v.t < 95_000 and reconciler.status()["repairs"] < 1:
        D.tick(s, v, v.t + 200, 50_000.0)
        v.pump()
    assert reconciler.status()["repairs"] >= 1, reconciler.status()
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(v.pos, abs=1e-9)


@DIRS
def test_start_position_already_booked_in_cache_is_not_double_counted(make, direction):
    """Defect: startup reconciliation booked in cache must not count twice."""
    s, v = make(direction, lat=20, ack=20)
    sign = 1 if direction == "LONG" else -1
    side = "BUY" if direction == "LONG" else "SELL"
    _book_startup_position(s, v, direction, 0.1)
    calls = _trade_api(v, server_cap=500, default_cap=500, max_window_ms=7 * 86_400_000)
    reconciler = s.__dict__["_live_mass_status_reconciler"]

    def drain():
        for _ in range(8):
            v.loop.run_until_complete(asyncio.sleep(0))

    reconciler.poll(D.B + 1_000, exposed=True)  # initialize cadence
    reconciler.poll(D.B + 11_000, exposed=True)
    drain()
    assert reconciler.status()["anchor_ts"] == D.B + 11_000
    _add_venue_trade(v, 9_980_001, side, 0.05, D.B + 12_000)
    v.pos = round(v.pos + sign * 0.05, 3)
    reconciler.poll(D.B + 21_000, exposed=True)
    drain()
    reconciler.poll(D.B + 22_000, exposed=True)
    drain()
    assert reconciler.status()["repairs"] >= 1, reconciler.status()
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(v.pos, abs=1e-9)
    assert calls


@DIRS
def test_no_position_difference_proof_before_first_anchor(make, direction):
    """Start venue position not booked in cache: no anchor, no position proof."""
    s, v = make(direction, lat=20, ack=20)
    sign = 1 if direction == "LONG" else -1
    _trade_api(v, server_cap=500, default_cap=500, max_window_ms=7 * 86_400_000)
    v.pos = round(sign * 0.1, 3)
    _run(s, v, 40_000, dt=100)
    reconciler = s.__dict__["_live_mass_status_reconciler"]
    assert reconciler.status()["repairs"] == 0, reconciler.status()
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(0.0)
