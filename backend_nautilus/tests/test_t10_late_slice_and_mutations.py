"""T10 (S6/S12/S18): late slice closed by any stop; guards the six surviving mutations.

Every test here fails when one of the six mutations listed in L43 is applied
(see `scripts/t10_mutation_check.py`-equivalent run in the handoff report).
"""
from __future__ import annotations

import pytest
from nautilus_trader.model.identifiers import ClientOrderId

from backend_nautilus.signals.exit_manager import ExitSignal
from backend_nautilus.signals.intrabar_protection import IntrabarProtection
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy
from backend_nautilus.tests import _t9_live_venue_double as D


def _tags(v, order_id):
    order = v.cache.order(ClientOrderId(order_id))
    return [str(t) for t in (getattr(order, "tags", None) or ())]


def _live_stops(v):
    return [
        o for o in v.o.values()
        if o.get("algo") and o["live"] and not o.get("oid")
    ]


def _corrective_stops(v):
    return [
        o for o in _live_stops(v)
        if "RTB-LEG:corrective_stop" in _tags(v, o["c"])
    ]


def _two_episode_late_slice(tmp_path, direction, **k):
    """Entry 1 closes flat; entry 2 opens; entry 1's late slice arrives."""
    s, v = D.make(
        tmp_path, direction, entry=[(5, .06), (3200, .04)], cool=0.2, **k,
    )
    v.sign = 1 if direction == "LONG" else -1
    D.enter(s, v)
    D.run(s, v, v.t, 1_500, 50_000.0, 20)
    s._submit_native_exit(ExitSignal("max_hold_time", 50_000.0), 50_000.0, D.B + v.t)
    v.pump()
    D.run(s, v, v.t, 2_700, 50_000.0, 20)
    v.entry_plan = [(5, .1)]
    s._last_signal_time.clear()
    s._bridge._adapter.set("ohlcv_close", 50_003.0)
    D.run(s, v, v.t, 3_900, 50_100.0, 20)
    return s, v


# ── W3 / S18: the row of a late slice closed by any stop ──────────────────

def _assert_late_slice_row_booked(s, v, *, exit_price):
    owner = s._protection_owner()
    assert not owner.has_pending_corrective()
    now_ms = D.B + v.t
    assert s._intrabar_entry_guards_reason(now_ms, now_ms * 10**6, exit_price) is None
    rows = s.native_trade_history
    assert all(row["status"] == "CLOSED" for row in rows)
    late = [r for r in rows if r.get("source") == "late_entry_slice"]
    assert len(late) == 1, rows
    row = late[0]
    assert row["entry_quantity"] == pytest.approx(0.04)
    assert row["exit_fill_quantity"] == pytest.approx(0.04)
    assert row["exit_reason"] == "stop_loss"
    assert row["entry_fee"] == pytest.approx(50100.0 * 0.04 * 0.0005, abs=1e-6)
    assert row["exit_fee"] == pytest.approx(exit_price * 0.04 * 0.0005, abs=1e-6)
    sign = 1.0 if str(row.get("entry_side")).upper() == "BUY" else -1.0
    expected_pnl = (
        (exit_price - 50100.0) * 0.04 * sign - row["entry_fee"] - row["exit_fee"]
    )
    assert row["realized_pnl"] == pytest.approx(expected_pnl, abs=1e-6)
    # A new signal is accepted again afterwards.
    before = v.req["entry"]
    s._last_signal_time.clear()
    s._bridge._adapter.set("ohlcv_close", 50_004.0)
    D.run(s, v, v.t, v.t + 2_000, 50_000.0, 20)
    assert v.req["entry"] > before


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_late_slice_closed_by_its_stop_is_booked_and_frees_entries(tmp_path, direction):
    s, v = _two_episode_late_slice(tmp_path, direction)
    v.fail["close"] = lambda c: D.err(-1008, "overloaded") if v.t < 14_000 else None
    D.run(s, v, v.t, 8_000, 50_100.0, 20)
    assert abs(v.pos) == pytest.approx(.14)
    D.run(s, v, v.t, 20_000, 50_000.0 - v.sign * 400, 20)
    assert v.pos == 0
    _assert_late_slice_row_booked(s, v, exit_price=50_000.0 - v.sign * 400)
    assert not D.problems(s, v)


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_late_slice_closed_by_its_corrective_stop_before_the_active_stop(
    tmp_path, direction,
):
    """The corrective stop (closer to the price) fires before the active stop."""
    s, v = _two_episode_late_slice(tmp_path, direction)
    v.fail["close"] = lambda c: D.err(-1008, "overloaded") if v.t < 14_000 else None
    D.run(s, v, v.t, 8_000, 50_100.0, 20)
    assert abs(v.pos) == pytest.approx(.14)
    # Only the corrective stop is beyond at the exact trigger price; the
    # active episode's stop sits 0.5 further away.
    trigger = 49_850.0 if direction == "LONG" else 50_350.0
    D.run(s, v, v.t, 9_000, trigger, 20)
    assert abs(v.pos) == pytest.approx(.1)
    D.run(s, v, v.t, 20_000, 50_000.0 - v.sign * 400, 20)
    assert v.pos == 0
    _assert_late_slice_row_booked(s, v, exit_price=trigger)
    assert not D.problems(s, v)


# ── mutation guards (L43) ────────────────────────────────────────────────

@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_fault_fallback_stop_uses_the_closing_side(tmp_path, direction):
    """Mutation: fallback stop side inverted."""
    s, v = D.make(tmp_path, direction)
    v.fail["stop"] = lambda c: D.err(-1008, "overloaded") if v.t < 2_000 else None
    D.enter(s, v)
    D.run(s, v, v.t, 1_100, 50_000.0, 20)
    assert abs(v.pos) > 1e-9 and v.stops() == 0
    v.run_to(2_500)
    owner = s._protection_owner()
    owner.stop_submit_times = []
    owner.stop_retry_at_ms = None
    s._last_trade_ts_ns = (D.B + 2_500) * 1_000_000
    pos_before = abs(v.pos)
    before = set(v.o)
    owner.record_fault("t10", RuntimeError("injected"))
    v.pump()
    v.run_to(2_600)
    created = [o for o in v.o.values() if o.get("algo") and o["c"] not in before]
    assert len(created) == 1, v.reqt
    stop = created[0]
    assert stop["S"] == ("SELL" if direction == "LONG" else "BUY")
    assert stop["r"] is True
    assert stop["q"] == pytest.approx(pos_before, abs=1e-9)


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_corrective_stop_is_capped_by_the_venue_position_beside_an_oversized_stop(
    tmp_path, direction,
):
    """Mutation: corrective stop not capped to the venue position."""
    s, v = D.make(
        tmp_path, direction, entry=[(5, .06), (3200, .04)], tp=50.0, cool=0.2,
    )
    D.enter(s, v)
    D.run(s, v, v.t, 1_500, 50_000.0, 20)
    s._submit_native_exit(ExitSignal("max_hold_time", 50_000.0), 50_000.0, D.B + v.t)
    v.pump()
    D.run(s, v, v.t, 2_700, 50_000.0, 20)
    assert abs(v.pos) < 1e-9
    v.entry_plan = [(5, .1)]
    s._last_signal_time.clear()
    s._bridge._adapter.set("ohlcv_close", 50_003.0)
    D.run(s, v, v.t, 3_000, 50_100.0, 20)
    assert abs(v.pos) == pytest.approx(.1)
    # Fill TP1 (.05) while the stop resize is refused: the accepted stop still
    # covers the full .1 (S12 oversized stop stays until the new one accepts).
    targets = [o for o in v.o.values() if o["k"] == "LIMIT" and o["live"] and o["r"]]
    assert targets
    # Refuse only the oversized-stop replacement / close retries until 9 s
    # (the .05 resize stop), while a corrective stop for the .04 late slice
    # is allowed: this isolates the cap under test.
    current_stop = {"qty": 0.0}
    original_new_algo = v.new_algo_order

    async def gated_new_algo(**k):
        current_stop["qty"] = float(k["quantity"])
        return await original_new_algo(**k)

    v.new_algo_order = gated_new_algo
    v.fail["stop"] = lambda c: (
        D.err(-1008, "overloaded")
        if v.t < 9_000 and current_stop["qty"] > 0.041 else None
    )
    v.fail["close"] = lambda c: D.err(-1008, "overloaded") if v.t < 9_000 else None
    v.fill(targets[0], .05)
    v.pump()
    D.run(s, v, v.t, 4_600, 50_100.0, 20)
    owner = s._protection_owner()
    assert owner.corrective_row is not None and owner.corrective_row["status"] == "OPEN"
    # The late .04 slice arrives at ~4205 while the oversized .1 stop is live:
    # venue position .09, accepted stop .1 — the corrective stop must not add
    # quantity on top (it would sum .14 of reduce-only stops for .09 at venue).
    while v.t < 8_000:
        D.tick(s, v, v.t + 20, 50_100.0)
        assert abs(v.pos) == pytest.approx(.09)
        assert v.stops() <= 0.1 + 1e-9, (
            v.t, v.stops(), [(_tags(v, o["c"]), o["q"]) for o in _live_stops(v)],
        )
        assert not _corrective_stops(v), _corrective_stops(v)
    assert owner.corrective_row is not None
    assert owner._corrective_desired_qty() == pytest.approx(0.04)
    # Venue recovers: the episode finishes cleanly.
    v.new_algo_order = original_new_algo
    v.fail["stop"] = None
    v.fail["close"] = None
    D.run(s, v, v.t, 20_000, 50_100.0, 20)
    assert not D.problems(s, v)


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_position_closed_does_not_cancel_a_corrective_stop_while_its_slice_is_open(
    tmp_path, direction,
):
    """Mutation: flat sweep cancels the corrective stop.

    The strategy drops a stale PositionClosed while the venue net is not flat
    (next test); this pins the owner contract itself: a flat sweep must never
    cancel a corrective stop whose late slice is still open at the venue.
    """
    s, v, sg = _late_slice_with_corrective_stop(tmp_path, direction)
    owner = s._protection_owner()
    assert owner.corrective_row is not None
    assert abs(v.pos) == pytest.approx(0.06)
    stops = _corrective_stops(v)
    assert len(stops) == 1
    cancels_before = v.req["cancel_stop"]
    owner.on_position_closed()
    v.pump()
    v.run_to(v.t + 200)
    assert v.req["cancel_stop"] == cancels_before
    assert stops[0]["live"] is True
    assert v.stops() + 1e-9 >= abs(v.pos)


def _late_slice_with_corrective_stop(tmp_path, direction):
    sg = 1 if direction == "LONG" else -1
    s, v = D.make(
        tmp_path, direction, entry=[(5, .04), (2500, .06)],
    )
    D.enter(s, v)
    D.run(s, v, v.t, 1_800, 50_000.0, 20)
    s._submit_native_exit(ExitSignal("max_hold_time", 50_000.0), 50_000.0, D.B + v.t)
    v.pump()
    D.run(s, v, v.t, 2_400, 50_000.0, 20)
    assert abs(v.pos) < 1e-9
    v.fail["close"] = lambda c: D.err(-1008, "overloaded") if 2_400 <= v.t < 9_000 else None
    D.run(s, v, v.t, 4_000, 50_000.0, 20)
    assert abs(v.pos) == pytest.approx(0.06)
    assert len(_corrective_stops(v)) == 1
    return s, v, sg


def test_rejected_cancels_are_spaced_out(tmp_path):
    """Mutation: cancel spacing removed (V4)."""
    s, v = D.make(tmp_path, "LONG")
    D.enter(s, v)
    D.run(s, v, v.t, 2_000, 50_000.0, 20)
    t0 = v.t
    t_reject_end = t0 + 10_000
    v.fail["cancel"] = lambda c: D.err(-2010, "Order rejected") if v.t < t_reject_end else None
    v.fail["cancel_stop"] = lambda c: D.err(-2010, "Order rejected") if v.t < t_reject_end else None
    s._submit_native_exit(ExitSignal("max_hold_time", 50_000.0), 50_000.0, D.B + v.t)
    v.pump()
    D.run(s, v, v.t, t_reject_end, 50_000.0, 100)
    cancels = [
        (t, c) for t, k, c in v.reqt
        if k in ("cancel", "cancel_stop") and t0 < t < t_reject_end
    ]
    assert cancels, v.reqt
    # Spacing doubles per order (1 s, 2 s, 4 s, 8 s): at most 4 attempts per
    # bracket order in 10 s (3 orders -> <= 12); without spacing the 4/s
    # cancel budget allows ~40 attempts.
    assert len(cancels) <= 14, cancels
    by_cid: dict[str, list[float]] = {}
    for t, cid in cancels:
        by_cid.setdefault(cid, []).append(t)
    for cid, times in by_cid.items():
        gaps = [b - a for a, b in zip(times, times[1:])]
        assert all(gap >= 950.0 for gap in gaps), (cid, times)
    D.run(s, v, v.t, t_reject_end + 20_000, 50_000.0, 100)
    assert not [o for o in v.o.values() if o["live"]]
    assert not D.problems(s, v)


def test_classification_prunes_a_closed_close_order(tmp_path, monkeypatch):
    """Mutation: classification keeps closed close ids (V3).

    Models the live race where a tick runs classification after the engine
    applied the close fill to the cache but before the strategy processed its
    queued OrderFilled callback.
    """
    s, v = D.make(tmp_path, "LONG")
    D.enter(s, v)
    D.run(s, v, v.t, 2_000, 50_000.0, 20)
    owner = s._protection_owner()
    s._submit_native_exit(ExitSignal("max_hold_time", 50_000.0), 50_000.0, D.B + v.t)
    v.pump()
    seen: dict = {}
    original = YAMLSignalStrategy.on_order_filled

    def patched(self, event):
        if self is s:
            cid = str(getattr(event, "client_order_id", None))
            if cid in owner.active_close_ids:
                order = owner._order(cid)
                if order is not None and order.is_closed:
                    seen["cid"] = cid
                    owner.classification()
                    seen["after"] = set(owner.active_close_ids)
        return original(self, event)

    monkeypatch.setattr(YAMLSignalStrategy, "on_order_filled", patched)
    D.run(s, v, v.t, v.t + 600, 50_000.0, 20)
    assert "cid" in seen, "race window not reproduced"
    assert seen["cid"] not in seen["after"]
    assert not seen["after"]
    assert not D.problems(s, v)


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_stale_position_closed_is_ignored_while_a_position_is_open(
    tmp_path, direction, monkeypatch,
):
    """Mutation: stale PositionClosed guard removed."""
    s, v = D.make(tmp_path, direction, cool=0.2)
    events = []
    original = YAMLSignalStrategy.on_position_closed

    def capture(self, event):
        if self is s:
            events.append(event)
        return original(self, event)

    monkeypatch.setattr(YAMLSignalStrategy, "on_position_closed", capture)
    D.enter(s, v)
    D.run(s, v, v.t, 1_500, 50_000.0, 20)
    s._submit_native_exit(ExitSignal("max_hold_time", 50_000.0), 50_000.0, D.B + v.t)
    v.pump()
    D.run(s, v, v.t, 2_600, 50_000.0, 20)
    assert abs(v.pos) < 1e-9 and events
    stale = events[-1]
    # New episode opens a fresh position with its own stop.
    v.entry_plan = [(5, .1)]
    s._last_signal_time.clear()
    s._bridge._adapter.set("ohlcv_close", 50_003.0)
    D.run(s, v, v.t, 3_400, 50_000.0, 20)
    assert abs(v.pos) == pytest.approx(.1)
    assert s._current_position is not None
    stop = _live_stops(v)
    assert len(stop) == 1 and stop[0]["live"]
    row = s._native_open_trade
    assert row is not None and row["status"] == "OPEN"
    cancels_before = v.req["cancel"] + v.req["cancel_stop"]
    # The previous position's PositionClosed arrives late, while net != 0.
    s.on_position_closed(stale)
    v.pump()
    assert s._current_position is not None
    assert s._native_open_trade is row and row["status"] == "OPEN"
    assert stop[0]["live"] is True
    assert v.req["cancel"] + v.req["cancel_stop"] == cancels_before
    assert abs(v.pos) == pytest.approx(.1)
    assert not D.problems(s, v)


def test_numeric_side_and_order_type_values_are_normalised():
    """Mutations: numeric side (1/2) and OrderType mapping removed (V1/V2)."""
    from nautilus_trader.model.enums import OrderSide, OrderType

    from backend_nautilus.signals.intrabar_protection import (
        _normalise_fill,
        _order_type,
        _side,
    )
    from backend_nautilus.signals.yaml_signal_strategy import _order_side_text

    assert _side(OrderSide.BUY) == "BUY"
    assert _side(OrderSide.SELL) == "SELL"
    assert _side(1) == "BUY" and _side(2) == "SELL"
    assert _order_side_text(1) == "BUY" and _order_side_text(2) == "SELL"
    assert _order_type(OrderType.STOP_MARKET) == "STOP_MARKET"
    fill = _normalise_fill({
        "order_side": 2, "order_type": int(OrderType.STOP_MARKET),
        "quantity": "0.04", "price": "50000",
    })
    assert fill["order_side"] == "SELL"
    assert fill["order_type"] == "STOP_MARKET"
    assert fill["quantity"] == pytest.approx(0.04)
