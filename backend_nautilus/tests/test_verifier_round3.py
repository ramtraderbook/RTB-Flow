"""Third verifier round (target: backend_nautilus/tests/). S6, S12 and the callback guard."""
import pytest

from backend_nautilus.signals.exit_manager import ExitSignal
from backend_nautilus.tests import test_intrabar_partial_entries as h
from backend_nautilus.tests._t5k_fault_guard import (  # noqa: F401
    _t5k_no_swallowed_protection_faults,
)

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


def _open(tmp_path, direction, qty=0.1):
    s, v, _ = h._build(tmp_path, "round3", entry_order="limit_ioc", direction=direction,
                       live=True, tp1_close_pct=50.0)
    v.enforce_reduce_only = True
    e = h._place_entry(s, v, entry_order="limit_ioc")
    v.fill_order(e, qty, 50_000.0, 1500)
    v.accept_all(1500)
    return s, v, e


def _ticks(s, v, start, end, price=50_000.0, step=100):
    for t in range(start, end, step):
        s.on_trade_tick(h._trade_tick(t, price))
        s.on_quote_tick(h._quote(t + 5, price))
        v.accept_all(t)


def _protected(v):
    stops = sum(float(o.leaves_qty) for o in v.active_stops() if o._accepted)
    return stops + 1e-9 >= abs(v.net) or any(not o.is_closed for o in v.close_orders)


@pytest.mark.allows_protection_fault
@DIRS
def test_one_fault_on_a_rejected_close_never_ends_protection(tmp_path, direction):  # V1
    s, v, _ = _open(tmp_path, direction)
    owner = s._protection_owner()
    original, calls = owner.on_close_terminal, []

    def once(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            raise KeyError("one transient fault")
        return original(*a, **k)

    owner.on_close_terminal = once
    s._submit_native_exit(ExitSignal("max_hold_time", 50_000.0), 50_000.0, h._BASE_MS + 1600)
    v.reject_order(v.close_orders[-1], 1610, "overloaded")
    _ticks(s, v, 1700, 62_000, step=500)
    assert _protected(v), (owner.close_in_flight, v.lifecycle[-4:])


@pytest.mark.allows_protection_fault
@pytest.mark.parametrize("method", ["_service_corrective", "_last_price_fallback"])
def test_guard_covers_every_owner_call_of_a_trade_tick(tmp_path, method):  # V2
    s, _v, _ = _open(tmp_path, "LONG")

    def boom(*_a, **_k):
        raise KeyError("injected")

    setattr(s._protection_owner(), method, boom)
    s.on_trade_tick(h._trade_tick(1700, 50_000.0))


@pytest.mark.allows_protection_fault
def test_fault_of_a_later_position_is_logged_again(tmp_path, caplog):  # V3
    s, _v, _ = _open(tmp_path, "LONG")
    owner = s._protection_owner()
    owner.record_fault("first", ValueError("a"))
    owner.reset()  # position closed
    caplog.clear()
    owner.record_fault("second", ValueError("b"))
    assert any("handler failed" in r.getMessage() for r in caplog.records)


@DIRS
def test_stop_returns_when_price_is_safe_while_a_close_waits(tmp_path, direction):  # V4
    s, v, _ = _open(tmp_path, direction)
    beyond = 49_600.0 if direction == "LONG" else 50_400.0
    s._submit_native_exit(ExitSignal("max_hold_time", 50_000.0), 50_000.0, h._BASE_MS + 1600)
    for t in range(1700, 9_700, 20):  # 8 s beyond the stop, closes and stops refused
        s.on_trade_tick(h._trade_tick(t, beyond))
        for o in [o for o in v.close_orders if not o.is_closed]:
            v.reject_order(o, t, '{"code":-1008}')
        for o in [o for o in v.active_stops() if not o._accepted]:
            v.reject_order(o, t, '{"code":-2021}')
    _ticks(s, v, 9_700, 11_800)  # price back, stops would be accepted
    assert _protected(v), v.lifecycle[-4:]
