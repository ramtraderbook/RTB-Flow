"""Second verifier round: S6/S12 regressions of T5i (target: backend_nautilus/tests/)."""
import pytest

from backend_nautilus.tests._t5k_fault_guard import (  # noqa: F401
    _t5k_no_swallowed_protection_faults,
)

from backend_nautilus.signals.exit_manager import ExitSignal
from backend_nautilus.tests import test_intrabar_partial_entries as h

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


def _build(tmp_path, direction, entry_order="market"):
    s, v, _ = h._build(tmp_path, "t5j", entry_order=entry_order, direction=direction,
                       live=True, tp1_close_pct=50.0)
    v.enforce_reduce_only = True
    return s, v, h._place_entry(s, v, entry_order=entry_order)


def _pending_stop(v):
    return [o for o in v.active_stops() if not o._accepted]


@DIRS
def test_replacement_accepted_while_executing_stop_covers_all(tmp_path, direction):  # R1
    s, v, entry = _build(tmp_path, direction)
    v.fill_order(entry, 0.1, 50_000.0, 1500)
    v.accept_all(1500)
    old = v.active_stops()[0]
    tp1 = v.tagged("RTB-LEG:take_profit_1")[0]
    v.fill_order(tp1, 0.01, float(tp1.price), 1600)
    v.fill_order(old, 0.02, float(old.trigger_price), 1610)
    v.accept(_pending_stop(v)[0], 1620)  # TypeError -> live process os._exit(1)
    assert not old.is_closed


@DIRS
def test_rejected_closes_beyond_the_stop_keep_their_spacing(tmp_path, direction):  # R2
    s, v, entry = _build(tmp_path, direction)
    v.fill_order(entry, 0.1, 50_000.0, 1500)
    v.accept_all(1500)
    beyond = 49_600.0 if direction == "LONG" else 50_400.0
    s._submit_native_exit(ExitSignal("max_hold_time", 50_000.0), 50_000.0, h._BASE_MS + 1600)
    s._last_trade_price, s._last_trade_ts_ns = beyond, (h._BASE_MS + 1600) * 1_000_000
    for i in range(200):  # one second of venue round trips of 5 ms
        ts = 1605 + i * 5
        for o in [o for o in v.close_orders if not o.is_closed]:
            v.reject_order(o, ts, '{"code":-1008}')
        for o in _pending_stop(v):
            v.reject_order(o, ts, '{"code":-2021,"msg":"Order would immediately trigger."}')
    assert len(v.close_orders) <= 3


@DIRS
def test_routine_cancel_ack_never_duplicates_stop_or_targets(tmp_path, direction):  # R3
    s, v, entry = _build(tmp_path, direction, "limit_ioc")
    v.fill_order(entry, 0.1, 50_000.0, 1500)
    v.accept_all(1500)
    tp1 = v.tagged("RTB-LEG:take_profit_1")[0]
    v.auto_cancel_ack = False
    v.fill_order(tp1, 0.02, float(tp1.price), 1600)   # first shrink: cancel requested
    v.accept(_pending_stop(v)[0], 1610)
    old = v.pending_cancels[0]
    v.fill_order(tp1, 0.02, float(tp1.price), 1620)   # second shrink in flight
    growth = _pending_stop(v)[0]
    v.ack_cancel(old, 1630)                           # our own cancel is confirmed
    v.accept(growth, 1640)
    for t in range(1700, 4000, 100):
        s.on_trade_tick(h._trade_tick(t, 50_000.0))
        v.accept_all(t)
    targets = sum(float(o.leaves_qty) for o in v.active_tps() if not o.is_pending_cancel)
    assert targets <= abs(v.net) + 1e-9, v.lifecycle


@DIRS
def test_restored_stop_lost_while_close_retry_waits_is_replaced(tmp_path, direction):  # R4
    s, v, entry = _build(tmp_path, direction)
    v.fill_order(entry, 0.1, 50_000.0, 1500)
    v.accept_all(1500)
    s._submit_native_exit(ExitSignal("max_hold_time", 50_000.0), 50_000.0, h._BASE_MS + 1600)
    t = 1600
    for wait in (1000, 2000, 4000, 8000):
        v.reject_order([o for o in v.close_orders if not o.is_closed][-1], t + 10, "overloaded")
        v.accept_all(t + 20)
        t += wait + 20
        s.on_trade_tick(h._trade_tick(t, 50_000.0))
    v.reject_order([o for o in v.close_orders if not o.is_closed][-1], t + 10, "overloaded")
    v.accept_all(t + 20)
    v.expire_order([o for o in v.active_stops() if o._accepted][-1], t + 30)
    for i in range(1, 31):                        # 3 s, next close retry is 16 s away
        s.on_trade_tick(h._trade_tick(t + 30 + i * 100, 50_000.0))
        v.accept_all(t + 30 + i * 100)
    covered = sum(float(o.leaves_qty) for o in v.active_stops() if o._accepted)
    closing = [o for o in v.close_orders if not o.is_closed]
    assert closing or covered + 1e-9 >= abs(v.net), v.lifecycle[-8:]
