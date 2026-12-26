"""T28/S6,S24: a stop of ours never outlives a flat venue for long.

The venue read proves flat while the cache still believes the position open
and the order lookup is unavailable; the live reduce-only stop must be
cancelled on that read (not after the repair finally resolves), and no new
position may be opened while any protective order is still live.
"""
from __future__ import annotations

import pytest

from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R8

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


def _live_stops(v):
    return [
        o for o in v.o.values()
        if o.get("algo") and o["live"] and not str(o["c"]).startswith("web")
    ]


def _open_then_flat(tmp_path, direction, *, lookups_down):
    s, v = R8._make(tmp_path, direction, cool=10**7)
    m = s._live_mass_status_reconciler
    m._exposure_interval_ms = 1000.0
    m._interval_ms = 1000.0
    D.enter(s, v)
    D.run(s, v, v.t, v.t + 3_000, 50_000.0, 50)
    assert abs(v.pos) > 1e-9
    assert _live_stops(v)
    if lookups_down:
        async def unavailable(*_a, **_k):
            raise D.err(-1008, "order endpoint temporarily unavailable")
        v.query_order = unavailable
        v.query_all_orders = unavailable
    # The venue becomes flat by a trade of ours whose report is lost; cache
    # still believes the position open, and userTrades proves the flat venue.
    target = next(
        o for o in v.o.values()
        if o.get("k") == "LIMIT" and o.get("r") and o.get("oid")
    )
    v.trades.append((next(v.tid), v.t, target, 0.1, 50_000.0))
    v.pos = 0.0
    return s, v, m


@DIRS
@pytest.mark.parametrize("lookups_down", [False, True])
def test_flat_venue_cancels_live_stop_within_one_read_and_confirmation(
    tmp_path, direction, lookups_down,
):
    s, v, m = _open_then_flat(tmp_path, direction, lookups_down=lookups_down)
    before = v.req["cancel_stop"]
    m.request_read()
    # One venue read plus its cancel round-trip (latency/ack 20+20 ms).
    D.run(s, v, v.t, v.t + 1_500, 50_000.0, 50)
    assert not _live_stops(v), (v.reqt[-12:], v.pos, m.status())
    assert v.req["cancel_stop"] > before


@DIRS
def test_flat_stop_blocks_a_new_entry_until_cancel_confirmed(tmp_path, direction):
    s, v, m = _open_then_flat(tmp_path, direction, lookups_down=True)
    # Keep the protective order live while the next entry is tried.
    v.fail["cancel_stop"] = lambda _c: D.err(-1008, "injected cancel failure")
    for strategy in s._strategies.values():
        strategy.cooldown_seconds = 0
    s._last_signal_time.clear()
    s._bridge._adapter.set("ohlcv_close", 50_003.0)
    m.request_read()
    asked = v.req["entry"]
    D.run(s, v, v.t, v.t + 2_000, 50_000.0, 50)
    assert _live_stops(v)
    assert v.req["entry"] == asked, v.reqt[-12:]
    assert abs(v.pos) <= 1e-9
