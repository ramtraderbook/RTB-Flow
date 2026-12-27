"""T8 — S6/S12 protection episode, fault recovery, spacing and target repairs."""
from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from nautilus_trader.model.enums import OrderSide

from backend_nautilus.signals.exit_manager import ExitSignal
from backend_nautilus.tests import test_intrabar_partial_entries as h
from backend_nautilus.tests._t5k_fault_guard import (  # noqa: F401
    _t5k_no_swallowed_protection_faults,
)

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


def _fill_sign(direction):
    return 1.0 if direction == "LONG" else -1.0


def _open_episode(tmp_path, name, direction, entry_order="limit_ioc", qty=0.1):
    s, v, _ = h._build(
        tmp_path, name, entry_order=entry_order, direction=direction,
        live=True, tp1_close_pct=50.0,
    )
    v.enforce_reduce_only = True
    e = h._place_entry(s, v, entry_order=entry_order)
    return s, v, e


def _fund_open(v, entry, qty=0.1, ts=1500):
    v.fill_order(entry, qty, 50_000.0, ts)
    v.accept_all(ts)
    assert abs(v.net) > 1e-9
    return v


def _flatten_episode_one(v, entry, direction, fill_qty=0.06, ts=1500):
    sign = _fill_sign(direction)
    v.fill_order(entry, fill_qty, 50_000.0, ts)
    v.accept_all(ts)
    stop = v.active_stops()[0]
    trigger = float(stop.trigger_price)
    v.fill_order(stop, fill_qty, trigger, ts + 100)
    assert v.net == pytest.approx(0.0, abs=1e-9)
    return stop


def _place_next_entry(s, v, entry_order, ts=2000):
    s._last_signal_time.clear()
    s._bridge._adapter.set("ohlcv_close", 50_000.0 + (ts % 7))
    s.on_trade_tick(h._trade_tick(ts, 50_000.0))
    if entry_order == "market":
        s.on_trade_tick(h._trade_tick(ts + 10, 50_000.0))
    else:
        s.on_quote_tick(h._quote(ts + 10, 50_000.0))
    entries = v.tagged("RTB-LEG:entry")
    entry = entries[-1]
    v.accept(entry, ts + 10)
    return entry


def _ledger_fee_sum(s):
    return sum(
        float(row.get("entry_fee") or 0.0) + float(row.get("exit_fee") or 0.0)
        for row in s.native_trade_history
    )


def _venue_fee_sum(v):
    return sum(float(f["commission"]) for f in v.fills)


@DIRS
def test_late_slice_of_previous_entry_does_not_mix_with_new_position(tmp_path, direction):
    s, v, e1 = _open_episode(tmp_path, "t8_episode_late", direction)
    _flatten_episode_one(v, e1, direction)
    sign = _fill_sign(direction)

    e2 = _place_next_entry(s, v, "limit_ioc", ts=2000)
    v.fill_order(e2, 0.1, 50_000.0, 2100)
    v.accept_all(2100)
    assert len(v.tagged("RTB-LEG:entry")) == 2
    assert v.net == pytest.approx(sign * 0.1, abs=1e-9)

    # Late slice of entry 1 arrives while position 2 is open.
    v.fill_order(e1, 0.04, 50_000.0, 2200)
    v.accept_all(2200)
    corrective = [
        o for o in v.tagged("RTB-LEG:reconcile_stale_fill")
        if o.is_open and not o.is_closed
    ]
    assert len(corrective) == 1, v.lifecycle[-8:]
    assert float(corrective[0].quantity) == pytest.approx(0.04, abs=1e-9)
    v.fill_order(corrective[0], 0.04, 50_000.0, 2210)

    # Position 2 remains open with the full protection of its own episode.
    assert v.net == pytest.approx(sign * 0.1, abs=1e-9)
    assert s._current_position is not None
    assert s._native_open_trade is not None
    assert str(s._native_open_trade.get("entry_client_order_id")) == str(e2.client_order_id)
    assert float(s._native_open_trade["entry_quantity"]) == pytest.approx(0.1, abs=1e-9)
    assert not s._native_open_trade.get("exit_fill_quantity")
    stops = [o for o in v.active_stops() if o._accepted]
    assert sum(float(o.leaves_qty) for o in stops) + 1e-9 >= 0.1
    tps = v.active_tps()
    assert sum(float(o.leaves_qty) for o in tps) <= 0.1 + 1e-9

    rows = s.native_trade_history
    assert len(rows) == 3, rows
    assert rows[0]["status"] == "CLOSED" and rows[0]["exit_reason"] == "stop_loss"
    assert rows[1]["status"] == "OPEN"
    assert rows[2]["status"] == "CLOSED"
    assert rows[2]["exit_reason"] == "reconcile_stale_fill"
    assert float(rows[2]["entry_quantity"]) == pytest.approx(0.04, abs=1e-9)
    assert float(rows[2].get("exit_fill_quantity") or 0.0) == pytest.approx(0.04, abs=1e-9)
    assert _ledger_fee_sum(s) == pytest.approx(_venue_fee_sum(v), abs=1e-6)

    # Closing position 2 leaves every ledger row closed and fees conserved.
    stop2 = v.active_stops()[0]
    v.fill_order(stop2, 0.1, float(stop2.trigger_price), 3000)
    assert v.net == pytest.approx(0.0, abs=1e-9)
    assert s._current_position is None
    assert all(row["status"] == "CLOSED" for row in s.native_trade_history)
    assert _ledger_fee_sum(s) == pytest.approx(_venue_fee_sum(v), abs=1e-6)


@DIRS
def test_no_new_entry_is_sent_while_corrective_close_is_pending(tmp_path, direction):
    s, v, e1 = _open_episode(tmp_path, "t8_episode_noentry", direction)
    _flatten_episode_one(v, e1, direction)

    v.fill_order(e1, 0.04, 50_000.0, 1800)
    corrective = [
        o for o in v.tagged("RTB-LEG:reconcile_stale_fill")
        if o.is_open and not o.is_closed
    ]
    assert len(corrective) == 1
    v.reject_order(corrective[0], 1810, "overloaded")

    # A new signal tries to enter while the corrective close waits for retry.
    _place_next_entry(s, v, "limit_ioc", ts=2000)
    assert len(v.tagged("RTB-LEG:entry")) == 1
    assert v.net == pytest.approx(_fill_sign(direction) * 0.04, abs=1e-9)

    # The corrective close retries and closes only its own slice.
    retried = None
    for t in range(2810, 3200, 5):
        s.on_trade_tick(h._trade_tick(t, 50_000.0))
        s.on_quote_tick(h._quote(t + 1, 50_000.0))
        v.accept_all(t)
        pending = [
            o for o in v.tagged("RTB-LEG:reconcile_stale_fill")
            if o.is_open and not o.is_closed
        ]
        if pending:
            retried = pending[0]
            v.fill_order(retried, 0.04, 50_000.0, t + 2)
            break
    assert retried is not None, v.lifecycle[-8:]
    assert v.net == pytest.approx(0.0, abs=1e-9)
    assert s._current_position is None
    assert len(v.tagged("RTB-LEG:entry")) == 1
    assert not v.active_stops() and not v.active_tps()
    rows = s.native_trade_history
    assert len(rows) == 2
    assert all(row["status"] == "CLOSED" for row in rows)
    assert sum(float(r["entry_quantity"]) for r in rows) == pytest.approx(0.1, abs=1e-9)
    assert sum(float(r.get("exit_fill_quantity") or 0.0) for r in rows) == pytest.approx(0.1, abs=1e-9)
    assert _ledger_fee_sum(s) == pytest.approx(_venue_fee_sum(v), abs=1e-6)


@pytest.mark.allows_protection_fault
@DIRS
def test_one_fault_on_a_rejected_close_never_ends_protection(tmp_path, direction):
    s, v, entry = _open_episode(tmp_path, "t8_fault_once", direction)
    _fund_open(v, entry)
    owner = s._protection_owner()
    original, calls = owner.on_close_terminal, []

    def once(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            raise KeyError("one transient fault")
        return original(*a, **k)

    owner.on_close_terminal = once
    s._submit_native_exit(
        ExitSignal("max_hold_time", 50_000.0), 50_000.0, h._BASE_MS + 1600,
    )
    v.reject_order(v.close_orders[-1], 1610, "overloaded")
    for t in range(1700, 62_000, 500):
        s.on_trade_tick(h._trade_tick(t, 50_000.0))
        s.on_quote_tick(h._quote(t + 5, 50_000.0))
        v.accept_all(t)
    stops = sum(float(o.leaves_qty) for o in v.active_stops() if o._accepted)
    assert stops + 1e-9 >= abs(v.net) or any(not o.is_closed for o in v.close_orders)


@pytest.mark.allows_protection_fault
def test_fallback_logs_again_on_new_position_and_bounds_faults(tmp_path, caplog):
    s, _v, _ = _open_episode(tmp_path, "t8_fault_log", "LONG")
    owner = s._protection_owner()
    with caplog.at_level(logging.CRITICAL):
        owner.record_fault("first", ValueError("a"))
    owner.reset()
    caplog.clear()
    with caplog.at_level(logging.CRITICAL):
        owner.record_fault("second", ValueError("b"))
    assert any("handler failed" in r.getMessage() for r in caplog.records)
    for _ in range(3000):
        owner.faults.append(ValueError())
    assert len(owner.faults) <= 10


@pytest.mark.allows_protection_fault
@pytest.mark.parametrize(
    "method",
    ["service", "on_close_terminal", "classification", "_submit_stop_order",
     "_dispatch_scheduled_close"],
)
@DIRS
def test_persistent_fault_in_owner_callback_never_leaves_position_naked(
    tmp_path, method, direction,
):
    s, v, entry = _open_episode(tmp_path, f"t8_fault_{method}", direction)
    owner = s._protection_owner()

    def boom(*_a, **_k):
        raise RuntimeError(f"injected {method}")

    if method == "_submit_stop_order":
        setattr(owner, method, boom)
        _fund_open(v, entry)
    else:
        _fund_open(v, entry)
        if method == "on_close_terminal":
            s._submit_native_exit(
                ExitSignal("max_hold_time", 50_000.0), 50_000.0, h._BASE_MS + 1600,
            )
            setattr(owner, method, boom)
            v.reject_order(v.close_orders[-1], 1610, "overloaded")
        elif method == "_dispatch_scheduled_close":
            stop = v.active_stops()[0]
            v.expire_order(stop, 1600)
            setattr(owner, method, boom)
            beyond = 49_600.0 if direction == "LONG" else 50_400.0
            s.on_trade_tick(h._trade_tick(1610, beyond))
        else:
            setattr(owner, method, boom)
            s.on_trade_tick(h._trade_tick(1600, 50_000.0))
    for t in range(1700, 12_000, 100):
        s.on_trade_tick(h._trade_tick(t, 50_000.0))
        s.on_quote_tick(h._quote(t + 5, 50_000.0))
        v.accept_all(t)
    stops = sum(float(o.leaves_qty) for o in v.active_stops() if o._accepted)
    closing = any(not o.is_closed for o in v.close_orders)
    assert stops + 1e-9 >= abs(v.net) or closing, v.lifecycle[-8:]
    assert owner.fault_count >= 1


@DIRS
def test_close_rejected_stop_retried_every_second_and_at_once_on_safe_quote(
    tmp_path, direction,
):
    s, v, entry = _open_episode(tmp_path, "t8_spacing", direction)
    _fund_open(v, entry)
    beyond = 49_600.0 if direction == "LONG" else 50_400.0
    s._submit_native_exit(
        ExitSignal("max_hold_time", 50_000.0), 50_000.0, h._BASE_MS + 1600,
    )
    # The venue drops the stop: the retries below must bring one back.
    v.reject_order(v.active_stops()[0], 1610, "expired")
    # Price beyond the stop and every close rejected for 3 s.
    for t in range(1620, 4600, 20):
        s.on_trade_tick(h._trade_tick(t, beyond))
        s.on_quote_tick(h._quote(t + 5, beyond))
        for o in [o for o in v.active_stops() if not o._accepted]:
            v.reject_order(o, t, '{"code":-2021,"msg":"was in the market"}')
        v.accept_all(t)
        for o in [o for o in v.close_orders if not o.is_closed]:
            v.reject_order(o, t, "overloaded")
    stop_submissions = [o for o in v.tagged("RTB-LEG:stop_loss")]
    assert len(stop_submissions) >= 3
    assert len(v.close_orders) <= 4  # at most ~2 s spacing while uncovered
    # Best bid/ask returns to the safe side: retry the stop on that event.
    before = len(v.tagged("RTB-LEG:stop_loss"))
    s.on_trade_tick(h._trade_tick(4620, 50_000.0))
    s.on_quote_tick(h._quote(4625, 50_000.0))
    for o in [o for o in v.close_orders if not o.is_closed]:
        v.reject_order(o, 4620, "overloaded")
    v.accept_all(4620)
    assert len(v.tagged("RTB-LEG:stop_loss")) > before
    stops = sum(float(o.leaves_qty) for o in v.active_stops() if o._accepted)
    assert stops + 1e-9 >= abs(v.net), v.lifecycle[-8:]


@DIRS
def test_close_rejected_keeps_the_only_stop_until_the_retried_close_fills(
    tmp_path, direction,
):
    s, v, entry = _open_episode(tmp_path, "t8_kept", direction)
    _fund_open(v, entry)
    (stop,) = v.active_stops()

    def covered():
        assert v.tagged("RTB-LEG:stop_loss") == [stop]
        assert v.active_stops() == [stop], v.lifecycle[-8:]
        assert float(stop.leaves_qty) == pytest.approx(abs(v.net), abs=1e-9)
        assert str(stop.client_order_id) not in v.cancel_calls, v.lifecycle[-8:]

    covered()
    s._submit_native_exit(
        ExitSignal("max_hold_time", 50_000.0), 50_000.0, h._BASE_MS + 1600,
    )
    covered()
    v.reject_order(v.close_orders[-1], 1610, "overloaded")
    covered()
    for t in range(1620, 9000, 20):
        s.on_trade_tick(h._trade_tick(t, 50_000.0))
        s.on_quote_tick(h._quote(t + 5, 50_000.0))
        v.accept_all(t)
        covered()
        if len(v.close_orders) > 1:
            break
    assert len(v.close_orders) == 2, v.lifecycle[-8:]
    close = v.close_orders[-1]
    v.fill_order(close, float(close.quantity), 50_000.0, t + 10)
    assert abs(v.net) < 1e-9
    assert str(stop.client_order_id) in v.cancel_calls, v.lifecycle[-8:]
    assert not v.active_stops()


@DIRS
@pytest.mark.parametrize("entry_order", ["limit_ioc", "limit_fok"])
def test_ioc_eight_slices_stays_covered_within_100ms(tmp_path, direction, entry_order):
    s, v, entry = _open_episode(
        tmp_path, f"t8_slices_{direction}_{entry_order}", direction,
        entry_order=entry_order,
    )
    n = 8
    slices = [0.013] * 7
    slices.append(round(0.1 - sum(slices), 3))
    step = 30
    t0 = 1500
    uncovered_ms = 0
    longest = 0
    for i, q in enumerate(slices):
        t = t0 + i * step
        v.fill_order(entry, q, 50_000.0, t)
        v.accept_all(t)
        s.on_trade_tick(h._trade_tick(t + 1, 50_000.0))
        s.on_quote_tick(h._quote(t + 2, 50_000.0))
        v.accept_all(t + 2)
        stops = sum(float(o.leaves_qty) for o in v.active_stops() if o._accepted)
        closing = any(not o.is_closed for o in v.close_orders)
        if abs(v.net) > 1e-9 and stops + 1e-9 < abs(v.net) and not closing:
            uncovered_ms += step
            longest = max(longest, uncovered_ms)
        else:
            uncovered_ms = 0
    assert longest <= 100, (longest, v.lifecycle[-12:])


def test_tp2_never_exceeds_open_quantity_after_tp1_fills(tmp_path):
    s, v, entry = _open_episode(
        tmp_path, "t8_tp2_cap", "LONG", entry_order="limit_ioc",
    )
    v.fill_order(entry, 0.021, 50_000.0, 1500)
    v.accept_all(1500)
    h._settle_deferred_targets(v, s, 2100)
    tp1 = [o for o in v.active_tps() if o.tags[0] == "RTB-LEG:take_profit_1"][0]
    tp2 = [o for o in v.active_tps() if o.tags[0] == "RTB-LEG:take_profit_2"][0]
    # First TP1 slice leaves 0.011 open while TP1 still holds 0.001.
    v.modify_calls.clear()
    v.fill_order(tp1, 0.010, float(tp1.price), 2200)
    open_now = abs(v.net)
    assert float(tp2.leaves_qty) <= open_now + 1e-9
    assert sum(float(o.leaves_qty) for o in v.active_tps()) <= open_now + 1e-9
    # Second TP1 slice leaves 0.010 open; TP2 must never have been raised to 0.011.
    v.fill_order(tp1, 0.001, float(tp1.price), 2210)
    open_now = abs(v.net)
    assert float(tp2.leaves_qty) <= open_now + 1e-9
    assert sum(float(o.leaves_qty) for o in v.active_tps()) <= open_now + 1e-9
    tp2_mods = [
        call for call in v.modify_calls
        if call[0] == str(tp2.client_order_id)
    ]
    for _cid, qty, _trigger in tp2_mods:
        if qty is not None:
            # modify quantity is total; convert to remaining leaves by filled qty
            filled = float(getattr(tp2, "filled_qty", 0.0) or 0.0)
            assert qty - filled <= open_now + 1e-9


def test_no_modification_sent_for_target_already_being_cancelled(tmp_path):
    s, v, entry = _open_episode(tmp_path, "t8_tp_cancel", "LONG")
    v.fill_order(entry, 0.1, 50_000.0, 1500)
    v.accept_all(1500)
    h._settle_deferred_targets(v, s, 2100)
    tp2 = [o for o in v.active_tps() if o.tags[0] == "RTB-LEG:take_profit_2"][0]
    owner = s._protection_owner()
    v.auto_cancel_ack = False
    owner._cancel_target(tp2)
    # Cancel request is in flight; the venue has not delivered PendingCancel.
    tp2.is_pending_cancel = False
    v.modify_calls.clear()
    owner.apply_target_total(tp2, 0.1)
    assert not [c for c in v.modify_calls if c[0] == str(tp2.client_order_id)]


@pytest.mark.parametrize("mode", ["bar_close", "interval", "on_change"])
@pytest.mark.parametrize("live", [False, True])
def test_partial_close_keeps_entry_fee_on_every_lane(tmp_path, mode, live):
    s, _v, _ = h._build(
        tmp_path, f"t8_fee_{mode}_{int(live)}", entry_order="market",
        direction="LONG", live=live, mode=mode,
    )
    s._native_bracket_exits = False
    s._native_submitted_client_ids.update({"CID-ENTRY", "CID-EXIT"})
    trade = {
        "id": 1, "strategy_name": "t8", "entry_time": 1,
        "entry_price": 50_000.0, "entry_quantity": 0.1,
        "opening_quantity": 0.1, "entry_fee": 0.05,
        "entry_side": OrderSide.BUY, "position_id": "POS-1",
        "entry_client_order_id": "CID-ENTRY",
        "remaining_quantity": 0.1, "status": "OPEN", "source": "test",
        "exit_fill_quantity": 0.05, "exit_fill_price": 50_100.0,
        "exit_client_order_id": "CID-EXIT",
        "_partial_pnl_baseline": 0.0,
    }
    s._native_open_trade = trade
    s._native_ledger.record_trade(trade)
    s._current_position = SimpleNamespace(
        direction="LONG", remaining_pct=100.0, tp1_hit=False,
        current_sl=49_000.0, tp1_price=51_000.0, tp2_price=52_000.0,
        exit_config=SimpleNamespace(tp1_close_pct=50.0),
    )
    s._pending_native_exit_reason = "take_profit_1"
    s._pending_native_exit = {
        "intended_price": 50_100.0, "exit_price": 50_100.0,
        "intended_time": 2, "close_pct": 50.0,
    }
    event = SimpleNamespace(
        ts_event=3_000_000_000, position_id="POS-1",
        signed_qty=0.05, quantity=0.05, last_qty=0.05, last_px=50_100.0,
        price=50_100.0, avg_px_close=50_100.0, realized_pnl=5.0,
    )
    s.on_position_changed(event)
    closed = [r for r in s.native_trade_history if r.get("status") == "CLOSED"]
    assert closed
    # The entry fee carried by the remainder leg is booked on this partial leg,
    # not silently dropped, in every evaluation lane.
    assert float(closed[-1]["entry_fee"]) == pytest.approx(0.05, abs=1e-9)
