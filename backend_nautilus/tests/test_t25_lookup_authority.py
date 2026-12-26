"""T25/Z6: only an authoritative order lookup may change order state."""
from __future__ import annotations

import pytest

from nautilus_trader.execution.messages import GenerateOrderStatusReport
from nautilus_trader.model.enums import OrderStatus
from nautilus_trader.core.uuid import UUID4
from nautilus_trader.model.identifiers import ClientOrderId

from backend_nautilus.live.binance_exec_client import RTBLookupTransientError
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R8


def _submitted_entry(tmp_path, direction="LONG"):
    s, v = R8._make(
        tmp_path, direction, cool=10**7, entry=[(999999, 0.1)],
    )
    v.drop = lambda msg: msg.get("e") == "ORDER_TRADE_UPDATE"
    D.enter(s, v)
    R8._run(s, v, 1_200, 50_000.0)
    order = next(
        o for o in v.cache.orders()
        if not o.is_closed and (o.is_inflight or o.is_open)
    )
    return s, v, order


def test_transient_lookup_never_rejects_and_backs_off_within_budget(tmp_path):
    s, v, order = _submitted_entry(tmp_path)
    cid = order.client_order_id
    calls = []

    async def fail(*_a, **_k):
        calls.append(v.t)
        raise D.err(-1008, "order endpoint temporarily unavailable")

    v.query_order = fail
    v.query_algo_order = fail
    command = GenerateOrderStatusReport(
        instrument_id=order.instrument_id,
        client_order_id=ClientOrderId(str(cid)),
        venue_order_id=None,
        command_id=UUID4(),
        ts_init=int((D.B + v.t) * 1_000_000),
    )
    for _ in range(4):
        with pytest.raises(RTBLookupTransientError):
            v.loop.run_until_complete(
                v.client.generate_order_status_report(command),
            )
    # Only the first call hit HTTP (normal + algo endpoint = 2 requests); the
    # rest backed off inside the budget.
    assert len(calls) == 2, calls
    assert not order.is_closed
    assert order.status != OrderStatus.REJECTED
    assert not any(
        type(e).__name__ == "OrderRejected" for e in order.events
    )
    # After the backoff window a new attempt is made; still no rejection.
    v.t += 40_000
    v.run_to(v.t)
    v.pump()
    with pytest.raises(RTBLookupTransientError):
        v.loop.run_until_complete(
            v.client.generate_order_status_report(command),
        )
    assert len(calls) == 4, calls
    assert not order.is_closed
    assert order.status != OrderStatus.REJECTED


def test_engine_inflight_check_does_not_reject_on_unanswered_lookup(tmp_path):
    s, v, order = _submitted_entry(tmp_path, "SHORT")
    cid = order.client_order_id

    async def unavailable(*_a, **_k):
        raise TimeoutError("lookup timed out")

    v.query_order = unavailable
    v.query_algo_order = unavailable
    for _ in range(8):
        v.t += 6_000
        v.run_to(v.t)
        v.pump()
        v.loop.create_task(v.ee._check_inflight_orders())
        for _ in range(8):
            v.pump()
    assert not order.is_closed
    assert order.status == OrderStatus.SUBMITTED
    assert not any(
        type(e).__name__ == "OrderRejected" for e in order.events
    )


def test_authoritative_absence_still_allows_present_resolution(tmp_path):
    s, v, order = _submitted_entry(tmp_path, "LONG")
    cid = order.client_order_id

    async def absent(*_a, **_k):
        raise D.err(-2013, "Order does not exist.")

    v.query_order = absent
    v.query_algo_order = absent
    for _ in range(8):
        v.t += 6_000
        v.run_to(v.t)
        v.pump()
        v.loop.create_task(v.ee._check_inflight_orders())
        for _ in range(8):
            v.pump()
        if order.is_closed:
            break
    assert order.is_closed
    # CANCELED, not REJECTED: a fill proved later can still be applied (S26).
    assert order.status == OrderStatus.CANCELED
