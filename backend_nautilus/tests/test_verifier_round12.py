"""Round 12 of the independent verifier: lost reports while the trailing moves (S6, S23, S24)."""
from __future__ import annotations

import pytest

from backend_nautilus.tests import _t9_live_venue_double as D


def _session(tmp_path, direction, *, trailing: bool, **venue):
    s, v = D.make(tmp_path, direction, cool=10**7, **venue)
    s._live_mass_status_reconciler._exposure_interval_ms = 5_000.0
    for strategy in s._strategies.values():
        cfg = strategy.exit_config
        cfg.trailing_enabled = trailing
        cfg.trailing_type = "percentage"
        cfg.trailing_pct = 0.1
        cfg.trailing_activation_rr = 0.1
        cfg.max_hold_seconds = 0
    return s, v, (1 if direction == "LONG" else -1)


def _covered(v) -> bool:
    if abs(v.pos) <= 1e-9:
        return True
    side = "SELL" if v.pos > 0 else "BUY"
    stops = sum(
        o["q"] - o["z"] for o in v.o.values()
        if o.get("algo") and o["live"] and o["S"] == side
    )
    return stops + v.closes() + 1e-9 >= abs(v.pos)


def _hand_order(v, side, qty, *, lost):
    o = dict(c="web_1", S=side, k="MARKET", q=qty, r=False, p=None, f="GTC",
             z=0.0, oid=next(v.oid), live=True)
    v.o["web_1"] = o
    if lost:
        v.drop = lambda m: m["o"].get("c") == "web_1"
    v.otu(o, "NEW", "NEW")
    v.at(5, lambda: v.fill(o, qty))


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_hand_add_with_lost_report_is_not_left_when_the_bot_closes_first(tmp_path, direction):
    """S24: the venue was never flat, so the rest is still the intervened episode."""
    s, v, sg = _session(tmp_path, direction, trailing=False)
    D.enter(s, v)
    D.run(s, v, 1_010, 14_000, 50_000.0, 50)
    _hand_order(v, "BUY" if sg > 0 else "SELL", 0.02, lost=True)
    D.run(s, v, v.t, v.t + 2_000, 50_000.0, 50)
    s._submit_native_exit(D.ExitSignal("max_hold_time", v.px), v.px, D.B + v.t)
    v.pump()
    D.run(s, v, v.t, v.t + 1_000, 50_000.0, 50)
    assert v.pos == pytest.approx(sg * 0.02)
    D.run(s, v, v.t, v.t + 40_000, 50_000.0, 50)
    assert _covered(v), (v.pos, v.stops(), s.live_episode_status())
    assert abs(v.pos) <= 1e-9
    assert any(r.get("intervened") for r in s.native_trade_history)
    assert s.live_episode_status()["incomplete"] is None


def test_hand_position_opened_while_flat_is_still_left_alone(tmp_path):
    s, v, _ = _session(tmp_path, "LONG", trailing=False)
    D.enter(s, v)
    D.run(s, v, 1_010, 6_000, 50_000.0, 50)
    s._submit_native_exit(D.ExitSignal("max_hold_time", v.px), v.px, D.B + v.t)
    v.pump()
    D.run(s, v, v.t, v.t + 2_000, 50_000.0, 50)
    assert abs(v.pos) <= 1e-9
    _hand_order(v, "BUY", 0.02, lost=True)
    D.run(s, v, v.t, v.t + 70_000, 50_000.0, 50)
    assert v.pos == pytest.approx(0.02)
    assert s.live_episode_status()["foreign_position"]


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_lost_entry_slice_is_repaired_while_the_trailing_moves(tmp_path, direction):
    """S6/S23: a move every second must not hide a position difference."""
    s, v, sg = _session(
        tmp_path, direction, trailing=True, entry=[(5, 0.05), (60, 0.03)],
    )
    seen = [0]

    def drop(m):
        o = m["o"]
        if m["e"] != "ORDER_TRADE_UPDATE" or o["x"] != "TRADE" or o["R"]:
            return False
        seen[0] += 1
        return seen[0] == 2

    v.drop = drop
    D.enter(s, v)
    uncovered = longest = 0
    end = 45_000
    while v.t < end:
        D.tick(s, v, v.t + 50, round(50_000.0 + sg * 9.0 * v.t / 1000.0, 1))
        uncovered = 0 if _covered(v) else uncovered + 50
        longest = max(longest, uncovered)
    assert abs(float(v.pf.net_position(v.inst.id)) - v.pos) <= 1e-9
    assert longest <= 10_000, longest
    # The trailing goes on after the repair, on the whole quantity.
    assert _covered(v)
    assert sum(1 for t, kind, _c in v.reqt if kind == "stop" and t > 20_000) >= 10


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_late_entry_slice_does_not_close_a_trailed_position(tmp_path, direction):
    """The price of an old slice is not the market: the raised stop was not passed."""
    s, v, sg = _session(
        tmp_path, direction, trailing=True, entry=[(5, 0.05), (60, 0.05)],
    )
    seen = [0]

    def drop(m):
        o = m["o"]
        if m["e"] != "ORDER_TRADE_UPDATE" or o["x"] != "TRADE" or o["R"]:
            return False
        seen[0] += 1
        return seen[0] == 2

    v.drop = drop
    D.enter(s, v)
    while v.t < 30_000:
        D.tick(s, v, v.t + 50, round(50_000.0 + sg * 9.0 * v.t / 1000.0, 1))
    assert v.req["close"] == 0, v.reqt
    assert v.pos == pytest.approx(sg * 0.1)
    assert _covered(v)


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_rest_of_a_half_executed_stop_waits_one_second_not_two(tmp_path, direction):
    """The second starts when the stop ended at the venue, not when its report came."""
    s, v, sg = _session(tmp_path, direction, trailing=False)
    D.enter(s, v)
    D.run(s, v, 1_010, 16_500, 50_000.0, 50)
    v.stop_plan = lambda q: [(4, 0.03)]
    v.price(50_000.0 - sg * 260.0)
    start = v.t
    v.run_to(v.t + 20)
    v.pump()
    while _covered(v) is False and v.t < start + 5_000:
        D.tick(s, v, v.t + 50, 50_000.0)
        if v.t < start + 1_000:
            s._run_live_intrabar_silence_timer(int((D.B + v.t) * 1_000_000))
    assert v.t - start <= 1_300, v.reqt


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_crossed_level_keeps_the_stop_while_its_close_is_refused(tmp_path, direction):
    """S23: the close of a crossed level never leaves the position without a stop."""
    s, v, sg = _session(tmp_path, direction, trailing=True)
    D.enter(s, v)
    D.run(s, v, 1_010, 2_000, 50_000.0, 50)
    old = next(o for o in v.o.values() if o.get("algo") and o["live"])
    v.fail["stop"] = lambda c: D.err(-1008, "x")
    v.fail["close"] = lambda c: D.err(-1008, "x") if v.t < 9_000 else None
    D.run(s, v, 2_000, 5_000, lambda t: 50_000.0 + sg * (t - 2_000) / 10.0, 50)
    while v.t < 8_500:
        D.tick(s, v, v.t + 50, 50_000.0 + sg * 200.0)
        assert old["live"], (v.t, v.reqt)
    assert v.req["close"] >= 1
    D.run(s, v, v.t, 20_000, 50_000.0 + sg * 200.0, 50)
    assert abs(v.pos) <= 1e-9
    assert s.native_trade_history[-1]["exit_reason"] == "trailing_stop"


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_trailing_stop_refused_as_already_crossed_closes_as_trailing(tmp_path, direction):
    s, v, sg = _session(tmp_path, direction, trailing=True)
    D.enter(s, v)
    D.run(s, v, 1_010, 2_000, 50_000.0, 50)
    old = next(o for o in v.o.values() if o.get("algo") and o["live"])
    v.fail["stop"] = lambda c: D.err(-2021, "Order would immediately trigger.")
    v.fail["close"] = lambda c: D.err(-1008, "x") if v.req["close"] < 2 else None
    D.run(s, v, 2_000, 4_000, lambda t: 50_000.0 + sg * (t - 2_000) / 10.0, 50)
    assert v.req["close"] >= 1, v.reqt
    assert abs(v.pos) <= 1e-9 or old["live"]
    D.run(s, v, v.t, 14_000, 50_200.0 if sg > 0 else 49_800.0, 50)
    assert abs(v.pos) <= 1e-9
    assert s.native_trade_history[-1]["exit_reason"] == "trailing_stop"
