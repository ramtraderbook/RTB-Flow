"""T34: sparse market events are normal. A healthy session sends each order once.

On the real venue nothing may arrive for seconds, while the silence timer and the
watcher heartbeat both run, often in the same millisecond.  `run_sparse` is also
loaded by path against the previous release to compare the orders of both.
"""
from __future__ import annotations

import random
from collections import Counter

import pytest
from nautilus_trader.model.identifiers import ClientOrderId

from backend_nautilus.tests import _t9_live_venue_double as D, test_verifier_round8 as R8

STEP_MS = 50


def _quiet(s, v, ms):
    """No market data: only the clock timers and the heartbeat run."""
    end = v.t + ms
    while v.t < end:
        v.run_to(v.t + STEP_MS)
        v.pump()
        getattr(s, "_live_status_poll_now", lambda: None)()


def run_sparse(tmp_path, seed, side, lane, monkeypatch=None):
    rng = random.Random(seed)
    build = D.H._build
    if lane == "bar_close":
        D.H._build = lambda *a, **k: build(*a, **{**k, "mode": lane})
    try:
        s, v = R8._make(
            tmp_path, side, cool=10**7,
            eo="market" if lane == "bar_close" else "limit_fok",
            entry=[(5, .1)], lat=rng.randint(50, 300), ack=rng.randint(50, 300),
        )
    finally:
        D.H._build = build
    v.client._rtb_clock_offset_ms = 0.0
    queries = []
    for name in ("query_order", "query_algo_order"):
        real = getattr(v, name)

        async def counted(*a, _real=real, **k):
            queries.append((v.t, k.get("orig_client_order_id") or k.get("client_algo_id")))
            return await _real(*a, **k)

        setattr(v, name, counted)
    # A minute of sparse market before the entry: drift has time to build up.
    D.tick(s, v, 1_000, 50_000.0)
    for _ in range(8):
        _quiet(s, v, rng.randint(3_000, 10_000))
        D.tick(s, v, v.t + STEP_MS, 50_000.0)
    _quiet(s, v, rng.randint(3_000, 10_000))
    if lane == "bar_close":
        D.tick(s, v, v.t + STEP_MS, 50_000.0)
        s._bridge._adapter.set("ohlcv_close", 50_000.0)
        s._evaluate(float(D.B + v.t))
        v.pump()
    else:
        D.enter(s, v, v.t + STEP_MS)
    for _ in range(3):
        _quiet(s, v, rng.randint(3_000, 10_000))
        D.tick(s, v, v.t + STEP_MS, 50_000.0)
    s._submit_native_exit(D.ExitSignal("max_hold_time", v.px), v.px, D.B + v.t)
    v.pump()
    _quiet(s, v, 6_000)
    D.tick(s, v, v.t + STEP_MS, 50_000.0)
    _quiet(s, v, 6_000)
    orders = sorted(
        (o.order_type.name, o.side.name, str(o.quantity), o.status.name)
        for o in v.cache.orders()
    )
    return {
        "orders": orders, "requests": dict(Counter(k for _, k, _ in v.reqt)),
        "queries": len(queries), "pos": v.pos,
        "live": [o for o in v.o.values() if o["live"]],
        "drift_ms": (
            float(s.__dict__.get("_live_silence_last_exchange_ms", 0.0) or 0.0)
            - (D.B + v.t)
        ),
        "exc": v.exc,
    }


@pytest.mark.parametrize("seed", range(4))
@pytest.mark.parametrize("side", ["LONG", "SHORT"])
@pytest.mark.parametrize("lane", ["intrabar", "bar_close"])
def test_healthy_sparse_session_sends_each_order_once(tmp_path, seed, side, lane):
    out = run_sparse(tmp_path, seed, side, lane)
    assert out["pos"] == 0 and not out["live"] and not out["exc"]
    expected = {"entry": 1, "stop": 1, "target": 2, "close": 1}
    sent = {k: v for k, v in out["requests"].items() if not k.startswith("cancel")}
    assert sent == expected, out
    assert out["queries"] == 0, out


def test_silence_clock_never_runs_ahead_of_the_clock_it_reads(tmp_path):
    s, v = R8._make(tmp_path, "LONG", cool=10**7)
    D.tick(s, v, 1_000, 50_000.0)
    _quiet(s, v, 30_000)
    now = float(D.B + v.t)
    for _ in range(20):  # several readers in the same millisecond
        assert s._live_exchange_now_ms(now) <= now + 1.0


@pytest.mark.parametrize("wall_jump_ms", [-60_000, 60_000])
def test_age_of_an_order_ignores_a_wall_clock_jump(tmp_path, monkeypatch, wall_jump_ms):
    """Live ages come from the monotonic clock, not from any wall clock."""
    from types import SimpleNamespace

    from nautilus_trader.common.component import LiveClock

    from backend_nautilus.live import binance_exec_client

    s, v = R8._make(tmp_path, "LONG", cool=10**7)
    rec = s._live_mass_status_reconciler
    ticks = [5_000_000_000]
    monkeypatch.setattr(
        binance_exec_client, "time", SimpleNamespace(monotonic_ns=lambda: ticks[0]),
    )
    monkeypatch.setattr(rec, "_client", SimpleNamespace(_clock=LiveClock()))
    born = rec._age_now_ms()
    monkeypatch.setattr(
        rec, "_exchange_now_ms", lambda: float(D.B + wall_jump_ms),
    )
    ticks[0] += 700 * 10**6
    assert rec._age_now_ms() - born == pytest.approx(700.0)


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_a_storm_of_doubt_reports_sends_one_substitute_per_bound(tmp_path, side):
    """Whatever calls it, and however often: one new stop per full bound."""
    s, v = R8._make(tmp_path, side, cool=10**7, eo="limit_fok", entry=[(5, .1)])

    async def never(**kwargs):
        v.req["stop"] += 1
        v.reqt.append((v.t, "stop", kwargs["client_algo_id"]))
        await v.loop.create_future()

    v.new_algo_order = never
    rec = s._live_mass_status_reconciler
    D.enter(s, v)
    for _ in range(120):
        v.run_to(v.t + STEP_MS)
        v.pump()
        for order in list(v.cache.orders()):
            if order.is_reduce_only and not order.is_closed:
                rec._note_doubtful(str(order.client_order_id))
        getattr(s, "_live_status_poll_now", lambda: None)()
    sent = [t for t, kind, _ in v.reqt if kind == "stop"]
    assert len(sent) >= 2, v.reqt
    assert min(b - a for a, b in zip(sent, sent[1:])) >= 1_500, sent


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_stop_cancels_sent_together_never_leave_the_position_bare(tmp_path, side):
    s, v = R8._make(tmp_path, side, cool=10**7, eo="limit_fok", entry=[(5, .1)])
    D.enter(s, v)
    _quiet(s, v, 1_000)
    owner = s._protection_owner()
    first = str(s._bracket_sl_id)
    order = v.cache.order(ClientOrderId(first))
    owner._submit_stop_order(order.side, .1, float(order.trigger_price))
    _quiet(s, v, 1_000)
    stops = [
        str(o.client_order_id) for o in v.cache.orders()
        if o.order_type.name == "STOP_MARKET" and not o.is_closed
    ]
    assert len(stops) == 2
    # Both cancels are asked in one pass, before either report returns.
    sent = [owner._cancel_order_cid(cid, is_stop=True, force=True) for cid in stops]
    assert sent.count(True) == 1
    _quiet(s, v, 3_000)
    assert v.stops() >= abs(v.pos) > 0


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_two_flat_reads_close_together_do_not_confirm_each_other(tmp_path, side):
    s, v = R8._make(tmp_path, side, cool=10**7)
    rec = s._live_mass_status_reconciler
    rec._ownership_identity_unconfirmed = True
    resting = {"open_algo": [object()]}
    D.tick(s, v, 1_000, 50_000.0)
    assert not rec._flat_answer_may_strip(resting)
    v.run_to(v.t + 50)
    assert not rec._flat_answer_may_strip(resting)
    v.run_to(v.t + 1_000)
    assert rec._flat_answer_may_strip(resting)
