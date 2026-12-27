"""T20 (S6/S20/S21): shutdown keeps the stop until the close fills, entries in
flight are protected, foreign orders stay out of the result and an unexplained
check marks the result incomplete instead of writing a guess."""
from __future__ import annotations

import logging
import math
import time

import pytest

import scripts.run_live_nautilus as runner
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R8
from backend_nautilus.tests._t9_live_venue_double import B

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


def _silence(v, ms, dt=50):
    end = v.t + ms
    while v.t < end:
        v.run_to(v.t + dt)
        v.pump()


def _cash(v):
    return sum(
        (1 if o["S"] == "SELL" else -1) * q * px - q * px * .0005
        for _, _, o, q, px in v.trades
    )


def _booked(s):
    return sum(float(r.get("realized_pnl") or 0) for r in s.native_trade_history)


def _hand_order(v, side, qty, cid="web_abc123"):
    o = dict(c=cid, S=side, k="MARKET", q=qty, r=False, p=None, f="GTC",
             z=0.0, oid=next(v.oid), live=True)
    v.o[cid] = o
    v.otu(o, "NEW", "NEW")
    v.at(5, lambda: v.fill(o, qty))
    return o


class _Log:
    def __init__(self):
        self.critical_messages = []
        self.info_messages = []
        self.warning_messages = []

    def critical(self, msg, *a):
        self.critical_messages.append(msg % a if a else str(msg))

    def info(self, msg, *a):
        self.info_messages.append(msg % a if a else str(msg))

    def warning(self, msg, *a):
        self.warning_messages.append(msg % a if a else str(msg))


@DIRS
@pytest.mark.parametrize("case", ["closes", "reduces", "adds"])
def test_foreign_order_result_is_the_venue_result(tmp_path, direction, case, caplog):
    caplog.set_level(logging.CRITICAL, logger="signals.yaml_signal_strategy")
    s, v = R8._open(tmp_path, direction, 16_500)
    buy, sell = ("BUY", "SELL") if v.sign > 0 else ("SELL", "BUY")
    v.px = 50_000.0 + v.sign * 40.0
    _hand_order(v, buy if case == "adds" else sell, .1 if case == "closes" else .04)
    R8._run(s, v, v.t + 15_000, v.px)
    if case != "closes":
        s._submit_native_exit(D.ExitSignal("max_hold_time", v.px), v.px, B + v.t)
        R8._run(s, v, v.t + 15_000, v.px)
    assert v.pos == 0 and s._current_position is None
    assert _booked(s) == pytest.approx(_cash(v), abs=.01)
    assert s._native_current_equity == pytest.approx(100_000.0 + _cash(v), abs=.01)
    msg = " ".join(r.getMessage() for r in caplog.records if "differs from booked" in r.getMessage())
    assert msg == ""


@DIRS
def test_foreign_position_while_flat_never_adds_its_notional(tmp_path, direction):
    s, v = R8._make(tmp_path, direction, cool=.5)
    R8._run(s, v, v.t + 1_000)
    _hand_order(v, "BUY", .02, "web_a")
    R8._run(s, v, v.t + 3_000)
    v.px = 50_100.0
    _hand_order(v, "SELL", .02, "web_b")
    R8._run(s, v, v.t + 5_000)
    D.enter(s, v, v.t + 10)
    R8._run(s, v, v.t + 3_000)
    s._submit_native_exit(D.ExitSignal("max_hold_time", v.px), v.px, B + v.t)
    R8._run(s, v, v.t + 20_000)
    own_trades = [t for t in v.trades if not t[2]["c"].startswith("web")]
    own_cash = sum(
        (1 if o["S"] == "SELL" else -1) * q * px - q * px * .0005
        for _, _, o, q, px in own_trades
    )
    assert _booked(s) == pytest.approx(own_cash, abs=.01)
    assert s._native_current_equity == pytest.approx(100_000.0 + own_cash, abs=.01)


@DIRS
def test_lost_foreign_close_marks_incomplete_without_a_guess(tmp_path, direction, caplog, monkeypatch):
    caplog.set_level(logging.CRITICAL, logger="signals.yaml_signal_strategy")
    from backend_nautilus.live.mass_status import PeriodicMassStatusReconciler
    monkeypatch.setattr(
        PeriodicMassStatusReconciler, "_record_repair_commission",
        lambda *a, **k: None,
    )
    s, v = R8._open(tmp_path, direction, 16_500)
    v.px = 50_000.0 + v.sign * 40.0
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy
    monkeypatch.setattr(
        YAMLSignalStrategy, "record_live_venue_trades", lambda *a, **k: None,
    )
    o = dict(c="web_lost", S="SELL" if v.sign > 0 else "BUY", k="MARKET",
             q=.1, r=False, p=None, f="GTC", z=0.0, oid=next(v.oid), live=True)
    v.o["web_lost"] = o
    v.drop = lambda m: True
    v.otu(o, "NEW", "NEW")
    v.at(5, lambda: v.fill(o, .1))
    v.at(20, lambda: setattr(v, "drop", None))
    R8._run(s, v, v.t + 60_000)
    assert s._native_result_incomplete_reason
    msg = " ".join(r.getMessage() for r in caplog.records if "differs from booked" in r.getMessage())
    assert msg == ""


@DIRS
def test_restored_capital_is_the_session_start_not_a_false_correction(tmp_path, direction, caplog):
    caplog.set_level(logging.CRITICAL, logger="signals.yaml_signal_strategy")
    s, v = R8._make(tmp_path, direction)
    s._native_current_equity = 99_000.0
    D.enter(s, v)
    R8._run(s, v, 3_000)
    v.px = 50_000.0 - v.sign * 20.0
    s._submit_native_exit(D.ExitSignal("max_hold_time", v.px), v.px, B + v.t)
    R8._run(s, v, 20_000, v.px)
    assert s._native_current_equity == pytest.approx(99_000.0 + _cash(v), abs=.02)
    msgs = [r.getMessage() for r in caplog.records if "does not follow" in r.getMessage()]
    assert msgs == []


@DIRS
def test_refused_close_keeps_stop_retries_and_names_quantity_and_command(tmp_path, direction):
    s, v = R8._open(tmp_path, direction, 16_500)
    v.fail["close"] = lambda c: D.err(-1008, "x")
    t0 = v.t
    s.stop()
    v.pump()
    _silence(v, 10_000)
    assert v.pos and v.stops() + 1e-9 >= abs(v.pos)
    closes = [t for t, k, c in v.reqt if k == "close" and t >= t0]
    assert len(closes) >= 2
    log = _Log()
    reason = runner._wait_for_shutdown_close_booking(s, log, wait_s=0.05)
    assert reason and "remaining_quantity=0.100" in reason
    assert "flatten" in reason and "POST /api/nautilus/live/flatten" in reason
    assert any("flatten" in m and "0.100" in m for m in log.critical_messages)


@DIRS
def test_partial_close_keeps_stop_on_the_remaining_quantity(tmp_path, direction):
    s, v = R8._make(tmp_path, direction, close=[(3, .04)])
    D.enter(s, v)
    R8._run(s, v, 16_500)
    v.fills = lambda o, plan, fin: (
        v.at(3, lambda: v.fill(o, .04)) if o["r"] else D.Venue.fills(v, o, plan, fin)
    )
    s.stop()
    v.pump()
    _silence(v, 10_000)
    assert abs(v.pos) == pytest.approx(.06, abs=1e-9)
    assert v.stops() + 1e-9 >= abs(v.pos)
    log = _Log()
    reason = runner._wait_for_shutdown_close_booking(s, log, wait_s=0.05)
    assert reason and "remaining_quantity=0.060" in reason
    assert "flatten" in reason


@DIRS
def test_unanswered_close_keeps_stop_until_the_bound(tmp_path, direction):
    s, v = R8._make(tmp_path, direction, close=[(12_000, .1)])
    D.enter(s, v)
    R8._run(s, v, 16_500)
    s.stop()
    v.pump()
    _silence(v, 10_000)
    assert abs(v.pos) == pytest.approx(.1, abs=1e-9)
    assert v.stops() + 1e-9 >= abs(v.pos)
    log = _Log()
    reason = runner._wait_for_shutdown_close_booking(s, log, wait_s=0.05)
    assert reason and "remaining_quantity=0.100" in reason and "flatten" in reason


@DIRS
@pytest.mark.parametrize(
    "outcome", ["filled", "close_refused", "close_partial", "stop_refused", "stop_lost"],
)
def test_entry_in_flight_is_protected_after_stop_never_flat(tmp_path, direction, outcome):
    s, v = R8._make(tmp_path, direction, entry=[(5, .1)])
    D.tick(s, v, 1_000, 50_000.0)
    s._bridge._adapter.set("ohlcv_close", 50_001.0)
    s._bridge._adapter.set("ohlcv_close", 50_003.0)
    D.tick(s, v, 1_010, 50_000.0)
    if outcome == "close_refused":
        v.fail["close"] = lambda c: D.err(-1008, "x")
    elif outcome == "close_partial":
        v.fills = lambda o, plan, fin: (
            v.at(3, lambda: v.fill(o, .04)) if o["r"] else D.Venue.fills(v, o, plan, fin)
        )
    elif outcome == "stop_refused":
        v.fail["stop"] = lambda c: D.err(-1008, "x")
    elif outcome == "stop_lost":
        v.fail["stop:after"] = lambda c: TimeoutError("lost")
        v.drop = lambda m: m.get("e") == "ALGO_UPDATE"

        async def silent(*a, **k):
            raise TimeoutError("lost")

        v.query_algo_order = silent
        v.query_open_algo_orders = silent
    stop_at_venue_at_close = []
    call = v.call

    def spy(kind, c, f):
        if kind == "close":
            stop_at_venue_at_close.append((v.t, v.stops(), abs(v.pos)))
        return call(kind, c, f)

    v.call = spy
    t0 = v.t
    s.stop()
    v.pump()
    _silence(v, 8_000 if outcome in ("close_refused", "close_partial") else 4_000)
    assert stop_at_venue_at_close, v.reqt
    first_close = stop_at_venue_at_close[0]
    if outcome in ("filled", "close_refused", "close_partial"):
        # The stop is at the venue before the first close leaves, and the close
        # does not wait for a timer once the stop is accepted.
        assert first_close[1] + 1e-9 >= first_close[2] > 0, stop_at_venue_at_close
        assert first_close[0] - t0 <= 1_000, stop_at_venue_at_close
    elif outcome == "stop_refused":
        assert first_close[0] - t0 <= 1_000, stop_at_venue_at_close
    else:
        stop_t = next(t for t, k, c in v.reqt if k == "stop")
        assert 1_400 <= first_close[0] - stop_t <= 2_000, (stop_t, first_close)
    log = _Log()
    reason = runner._wait_for_shutdown_close_booking(s, log, wait_s=0.05)
    if outcome in ("close_refused", "close_partial"):
        left = .1 if outcome == "close_refused" else .06
        assert abs(v.pos) == pytest.approx(left, abs=1e-9)
        assert v.stops() + 1e-9 >= abs(v.pos)
        assert reason and f"remaining_quantity={left:.3f}" in reason
        assert "protective_stop_kept=true" in reason
        assert any("protective stop kept" in m for m in log.critical_messages)
    else:
        assert abs(v.pos) <= 1e-9, v.reqt
        assert not [o for o in v.o.values() if o["live"]], v.reqt
        assert reason is None, (reason, v.reqt)
        assert _booked(s) == pytest.approx(_cash(v), abs=.02)
        assert s._native_current_equity == pytest.approx(100_000.0 + _cash(v), abs=.05)


def test_second_ctrl_c_skips_the_bounded_wait_without_a_second_stop(monkeypatch):
    calls = []
    node = type("N", (), {
        "stop": staticmethod(lambda: None),
        "kernel": type("K", (), {
            "loop": type("L", (), {
                "call_soon_threadsafe": staticmethod(lambda fn: calls.append(fn)),
            })(),
        })(),
    })()
    requested = __import__("threading").Event()
    log = _Log()
    handler = runner._build_signal_handler(node, requested, log)
    runner._SHUTDOWN_FORCE.clear()
    handler(2, None)
    assert len(calls) == 1
    handler(2, None)
    assert len(calls) == 1  # never a second node.stop()
    assert runner._SHUTDOWN_FORCE.is_set()

    class _Stub:
        _sim = None
        _current_position = object()
        _pending_native_exit = {"reason": "end_of_data_force_close"}

        def _shutdown_close_needs_booking(self):
            return True

        def reconcile_shutdown_close_from_cache(self):
            return False

    t0 = time.monotonic()
    reason = runner._wait_for_shutdown_close_booking(_Stub(), _Log(), wait_s=3.0)
    assert time.monotonic() - t0 < 0.5
    assert reason and "flatten" in reason
    runner._SHUTDOWN_FORCE.clear()


@DIRS
def test_stop_replacement_after_close_is_cancelled_at_once(tmp_path, direction):
    """B5: a stop replacement sent just before the position closes is
    reduce-only and cancelled as soon as it is accepted, not ~1.6 s later."""
    s, v = R8._open(tmp_path, direction, 16_500)
    t0 = v.t
    v.price(50_000.0 + v.sign * 510.0)  # TP1 partial -> stop resize replacement
    v.pump()
    v.price(50_000.0 + v.sign * 800.0)  # TP2 -> position closed
    v.pump()
    for _ in range(10):
        v.run_to(v.t + 50)
        v.pump()
    assert v.pos == 0
    stops = [t for t, k, c in v.reqt if t >= t0 and k == "stop"]
    cancels = [t for t, k, c in v.reqt if t >= t0 and k == "cancel_stop"]
    assert stops, v.reqt
    assert cancels, v.reqt
    assert max(cancels) - min(stops) <= 150, (stops, cancels, v.reqt)
    assert not [o for o in v.o.values() if o.get("algo") and o["live"]]
    assert not D.problems(s, v), D.problems(s, v)
