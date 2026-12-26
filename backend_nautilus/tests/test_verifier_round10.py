"""Tenth verifier round (target: backend_nautilus/tests/). S6, S20, S21: the silence timer of a real node
fires on another thread, the machine clock may step, late data must not starve the targets, and the ledger
check must not "correct" a position that an order from outside took part in."""
import threading

import pytest

import scripts.run_live_nautilus as runner
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R8
from backend_nautilus.tests._t9_live_venue_double import B

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


def _silence(v, ms, dt=50):
    end, gap, worst = v.t + ms, 0, 0
    while v.t < end:
        v.run_to(v.t + dt)
        v.pump()
        gap = gap + dt if v.stops() + v.closes() + 1e-9 < abs(v.pos) else 0
        worst = max(worst, gap)
    return worst


def _cash(v):
    return sum(
        (1 if o["S"] == "SELL" else -1) * q * px - q * px * .0005
        for _, _, o, q, px in v.trades
    )


def _booked(s):
    return sum(float(r.get("realized_pnl") or 0) for r in s.native_trade_history)


def _hand_order(v, side, qty):
    """An order of the account that is not of the bot (web page or the flatten command)."""
    o = dict(c="web_1", S=side, k="MARKET", q=qty, r=False, p=None, f="GTC", z=0.0,
             oid=next(v.oid), live=True)
    v.o[o["c"]] = o
    v.otu(o, "NEW", "NEW")
    v.at(5, lambda: v.fill(o, qty))


def test_timer_callback_of_another_thread_only_wakes_the_loop(tmp_path):  # S6, S20
    # A real LiveClock calls back on its own threads; TestClock hides it.
    s, v = R8._open(tmp_path, "LONG", 16_500)
    bodies = []
    body = s._run_live_intrabar_silence_timer
    s._run_live_intrabar_silence_timer = lambda ts: (
        bodies.append(threading.get_ident()), body(ts))
    stop = next(o for o in v.o.values() if o.get("algo") and o["live"])
    stop["live"] = False
    v.algo(stop, "CANCELED")
    v.run_to(v.t + 1_100)
    v.pump()
    asked, bodies[:] = v.req["stop"], []
    for _ in range(3):
        th = threading.Thread(target=s._on_live_intrabar_silence_timer, args=(None,))
        th.start()
        th.join()
    assert not bodies and v.req["stop"] == asked, "protection ran outside the event loop"
    v.pump()
    assert bodies == [threading.get_ident()], "three wake-ups are one run, on the loop"


@DIRS
@pytest.mark.parametrize("step", [60_000, -60_000])
@pytest.mark.parametrize("quiet", [True, False])
def test_a_step_of_the_machine_clock_does_not_stop_the_retries(tmp_path, direction, step, quiet):  # S6
    s, v = R8._open(tmp_path, direction, 16_500)
    body = s._run_live_intrabar_silence_timer
    until = 36_500 if step > 0 else 10**9
    s._run_live_intrabar_silence_timer = lambda ts: body(
        ts + (step * 1_000_000 if v.t < until else 0))
    go = (lambda ms: _silence(v, ms)) if quiet else (
        lambda ms: (setattr(v, "mx", 0), R8._run(s, v, v.t + ms), v.mx)[-1])
    go(25_000)
    t0 = v.t
    stop = next(o for o in v.o.values() if o.get("algo") and o["live"])
    stop["live"] = False
    v.algo(stop, "CANCELED")
    assert go(20_000) <= 3_000, [x for x in v.reqt if x[0] >= t0]
    assert v.stops() == pytest.approx(abs(v.pos)) and not D.problems(s, v)


@DIRS
@pytest.mark.parametrize("late_ms", [150, 300, 700])
def test_second_target_is_placed_when_data_are_always_late(tmp_path, direction, late_ms):  # S6, S21
    s, v = R8._make(tmp_path, direction)
    s._bridge._adapter.set("ohlcv_close", 50_001.0)
    for t in range(1_000, 8_000, 50):
        v.run_to(t)
        s.on_trade_tick(D.H._trade_tick(t - late_ms, 50_000.0))
        s.on_quote_tick(D.H._quote(t - late_ms, 50_000.0))
        v.pump()
    assert sum(o["q"] for o in R8._targets(v)) == pytest.approx(abs(v.pos)) and v.pos


@DIRS
@pytest.mark.parametrize("case", ["closes", "reduces", "adds"])
def test_an_intervened_episode_result_is_the_venue_result(tmp_path, direction, case):  # S24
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
    assert any(r.get("intervened") for r in s.native_trade_history)
    # The next position of the bot is still checked and booked on its own.
    for x in s._strategies.values():
        x.cooldown_seconds = 0
    s._last_signal_time.clear()
    s._bridge._adapter.set("ohlcv_close", 50_003.0)
    R8._run(s, v, v.t + 2_000)
    assert v.pos
    for x in s._strategies.values():
        x.cooldown_seconds = 10**7
    s._submit_native_exit(D.ExitSignal("max_hold_time", v.px), v.px, B + v.t)
    R8._run(s, v, v.t + 15_000)
    assert v.pos == 0
    assert _booked(s) == pytest.approx(_cash(v), abs=.01)
    assert s._native_current_equity == pytest.approx(100_000.0 + _cash(v), abs=.01)


def test_imputed_fees_stay_in_the_ledger(tmp_path):  # S20
    s, v = R8._make(tmp_path, "LONG")
    send = v.ws

    def without_fee(m, dt=1):
        if m["e"] == "ORDER_TRADE_UPDATE" and m["o"].get("N"):
            # missing commission: no amount and no asset (a real zero in a
            # currency is not imputed; S24/X3)
            m["o"]["n"] = None
            m["o"]["N"] = None
        send(m, dt)
    v.ws = without_fee
    D.enter(s, v)
    R8._run(s, v, 3_000)
    s._submit_native_exit(D.ExitSignal("max_hold_time", v.px), v.px, B + v.t)
    R8._run(s, v, 20_000)
    fees = sum(float(r["entry_fee"]) + float(r["exit_fee"]) for r in s.native_trade_history)
    assert fees > 1.0 and _booked(s) == pytest.approx(-fees, abs=.01)


@DIRS
def test_entry_that_fills_after_the_stop_is_not_reported_flat(tmp_path, direction):  # S6, S26
    s, v = R8._make(tmp_path / "closed", direction, entry=[(400, .1)])
    D.enter(s, v)
    s.stop()
    v.pump()
    assert runner._wait_for_shutdown_close_booking(s, None, wait_s=.05)  # unanswered
    assert _silence(v, 10_000) <= 500
    assert v.pos == 0 and not [o for o in v.o.values() if o["live"]]
    assert sum(q for _, _, o, q, _ in v.trades if not o["r"]) == pytest.approx(.1)
    assert runner._wait_for_shutdown_close_booking(s, None, wait_s=.05) is None
    assert sum(float(r["realized_pnl"]) for r in s.native_trade_history) == (
        pytest.approx(_cash(v), abs=.01)
    )
    # A refused close: the position stays with its stop and is said to be open.
    s, v = R8._make(tmp_path / "refused", direction, entry=[(400, .1)])
    v.fail["close"] = lambda c: D.err(-1008, "x")
    D.enter(s, v)
    s.stop()
    v.pump()
    _silence(v, 10_000)
    assert abs(v.pos) == pytest.approx(.1) and v.stops() + 1e-9 >= abs(v.pos)
    reason = runner._wait_for_shutdown_close_booking(s, None, wait_s=.05)
    assert reason and "remaining_quantity=0.100" in reason
    assert "protective_stop_kept=true" in reason


@DIRS
def test_an_exit_made_of_two_orders_is_right_as_it_is(tmp_path, direction, monkeypatch):  # S20
    from backend_nautilus.signals import yaml_signal_strategy as ys

    said = []
    monkeypatch.setattr(ys.logger, "critical", lambda m, *a, **k: said.append(m % a if a else m))
    s, v = R8._make(tmp_path, direction, close=[(3, .07)], cool=1)
    D.enter(s, v)
    R8._run(s, v, 3_000)
    for k in range(3):  # each close fills .07 and expires; the rest leaves with another order
        s._submit_native_exit(D.ExitSignal("max_hold_time", v.px), v.px, B + v.t)
        R8._run(s, v, v.t + 8_000)
        assert v.pos == 0 or k < 2
        s._last_signal_time.clear()
        s._bridge._adapter.set("ohlcv_close", 50_003.0 + k)
        R8._run(s, v, v.t + (2_000 if k < 2 else 50))
    rows = [r for r in s.native_trade_history if r.get("status") == "CLOSED"]
    assert len(rows) >= 3
    assert not [m for m in said if "differs from booked" in m], said[:2]


@DIRS
def test_equity_follows_the_closed_trades(tmp_path, direction):  # S20: the daily loss reads equity
    s, v = R8._open(tmp_path, direction, 16_500)
    s._native_current_equity += 10.0  # a loss that never reached equity
    v.px = 50_000.0 - v.sign * 20.0
    s._submit_native_exit(D.ExitSignal("max_hold_time", v.px), v.px, B + v.t)
    R8._run(s, v, v.t + 10_000, v.px)
    assert v.pos == 0
    assert s._native_current_equity == pytest.approx(100_000.0 + _cash(v), abs=.01)


@DIRS
@pytest.mark.parametrize("case", ["flat", "untracked", "close refused"])
def test_panic_button_is_not_an_error_and_always_closes(tmp_path, direction, case):  # S6
    if case == "flat":
        s, v = R8._make(tmp_path, direction)
        R8._run(s, v, 3_000)
    else:
        s, v = R8._open(tmp_path, direction, 16_500)
    asked = v.req["close"]
    if case == "untracked":
        s._current_position = None
    if case == "close refused":
        v.fail["close"] = lambda c: D.err(-1008, "x") if v.t < 17_000 else None
        runner._flatten_strategy_position(s, v.inst.id)
        R8._run(s, v, v.t + 300)
    runner._flatten_strategy_position(s, v.inst.id)  # must not raise
    v.run_to(v.t + 60)
    v.pump()
    assert v.req["close"] == asked + (0 if case == "flat" else 1)
    R8._run(s, v, v.t + 10_000)
    assert v.pos == 0 and not D.problems(s, v), D.problems(s, v)
