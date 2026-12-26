"""T31/S26: an entry left unanswered is saved, and asked before trading again."""
import pytest

import scripts.run_live_nautilus as runner
from backend_nautilus.tests import _t9_live_venue_double as D, test_verifier_round8 as R8

DIRS = pytest.mark.parametrize("side", ["LONG", "SHORT"])


def _idle(s, v, ms):
    D.run(s, v, v.t, v.t + ms, 50_000, 50)


@DIRS
def test_session_end_saves_the_unresolved_entry(tmp_path, monkeypatch, side):
    s, v = R8._make(tmp_path, side, cool=10**7, eo="limit_ioc", entry=[(5, .1)])

    async def submit(**kwargs):
        raise D.err(-1007, "unknown")

    v.new_order = submit
    D.enter(s, v)
    _idle(s, v, 100)
    records = s._shutdown_unresolved_entry_records()
    cid = str(v.cache.orders()[0].client_order_id)
    assert [r["client_order_id"] for r in records] == [cid]
    assert records[0]["final_after_ms"] > D.B + v.t

    state = str(tmp_path / "state.json")
    monkeypatch.setattr(
        runner, "_SHUTDOWN_SAVE_EXTRA", {"unresolved_entries": records}, raising=False,
    )
    runner._save_state(state, "bd", 1000.0, None)
    assert runner._load_state(state, 1.0)["unresolved_entries"] == records


def _next_start(tmp_path, side, cid="O-prior-1", final_in_ms=5_000):
    s, v = R8._make(tmp_path, side, cool=10**7, eo="limit_fok", entry=[(5, .1)])
    rec = s._live_mass_status_reconciler
    rec.note_prior_unresolved(
        [{"client_order_id": cid, "final_after_ms": D.B + v.t + final_in_ms}],
    )
    return s, v, rec


@DIRS
def test_next_start_holds_entries_until_the_absence_is_final(tmp_path, side):
    s, v, rec = _next_start(tmp_path, side)
    D.enter(s, v)
    _idle(s, v, 2_000)
    assert rec.entry_hold_reason() == "entry_outcome_unresolved"
    assert v.req["entry"] == 0
    _idle(s, v, 8_000)
    assert rec.prior_unresolved_records() == []
    assert rec.entry_hold_reason() is None


def _venue_order(v, side, cid, **extra):
    order = dict(
        c=cid, S="BUY" if side == "LONG" else "SELL", k="LIMIT", q=.1, z=0.0,
        r=False, p=50_000.0, f="GTC", oid=next(v.oid), live=True,
    )
    order.update(extra)
    v.o[cid] = order
    return order


@DIRS
def test_next_start_cancels_a_prior_entry_that_is_alive(tmp_path, side):
    s, v, rec = _next_start(tmp_path, side)
    order = _venue_order(v, side, "O-prior-1")
    _idle(s, v, 6_000)
    assert not order["live"]
    assert rec.prior_unresolved_records() == []


@DIRS
def test_next_start_does_not_trade_on_a_prior_entry_that_filled(tmp_path, side, caplog):
    s, v, rec = _next_start(tmp_path, side)
    order = _venue_order(v, side, "O-prior-1", k="MARKET", p=None)
    v.drop = lambda message: True
    v.fill(order, .1)
    _idle(s, v, 8_000)
    D.enter(s, v, v.t)
    _idle(s, v, 1_000)
    assert v.req["entry"] == 0 and v.req["close"] == 0
    assert rec.entry_hold_reason() == "entry_outcome_unresolved"
    assert "O-prior-1 of the earlier session FILLED" in caplog.text


def _algo_stop(v, side, cid):
    order = dict(
        c=cid, S="SELL" if side == "LONG" else "BUY", k="STOP_MARKET", q=.1,
        q0=.1, z=0.0, r=True, p=None, f="GTC", oid=None, live=True, algo=True,
        aid=next(v.aid), sp=49_000.0 if side == "LONG" else 51_000.0,
    )
    v.o[cid] = order
    return order


@DIRS
@pytest.mark.parametrize("hand", [False, True])
def test_next_start_prior_stop_target_and_a_hand_position(tmp_path, side, hand):
    s, v = R8._make(tmp_path, side, cool=10**7, eo="limit_fok", entry=[(5, .1)])
    stop = _algo_stop(v, side, "O-prior-stop")
    target = _venue_order(
        v, side, "O-prior-target", r=True, p=60_000.0 if side == "LONG" else 40_000.0,
        S="SELL" if side == "LONG" else "BUY",
    )
    if hand:
        order = _venue_order(v, side, "web_hand", k="MARKET", p=None)
        v.drop = lambda message: message.get("o", {}).get("c") == "web_hand"
        v.fill(order, .1)
    s._live_mass_status_reconciler.note_prior_unresolved([
        {"client_order_id": cid, "final_after_ms": 0.0, "reduce_only": True}
        for cid in ("O-prior-stop", "O-prior-target")
    ])
    _idle(s, v, 6_000)
    assert not target["live"]
    # A stop is never removed while a position could depend on it.
    assert stop["live"] is hand
    assert v.req["close"] == 0 and v.req["stop"] == 0
