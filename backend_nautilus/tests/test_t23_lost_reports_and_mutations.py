"""T23 (S6, S21, S23, S24): round-12 repairs and the surviving mutations.

Y1/Y2/Y4 live in test_verifier_round12.py (copied verbatim).  Here: the Y3
rule itself (an in-flight order explains a difference only with its side,
its quantity and the time a report normally takes; an accepted resting stop
explains nothing; a trailing move never discards a read), the stated bound of
an unproved difference while the trailing moves every second, the foreign
position naming of the mixed fuzz (seed 6000283) in message and snapshot, and
one guard test for each mutation that survived the round-12 list (1, 4, 5,
6, 10, 11, 13, 15) plus the essential crossed close.
"""
from __future__ import annotations

import logging
from decimal import Decimal
from types import SimpleNamespace

import pytest

from nautilus_trader.model.enums import OrderSide

from backend_nautilus.signals.models import ExitCondition
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests.test_t21_trailing_and_exit import (
    _active_stop,
    _configure_trailing,
)

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


def _trailing_session(tmp_path, direction, *, trailing=True, entry=None, **kw):
    kwargs = dict(cool=10**7, **kw)
    if entry is not None:
        kwargs["entry"] = entry
    s, v = D.make(tmp_path, direction, **kwargs)
    s._live_mass_status_reconciler._exposure_interval_ms = 5_000.0
    for strategy in s._strategies.values():
        cfg = strategy.exit_config
        cfg.trailing_enabled = trailing
        cfg.trailing_type = "percentage"
        cfg.trailing_pct = 0.1
        cfg.trailing_activation_rr = 0.1
        cfg.max_hold_seconds = 0
    return s, v


def _covered(v) -> bool:
    if abs(v.pos) <= 1e-9:
        return True
    side = "SELL" if v.pos > 0 else "BUY"
    stops = sum(
        o["q"] - o["z"] for o in v.o.values()
        if o.get("algo") and o["live"] and o["S"] == side
    )
    return stops + v.closes() + 1e-9 >= abs(v.pos)


def _drop_second_entry_slice(v):
    seen = [0]

    def drop(m):
        o = m["o"]
        if m["e"] != "ORDER_TRADE_UPDATE" or o["x"] != "TRADE" or o["R"]:
            return False
        seen[0] += 1
        return seen[0] == 2

    v.drop = drop


# ── Y3: side, quantity, time, waiting stop, read not discarded ────────────

def test_in_flight_order_explains_only_with_side_quantity_and_settle_time(tmp_path):
    s, v = _trailing_session(tmp_path, "LONG", trailing=False)
    rec = s._live_mass_status_reconciler
    now = float(D.B + v.t)
    rec._order_activity_ms["entry"] = now - 1_000.0
    orders = {
        "entry": SimpleNamespace(
            side=OrderSide.BUY, leaves_qty=Decimal("0.03"),
        ),
    }
    assert rec._in_flight_explains_position({"entry"}, orders, 0.03, now) is True
    # Wrong side, too small or past the report settle window: no explanation.
    assert rec._in_flight_explains_position({"entry"}, orders, -0.03, now) is False
    assert rec._in_flight_explains_position({"entry"}, orders, 0.04, now) is False
    assert rec._in_flight_explains_position(
        {"entry"}, orders, 0.03, now + rec._in_flight_ms,
    ) is False
    # An order with no recent activity does not explain either.
    assert rec._in_flight_explains_position(
        {"entry"}, orders, 0.03, now + rec._in_flight_ms + 1.0,
    ) is False


def _snapshot_now(v):
    loop = v.loop
    return {
        "positions": loop.run_until_complete(v.query_futures_position_risk()),
        "open_orders": loop.run_until_complete(v.query_open_orders()),
        "open_algo": loop.run_until_complete(v.query_open_algo_orders()),
    }


@DIRS
def test_accepted_waiting_stop_explains_no_position_difference(tmp_path, direction):
    """A replacement stop the venue accepted and did not trigger explains nothing."""
    s, v = _trailing_session(tmp_path, direction, trailing=False)
    D.enter(s, v)
    # Wait past the settle window of the targets and entry so only the stop
    # is inside it, then mark the accepted stop as recent activity.
    D.run(s, v, 1_010, 8_000, 50_000.0, 50)
    stop = _active_stop(v)
    rec = s._live_mass_status_reconciler
    now = float(D.B + v.t)
    rec._order_activity_ms[stop["c"]] = now - 100.0
    cache_net = float(v.pf.net_position(v.inst.id))
    saved = v.pos
    v.pos = 0.0  # venue flat: difference equals minus the whole position
    try:
        context = rec._compare_snapshot(_snapshot_now(v), now)
    finally:
        v.pos = saved
    expected = round(0.0 - cache_net, 9)
    assert abs(context["position_diff"] - expected) <= 1e-9, context
    assert stop["c"] in context["in_flight"], context
    assert context["difference"] is True


@DIRS
def test_trailing_move_every_second_does_not_hide_a_lost_slice(tmp_path, direction):
    """S23/S19: longest unproved difference while trailing moves equals the
    no-trailing target, and a trailing move never discards a read."""
    results = {}
    for trailing in (False, True):
        s, v = _trailing_session(
            tmp_path / f"t{int(trailing)}", direction, trailing=trailing,
            entry=[(5, 0.05), (60, 0.03)],
        )
        s._live_mass_status_reconciler._exposure_interval_ms = 5_000.0
        _drop_second_entry_slice(v)
        sg = 1 if direction == "LONG" else -1
        D.enter(s, v)
        diff_ms = longest_diff = run = 0
        end = 30_000
        while v.t < end:
            D.tick(s, v, v.t + 50, round(50_000.0 + sg * 9.0 * v.t / 1000.0, 1))
            differs = (
                abs(float(v.pf.net_position(v.inst.id)) - v.pos) > 1e-9
            )
            if differs:
                run += 50
                longest_diff = max(longest_diff, run)
            else:
                run = 0
            diff_ms += 50 if differs else 0
        status = s._live_mass_status_reconciler.status()
        assert status["repairs"] == 1, status
        assert status["discarded_by_reason"].get("order_activity", 0) == 0, status
        assert _covered(v), (v.pos, v.stops())
        assert abs(float(v.pf.net_position(v.inst.id)) - v.pos) <= 1e-9
        if trailing:
            stop_reqs = [t for t, kind, _c in v.reqt if kind == "stop"]
            assert len(stop_reqs) >= 4, stop_reqs
        results[trailing] = (diff_ms, longest_diff)
    # Same target as without trailing: the trailing never explains or
    # discards the real difference away.
    assert results[True] == results[False], results
    assert results[True][1] <= 10_000, results


# ── point 3: seed 6000283 shape names the foreign position ────────────────

def test_unexplained_hand_position_names_itself_in_message_and_snapshot(tmp_path, caplog):
    caplog.set_level(logging.CRITICAL, logger="backend_nautilus.live.mass_status")
    s, v = _trailing_session(tmp_path, "LONG", trailing=False)
    rec = s._live_mass_status_reconciler
    rec._exposure_interval_ms = 5_000.0
    # Flat bot whose cache and session orders are empty; the venue position
    # exists, and no venue trade proves it (the lost report of seed 6000283).
    v.pos = 0.02
    v.trades = []
    D.run(s, v, 1_000, 120_000, 50_000.0, 100)
    critical = [r.getMessage() for r in caplog.records if r.levelno >= logging.CRITICAL]
    assert any(
        "FOREIGN/HAND position" in msg and "Operator:" in msg
        and ("flatten" in msg or "Close" in msg)
        for msg in critical
    ), critical
    status = rec.status()
    assert status["unproved_difference"] is True
    foreign = status["foreign_position"]
    assert foreign is not None, status
    assert foreign["side"] == "BUY"
    assert foreign["qty"] == pytest.approx(0.02, abs=1e-9)
    assert "flatten" in status["operator_action"].lower()
    episode = s.live_episode_status()
    assert episode is not None
    assert episode["foreign_position"] is not None
    assert episode["foreign_position"]["qty"] == pytest.approx(0.02, abs=1e-9)
    assert "flatten" in (episode.get("operator_action") or "").lower()


# ── mutation guards (round-12 list survivors + 4 and 5) ───────────────────

def test_synthetic_position_repair_is_not_counted_twice_in_the_net_proof(tmp_path):
    """Seed 7000331 / 6000283 class: a position repair already booked an
    unknown trade; the next lost manual close must still be proved."""
    s, v = _trailing_session(tmp_path, "LONG", trailing=False)
    rec = s._live_mass_status_reconciler
    rec._exposure_interval_ms = 5_000.0

    def hand(side, qty, cid):
        o = dict(c=cid, S=side, k="MARKET", q=qty, r=False, p=None, f="GTC",
                 z=0.0, oid=next(v.oid), live=True)
        v.o[cid] = o
        v.drop = lambda m: m["o"].get("c") == cid
        v.otu(o, "NEW", "NEW")
        v.at(5, lambda: v.fill(o, qty))
        v.at(20, lambda: setattr(v, "drop", None))

    D.enter(s, v)
    D.run(s, v, 1_010, 2_000, 50_000.0, 50)
    # First manual add while the bot is open: report lost, repaired by a
    # synthetic position fill (adopted portion of the intervened stretch).
    hand("BUY", 0.02, "web_add")
    D.run(s, v, v.t, v.t + 25_000, 50_000.0, 50)
    assert v.pos == pytest.approx(0.12)
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(0.12)
    assert rec.status()["repairs"] >= 1, rec.status()
    # Then a manual close of the whole venue position with a lost report:
    # the earlier synthetic repair must not make the proof fail.
    hand("SELL", 0.12, "web_close")
    D.run(s, v, v.t, v.t + 45_000, 50_000.0, 50)
    assert abs(v.pos) <= 1e-9
    assert abs(float(v.pf.net_position(v.inst.id))) <= 1e-9, rec.status()
    assert rec.status()["unproved_difference"] is False, rec.status()


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_mutation_1_trailing_never_moves_the_stop_back(tmp_path, direction):
    s, v = _trailing_session(tmp_path, direction, trailing=False)
    D.enter(s, v)
    D.run(s, v, 1_010, 2_000, 50_000.0, 50)
    old = _active_stop(v)
    old_trigger = float(old["sp"])
    owner = s._protection_owner()
    before = dict(v.req)
    step = -100.0 if direction == "LONG" else 100.0
    assert owner.request_stop_trigger(old_trigger + step, now_ms=float(D.B + v.t)) is False
    assert v.req["stop"] == before["stop"]
    assert old["live"] and float(old["sp"]) == old_trigger


@DIRS
def test_mutation_4_crossed_close_keeps_the_stop_until_it_fills(tmp_path, direction):
    s, v = _trailing_session(tmp_path, direction, trailing=True)
    D.enter(s, v)
    D.run(s, v, 1_010, 2_000, 50_000.0, 50)
    old = _active_stop(v)
    sg = 1 if direction == "LONG" else -1
    v.fail["stop"] = lambda c: D.err(-1008, "x")
    v.fail["close"] = lambda c: D.err(-1008, "x") if v.t < 9_000 else None
    D.run(s, v, 2_000, 5_000, lambda t: 50_000.0 + sg * (t - 2_000) / 10.0, 50)
    while v.t < 8_500:
        D.tick(s, v, v.t + 50, 50_000.0 + sg * 200.0)
        assert old["live"], (v.t, old, v.reqt)
    assert v.req["close"] >= 1, v.reqt
    D.run(s, v, v.t, 20_000, 50_000.0 + sg * 200.0, 50)
    assert abs(v.pos) <= 1e-9
    assert s.native_trade_history[-1]["exit_reason"] == "trailing_stop"


@DIRS
def test_mutation_5_refused_crossed_trailing_stop_books_trailing_stop(tmp_path, direction):
    s, v = _trailing_session(tmp_path, direction, trailing=True)
    D.enter(s, v)
    D.run(s, v, 1_010, 2_000, 50_000.0, 50)
    sg = 1 if direction == "LONG" else -1
    v.fail["stop"] = lambda c: D.err(-2021, "Order would immediately trigger.")
    v.fail["close"] = lambda c: D.err(-1008, "x") if v.req["close"] < 2 else None
    D.run(s, v, 2_000, 4_000, lambda t: 50_000.0 + sg * (t - 2_000) / 10.0, 50)
    D.run(s, v, v.t, 20_000, 50_200.0 if sg > 0 else 49_800.0, 50)
    assert abs(v.pos) <= 1e-9
    assert s.native_trade_history[-1]["exit_reason"] == "trailing_stop"


def test_mutation_6_pending_replacement_quantity_follows_a_partial_exit(tmp_path):
    s, v = D.make(tmp_path, "LONG", cool=10**7, tp=50.0)
    D.enter(s, v)
    D.run(s, v, 1_010, 2_000, 50_000.0, 50)
    owner = s._protection_owner()
    old = _active_stop(v)
    assert float(old["q"]) == pytest.approx(0.1)
    # Delay the venue answer so the trailing replacement stays pending.
    v.lat = 600
    assert owner.request_stop_trigger(49_900.0, now_ms=float(D.B + v.t)) is True
    pending = owner.stop_replacement
    assert isinstance(pending, dict)
    assert pending["target_quantity"] == pytest.approx(0.1)
    # TP1 fills half the position while the replacement is on its way.
    target = next(
        o for o in v.o.values()
        if o["k"] == "LIMIT" and o["live"] and o["r"] and o["q"] > 0.05 - 1e-9
    )
    v.fill(target, 0.05)
    v.pump()
    v.run_to(v.t + 50)
    v.pump()
    assert abs(v.pos) == pytest.approx(0.05)
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(0.05)
    # Another trailing call at the same trigger updates the pending target
    # quantity to the remaining open quantity, not the old one.
    assert owner.request_stop_trigger(49_900.0, now_ms=float(D.B + v.t)) is True
    assert isinstance(owner.stop_replacement, dict)
    assert owner.stop_replacement["target_quantity"] == pytest.approx(0.05)


def test_mutation_10_silence_timer_does_not_consume_an_unused_grid_step(tmp_path):
    s, v = D.make(tmp_path, "LONG", cool=3600)
    for strategy in s._strategies.values():
        cfg = strategy.exit_config
        cfg.trailing_enabled = False
        cfg.tp1_close_pct = 100.0
        strategy.exit_conditions = [ExitCondition(
            module="general", indicator="ohlcv_close", operator=">=",
            value=50_100.0, description="exit gate",
        )]
    D.enter(s, v)
    D.run(s, v, 1_010, 2_000, 50_000.0, 50)
    s._bridge._adapter.set("ohlcv_close", 50_000.0)
    # Timer runs a grid step with no action: the step is not consumed, so the
    # next trade tick in the same grid step still decides.
    t_step = 2_500
    v.run_to(t_step)
    v.pump()
    s._run_live_intrabar_silence_timer(int((D.B + t_step) * 1_000_000))
    v.pump()
    assert v.req["close"] == 0, v.reqt
    s._bridge._adapter.set("ohlcv_close", 50_100.0)
    D.tick(s, v, t_step + 50, 50_000.0)
    assert v.req["close"] >= 1, v.reqt


@DIRS
def test_mutation_11_stop_follows_the_venue_side_after_a_hand_reverse(tmp_path, direction):
    from backend_nautilus.tests import test_verifier_round8 as R8
    s, v = R8._open(tmp_path, direction, 16_500)
    v.px = 50_000.0 - v.sign * 8.0
    side = "SELL" if v.sign > 0 else "BUY"
    o = dict(c="web_rev", S=side, k="MARKET", q=.15, r=False, p=None, f="GTC",
             z=0.0, oid=next(v.oid), live=True)
    v.o["web_rev"] = o
    v.otu(o, "NEW", "NEW")
    v.at(5, lambda: v.fill(o, .15))
    asked = len(v.reqt)
    for _ in range(40):
        D.tick(s, v, v.t + 50, v.px)
        if v.pos == 0 and s._current_position is None:
            break
    stops = [
        (v.o.get(c), kind) for _t, kind, c in v.reqt[asked:]
        if kind == "stop" and c in v.o
    ]
    assert stops, v.reqt[asked:]
    # Every stop submitted after the hand reverse protects the real venue
    # side: BUY for a short venue position, SELL for a long one.
    assert all(
        o["S"] == ("BUY" if v.sign > 0 else "SELL") for o, _k in stops
    ), [(o["S"], o["q"]) for o, _k in stops]
    for _ in range(20):
        D.tick(s, v, v.t + 50, v.px)
    live = [o for o in v.o.values() if o.get("algo") and o["live"]]
    assert all(o["S"] == ("BUY" if v.sign > 0 else "SELL") for o in live)


def test_mutation_13_second_corrective_close_after_a_late_timestamp(tmp_path):
    s, v, sg = _late_slice_then_close(tmp_path, "LONG")
    owner = s._protection_owner()
    row = owner.corrective_row
    assert row is not None and row["status"] == "OPEN"
    assert owner.corrective_close_submit_ms is not None
    assert owner.corrective_close_ids, owner.corrective_close_ids
    before = v.req["close"]
    # A new late slice arrives with an old exchange timestamp (older than the
    # first corrective close submit).  The exchange clock has moved past the
    # submit cooldown, so the remainder gets its close at once; the close
    # cooldown must use the current exchange clock, not the old timestamp.
    owner._now_ms(float(D.B + v.t + 1_500))
    v.pos = round(v.pos + 0.02, 3)
    owner.corrective_row["remaining_quantity"] += 0.02
    owner._ensure_corrective_close(float(D.B + 1_000), 50_000.0)
    v.run_to(v.t + 50)
    v.pump()
    assert v.req["close"] > before, v.reqt



def _late_slice_then_close(tmp_path, direction):
    s, v = D.make(
        tmp_path, direction, entry=[(5, .06), (3200, .04)], cool=0.2,
    )
    D.enter(s, v)
    D.run(s, v, v.t, 1_500, 50_000.0, 20)
    from backend_nautilus.signals.exit_manager import ExitSignal
    s._submit_native_exit(ExitSignal("max_hold_time", 50_000.0), 50_000.0, D.B + v.t)
    v.pump()
    D.run(s, v, v.t, 2_700, 50_000.0, 20)
    assert abs(v.pos) <= 1e-9
    # The venue takes long to answer the first corrective close: it stays in
    # flight, unaccepted, while the next late slice arrives.
    v.lat = 3_000
    D.run(s, v, v.t, 4_300, 50_120.0, 20)
    owner = s._protection_owner()
    assert owner.corrective_close_ids
    return s, v, (1 if direction == "LONG" else -1)


@DIRS
def test_mutation_15_accepted_replacement_follows_the_newer_level(tmp_path, direction):
    s, v = _trailing_session(tmp_path, direction, trailing=False)
    D.enter(s, v)
    D.run(s, v, 1_010, 2_000, 50_000.0, 50)
    owner = s._protection_owner()
    old = _active_stop(v)
    level1 = 49_900.0 if direction == "LONG" else 50_100.0
    level2 = 49_950.0 if direction == "LONG" else 50_050.0
    v.lat = 400
    assert owner.request_stop_trigger(level1, now_ms=float(D.B + v.t)) is True
    assert isinstance(owner.stop_replacement, dict)
    # A better level arrives while the first replacement is still on its way.
    assert owner.request_stop_trigger(level2, now_ms=float(D.B + v.t)) is True
    v.lat = 20
    for _ in range(60):
        D.tick(s, v, v.t + 50, 50_000.0)
    triggers = sorted(
        float(o["sp"]) for o in v.o.values()
        if o.get("algo") and o["live"] and not o.get("oid")
    )
    assert any(abs(t - level2) <= 0.2 for t in triggers), (triggers, v.reqt)


@DIRS
def test_essential_crossed_close_is_not_blocked_by_a_stop_throttle(tmp_path, direction):
    """S23: a venue throttle raised by refused stops must not delay a close."""
    s, v = _trailing_session(tmp_path, direction, trailing=True)
    D.enter(s, v)
    D.run(s, v, 1_010, 2_000, 50_000.0, 50)
    sg = 1 if direction == "LONG" else -1
    v.fail["stop"] = lambda c: D.err(-1008, "overloaded")
    v.fail["close"] = lambda c: D.err(-1008, "overloaded") if v.t < 9_000 else None
    D.run(s, v, 2_000, 5_000, lambda t: 50_000.0 + sg * (t - 2_000) / 10.0, 50)
    while v.t < 8_500:
        D.tick(s, v, v.t + 50, 50_000.0 + sg * 200.0)
    assert v.req["close"] >= 1, v.reqt
    D.run(s, v, v.t, 20_000, 50_000.0 + sg * 200.0, 50)
    assert abs(v.pos) <= 1e-9
    assert s.native_trade_history[-1]["exit_reason"] == "trailing_stop"
