"""T25 (S6, S19, S23, S24): provisional stop life on BOTH ambiguous paths.

Path 1 (missing): the own entry order's reports were lost and its identity
lookup fails.  Path 2 (live own): a compatible own entry order is still listed
as live at the venue and the unknown venue trade cannot be identified.
"""
from __future__ import annotations

import logging
from pathlib import Path

import pytest
from nautilus_trader.model.identifiers import ClientOrderId

import scripts.run_live_nautilus as runner
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R8

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])
PATHS = pytest.mark.parametrize("path", ["missing", "live_own"])
B = D.B


def _side(direction, open_side=True):
    if direction == "LONG":
        return "BUY" if open_side else "SELL"
    return "SELL" if open_side else "BUY"


def _ambiguous(tmp_path, path, direction, *, px=50_000.0, fail_stop=None,
               run_ms=12_000):
    tmp_path = Path(tmp_path)
    if path == "missing":
        s, v = R8._make(tmp_path, direction, cool=10**7)
        m = s._live_mass_status_reconciler
        m._exposure_interval_ms = 2_000.0
        m._interval_ms = 2_000.0
        orig_q, orig_all = v.query_order, v.query_all_orders

        async def unavailable(*_a, **_k):
            raise D.err(-1008, "order endpoint temporarily unavailable")

        v.query_order = unavailable
        v.query_all_orders = unavailable
        v.drop = lambda msg: (
            msg.get("e") == "ORDER_TRADE_UPDATE"
            and not msg.get("o", {}).get("R")
        )
        if fail_stop is not None:
            v.fail["stop"] = fail_stop
        m.request_read()
        D.enter(s, v)
        restore = lambda: (setattr(v, "query_order", orig_q),
                           setattr(v, "query_all_orders", orig_all),
                           setattr(v, "drop", None))
        R8._run(s, v, v.t + run_ms, px)
        return s, v, m, restore, None
    # Path 2: own entry order still live at venue (delayed fill), unknown
    # venue trade from a hand order whose lookup fails.
    s, v = R8._make(tmp_path, direction, cool=10**7, entry=[(999_999, 0.1)])
    m = s._live_mass_status_reconciler
    m._exposure_interval_ms = 2_000.0
    m._interval_ms = 2_000.0
    D.enter(s, v)
    R8._run(s, v, 1_500, 50_000.0)
    hand = dict(
        c="web_t25", S=_side(direction), k="MARKET", q=0.1, z=0.0, r=False,
        p=None, f="GTC", oid=next(v.oid), live=True,
    )
    v.o[hand["c"]] = hand
    v.drop = lambda msg: msg.get("o", {}).get("c") == hand["c"]
    v.otu(hand, "NEW", "NEW")
    v.fill(hand, 0.1)
    orig_q = v.query_order

    async def lookup(symbol=None, order_id=None, orig_client_order_id=None, **k):
        if order_id is not None and str(order_id) == str(hand["oid"]):
            raise D.err(-1008, "order endpoint temporarily unavailable")
        return await orig_q(
            symbol=symbol, order_id=order_id,
            orig_client_order_id=orig_client_order_id, **k,
        )

    v.query_order = lookup
    if fail_stop is not None:
        v.fail["stop"] = fail_stop
    m.request_read()
    restore = lambda: setattr(v, "query_order", orig_q)
    R8._run(s, v, v.t + run_ms, px)
    return s, v, m, restore, hand


def _live_stops(v):
    return [o for o in v.o.values() if o.get("algo") and o["live"]]


def _covers(v):
    if abs(v.pos) <= 1e-9:
        return True
    side = "SELL" if v.pos > 0 else "BUY"
    return sum(
        o["q"] - o["z"] for o in v.o.values()
        if o.get("algo") and o["live"] and o["S"] == side
    ) + 1e-9 >= abs(v.pos)


@PATHS
@DIRS
def test_provisional_stop_is_one_whole_reduce_only_stop_and_holds_entries(
    tmp_path, path, direction,
):
    s, v, m, _restore, _hand = _ambiguous(tmp_path, path, direction)
    owner = s._protection_owner()
    prov = owner.provisional_stop_status()
    expected = 0.1 if direction == "LONG" else -0.1
    assert v.pos == pytest.approx(expected)
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(0.0)
    assert m.entry_hold_reason() == "mass_status_order_identity_unproved"
    assert v.req["close"] == 0
    assert not [r for r in s.native_trade_history if r.get("status") == "CLOSED"]
    assert prov is not None and prov["accepted"] is True
    assert prov["quantity"] >= 0.1 - 1e-9
    live = _live_stops(v)
    assert len(live) == 1
    assert live[0]["r"] is True
    assert live[0]["S"] == _side(direction, open_side=False)
    assert live[0]["q"] - live[0]["z"] >= 0.1 - 1e-9
    assert live[0]["sp"] == pytest.approx(prov["trigger_price"])
    assert v.req["target"] == 0
    tags = v.cache.order(next(
        o.client_order_id for o in v.cache.orders()
        if str(o.client_order_id) == prov["client_order_id"]
    )).tags
    assert "RTB-LEG:provisional_stop" in [str(t) for t in tags]


@DIRS
def test_provisional_stop_becomes_normal_stop_when_entry_confirmed(tmp_path, direction):
    s, v, m, restore, _hand = _ambiguous(
        tmp_path / "confirm", "missing", direction, run_ms=12_000,
    )
    owner = s._protection_owner()
    prov = owner.provisional_stop_status()
    cid = prov["client_order_id"]
    restore()
    R8._run(s, v, v.t + 25_000, 50_000.0)
    expected = 0.1 if direction == "LONG" else -0.1
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(expected)
    assert v.pos == pytest.approx(expected)
    assert m.entry_hold_reason() is None
    assert owner.provisional_stop is None
    assert m.status()["order_identity_unconfirmed"] is False
    assert v.req["close"] == 0
    live = _live_stops(v)
    assert len(live) == 1, live
    assert live[0]["c"] == cid
    assert live[0]["q"] - live[0]["z"] >= 0.1 - 1e-9
    assert str(s._bracket_sl_id) == cid
    assert v.req["stop"] == 1


@PATHS
@DIRS
def test_provisional_stop_refused_then_accepted_without_close_or_booking(
    tmp_path, path, direction,
):
    refusing = {"on": True}

    def refuse(_c):
        return (
            D.err(-2021, "Order would immediately trigger.")
            if refusing["on"] else None
        )

    s, v, m, _restore, _hand = _ambiguous(
        tmp_path, path, direction, fail_stop=refuse, run_ms=8_000,
    )
    owner = s._protection_owner()
    expected = 0.1 if direction == "LONG" else -0.1
    # Refused while the venue refuses: no stop accepted, no close/booking.
    assert v.pos == pytest.approx(expected)
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(0.0)
    assert m.entry_hold_reason()
    assert v.req["close"] == 0
    assert not _live_stops(v)
    assert owner.provisional_stop_status() is not None
    # Venue accepts again: the provisional stop is retried and accepted.
    refusing["on"] = False
    v.fail.pop("stop", None)
    R8._run(s, v, v.t + 8_000, 50_000.0)
    live = _live_stops(v)
    assert len(live) == 1 and _covers(v)
    assert live[0]["S"] == _side(direction, open_side=False)
    assert v.req["close"] == 0
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(0.0)


@PATHS
@DIRS
def test_provisional_stop_already_crossed_waits_for_safe_price(
    tmp_path, path, direction, caplog,
):
    caplog.set_level(logging.CRITICAL, logger="signals.yaml_signal_strategy")
    sign = 1 if direction == "LONG" else -1
    crossed = 50_000.0 - sign * 400.0
    s, v, m, _restore, _hand = _ambiguous(
        tmp_path, path, direction, px=crossed, run_ms=8_000,
    )
    owner = s._protection_owner()
    expected = 0.1 if direction == "LONG" else -0.1
    assert v.pos == pytest.approx(expected)
    assert m.entry_hold_reason()
    assert v.req["close"] == 0
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(0.0)
    assert not _live_stops(v)
    prov = owner.provisional_stop_status()
    assert prov is not None and prov["crossed"] is True
    assert any(
        "crossed" in r.getMessage() and "provisional stop" in r.getMessage()
        for r in caplog.records
    )
    # Price on the safe side: the same provisional stop is submitted and accepted.
    R8._run(s, v, v.t + 8_000, 50_000.0)
    live = _live_stops(v)
    assert len(live) == 1 and _covers(v)
    assert v.req["close"] == 0
    assert owner.provisional_stop_status()["accepted"] is True


@PATHS
@DIRS
def test_provisional_stop_fills_while_undecided_no_second_close(
    tmp_path, path, direction,
):
    s, v, m, _restore, _hand = _ambiguous(
        tmp_path, path, direction, run_ms=12_000,
    )
    owner = s._protection_owner()
    assert owner.provisional_stop_status()["accepted"] is True
    sign = 1 if direction == "LONG" else -1
    before_close = v.req["close"]
    R8._run(s, v, v.t + 4_000, 50_000.0 - sign * 400.0)
    assert abs(v.pos) <= 1e-9  # the provisional stop filled at the venue
    assert v.req["close"] == before_close  # no second close/book while undecided
    assert m.entry_hold_reason() == "mass_status_order_identity_unproved"
    prov = owner.provisional_stop_status()
    assert prov is not None
    assert prov["fill_seen"] is True
    assert prov["filled_qty"] == pytest.approx(0.1)
    assert not _live_stops(v)
    # Still no closed ledger row booked while the identity is unknown.
    assert not [r for r in s.native_trade_history if r.get("status") == "CLOSED"]


@DIRS
def test_provisional_stop_fill_is_booked_once_when_entry_is_known(tmp_path, direction):
    s, v, m, restore, _hand = _ambiguous(
        tmp_path / "fillbook", "missing", direction, run_ms=12_000,
    )
    sign = 1 if direction == "LONG" else -1
    R8._run(s, v, v.t + 4_000, 50_000.0 - sign * 400.0)
    assert abs(v.pos) <= 1e-9
    assert v.req["close"] == 0
    restore()
    R8._run(s, v, v.t + 25_000, 50_000.0)
    assert v.req["close"] == 0  # never a second close
    assert m.entry_hold_reason() is None
    assert abs(v.pos) <= 1e-9
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(0.0)
    closed = [r for r in s.native_trade_history if r.get("status") == "CLOSED"]
    assert len(closed) == 1, s.native_trade_history
    assert closed[0]["exit_fill_quantity"] == pytest.approx(0.1)
    venue_cash = sum(
        (1 if o["S"] == "SELL" else -1) * q * px - q * px * 0.0005
        for _, _, o, q, px in v.trades
    )
    assert s._native_current_equity == pytest.approx(100_000.0 + venue_cash, abs=0.02)


@DIRS
def test_provisional_stop_cancelled_when_position_turns_foreign(tmp_path, direction):
    s, v, m, restore, hand = _ambiguous(
        tmp_path / "foreign", "live_own", direction, run_ms=12_000,
    )
    owner = s._protection_owner()
    prov = owner.provisional_stop_status()
    assert prov is not None and _live_stops(v)
    before_cancel = v.req["cancel_stop"]
    before_eq = s._native_current_equity
    restore()
    R8._run(s, v, v.t + 20_000, 50_000.0)
    assert owner.provisional_stop is None
    assert not _live_stops(v)
    assert v.req["cancel_stop"] > before_cancel
    assert v.req["close"] == 0
    assert v.pos == pytest.approx(0.1 if direction == "LONG" else -0.1)
    assert s._native_current_equity == pytest.approx(before_eq)
    assert m.entry_hold_reason() is None or m.status()["order_identity_unconfirmed"] is False


@DIRS
def test_provisional_stop_cancelled_when_venue_turns_flat(tmp_path, direction):
    s, v, m, _restore, _hand = _ambiguous(
        tmp_path / "flat", "missing", direction, run_ms=12_000,
    )
    owner = s._protection_owner()
    assert owner.provisional_stop_status() is not None
    before = v.req["cancel_stop"]
    v.pos = 0.0  # venue closed externally while identity is still unknown
    R8._run(s, v, v.t + 12_000, 50_000.0)
    assert owner.provisional_stop is None
    assert not _live_stops(v)
    assert v.req["cancel_stop"] > before
    assert v.req["close"] == 0
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(0.0)


@PATHS
@DIRS
def test_provisional_stop_doubt_never_ends_operator_sees(tmp_path, path, direction, caplog):
    caplog.set_level(logging.WARNING, logger="backend_nautilus.live.mass_status")
    s, v, m, _restore, _hand = _ambiguous(
        tmp_path, path, direction, run_ms=12_000,
    )
    owner = s._protection_owner()
    ides = v.t
    # Ten minutes of REST unavailable: still one provisional stop, no close,
    # no booking, entries held, and the operator is told in status + log.
    while v.t < ides + 600_000:
        D.tick(s, v, v.t + 5_000, 50_000.0)
    m.request_read()
    D.tick(s, v, v.t + 1_000, 50_000.0)
    expected = 0.1 if direction == "LONG" else -0.1
    assert v.pos == pytest.approx(expected)
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(0.0)
    assert m.entry_hold_reason() == "mass_status_order_identity_unproved"
    assert v.req["close"] == 0
    assert _covers(v) and len(_live_stops(v)) == 1
    status = m.status()
    assert status["order_identity_unconfirmed"] is True
    assert status["entries_hold_reason"] == "mass_status_order_identity_unproved"
    assert status["provisional_stop"] is not None
    assert any(
        r.levelno >= logging.CRITICAL and "identity still unresolved" in r.getMessage()
        and "Operator" in r.getMessage()
        for r in caplog.records
    )


@PATHS
@DIRS
def test_provisional_stop_process_stop_and_death_before_identity_known(
    tmp_path, path, direction,
):
    s, v, m, _restore, _hand = _ambiguous(
        tmp_path / "stop", path, direction, run_ms=12_000,
    )
    owner = s._protection_owner()
    expected = 0.1 if direction == "LONG" else -0.1
    before_eq = s._native_current_equity
    before_req = len(v.reqt)
    # Graceful stop: leave the venue position and provisional stop untouched.
    # S26: an own entry still live at the venue is cancelled, and nothing else.
    own = [
        o["c"] for o in v.o.values()
        if o["live"] and not o["r"] and not o["c"].startswith("web")
    ]
    assert len(own) == (1 if path == "live_own" else 0)
    s.stop()
    v.pump()
    for _ in range(60):
        v.run_to(v.t + 50)
        v.pump()
    requests = [
        (k, c) for _t, k, c in v.reqt[before_req:]
        if k in ("close", "stop", "cancel", "cancel_stop", "modify", "target")
    ]
    assert requests == [("cancel", c) for c in own], requests
    assert all(not v.o[c]["live"] and v.o[c]["z"] == 0 for c in own)
    assert all(v.cache.order(ClientOrderId(c)).is_closed for c in own)
    assert v.pos == pytest.approx(expected)
    assert _covers(v) and len(_live_stops(v)) == 1
    assert s._native_current_equity == pytest.approx(before_eq)
    foreign = getattr(s, "_shutdown_foreign_position", None)
    assert foreign is not None
    assert foreign["source"] == "unresolved_order_identity"
    assert foreign["side"] == _side(direction)
    state_file = tmp_path / "state.json"
    runner._save_state(
        str(state_file), "bd", s._native_current_equity, None,
        foreign_position=foreign,
    )
    state = runner._load_state(str(state_file), 100_000.0)
    assert state["position"] is None
    assert state["foreign_position"]["source"] == "unresolved_order_identity"
    # Death: no on_stop at all; the real reduce-only stop is still at venue
    # and the next start with an open venue read refuses to arm.
    s2, v2, m2, _r2, _h2 = _ambiguous(
        tmp_path / "death", path, direction, run_ms=12_000,
    )
    assert _covers(v2) and len(_live_stops(v2)) == 1
    next_s, _ = R8._make(tmp_path / "next", direction, cool=10**7)
    with pytest.raises(runner.TestnetReconciliationRefusedError):
        runner._reconcile_testnet_state(
            next_s, state, portfolio_position={
                "side": direction, "quantity": abs(v2.pos),
            },
        )
