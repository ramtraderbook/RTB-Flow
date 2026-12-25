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
