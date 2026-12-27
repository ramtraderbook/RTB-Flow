"""T24 (S24, S6): shutdown leaves a hand position alone, closes an intervened
episode whole with its stop alive, and a lost manual add is found by one venue
read plus its confirmation."""
from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import PropertyMock, patch

import pytest

import scripts.run_live_nautilus as runner
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R8
from backend_nautilus.tests._t9_live_venue_double import B

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])
CASES = pytest.mark.parametrize("case", ["add", "partial", "reverse"])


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


def _hand(v, side, qty, cid="web_hand", *, report=True):
    o = dict(c=cid, S=side, k="MARKET", q=qty, r=False, p=None, f="GTC",
             z=0.0, oid=next(v.oid), live=True)
    v.o[cid] = o
    if not report:
        v.drop = lambda m: True
    v.otu(o, "NEW", "NEW")
    v.at(5, lambda: v.fill(o, qty))
    if not report:
        v.at(20, lambda: setattr(v, "drop", None))
    return o


def _session(tmp_path, direction, *, trailing=False):
    s, v = R8._make(tmp_path, direction, cool=10**7)
    s._live_mass_status_reconciler._exposure_interval_ms = 5_000.0
    if trailing:
        for strategy in s._strategies.values():
            cfg = strategy.exit_config
            cfg.trailing_enabled = True
            cfg.trailing_type = "percentage"
            cfg.trailing_pct = 0.1
            cfg.trailing_activation_rr = 0.1
            cfg.max_hold_seconds = 0
    return s, v


# ── point 1: a hand position is left untouched at shutdown ────────────────

@DIRS
@pytest.mark.parametrize("lost", [False, True])
def test_shutdown_leaves_hand_position_and_its_orders_untouched(
    tmp_path, direction, lost, caplog,
):
    caplog.set_level(logging.WARNING, logger="signals.yaml_signal_strategy")
    s, v = _session(tmp_path, direction)
    D.enter(s, v)
    R8._run(s, v, 1_500)
    s._submit_native_exit(D.ExitSignal("max_hold_time", v.px), v.px, B + v.t)
    R8._run(s, v, v.t + 2_000)
    assert abs(v.pos) <= 1e-9 and s._current_position is None
    side = "BUY" if direction == "LONG" else "SELL"
    hand = _hand(v, side, 0.02, report=not lost)
    R8._run(s, v, v.t + (60_000 if lost else 500))
    assert v.pos == pytest.approx(0.02 if side == "BUY" else -0.02)
    asked = len(v.reqt)
    s.stop()
    v.pump()
    _silence(v, 3_000)
    # The venue position and every order stay exactly as they were.
    assert v.pos == pytest.approx(0.02 if side == "BUY" else -0.02)
    assert hand["live"] is False and hand["z"] == pytest.approx(0.02)
    assert v.stops() == 0 and v.closes() == 0
    bot_requests = [
        (t, kind) for t, kind, _c in v.reqt[asked:]
        if kind in ("close", "stop", "target", "cancel", "cancel_stop", "modify")
    ]
    assert bot_requests == [], bot_requests
    # One clear line with quantity and side.
    messages = [r.getMessage() for r in caplog.records]
    assert any(
        "shutdown" in m and "hand" in m.lower() and "0.02" in m and side in m
        for m in messages
    ), messages
    # Saved state is flat for the bot, with the foreign position named.
    foreign = getattr(s, "_shutdown_foreign_position", None)
    assert foreign is not None
    assert foreign["side"] == side
    assert foreign["qty"] == pytest.approx(0.02, abs=1e-9)
    state_file = tmp_path / "state.json"
    runner._save_state(
        str(state_file), "bd", s._native_current_equity, None,
        foreign_position=foreign,
    )
    state = runner._load_state(str(state_file), 100_000.0)
    assert state["position"] is None
    assert state["foreign_position"]["side"] == side
    assert state["foreign_position"]["qty"] == pytest.approx(0.02, abs=1e-9)
    s2, _ = _session(tmp_path / "next", direction)
    outcome = runner._reconcile_paper_state(s2, state, portfolio_position=None)
    assert outcome["outcome"] == "fresh_start"
    assert outcome["prior_foreign_position"]["side"] == side
    assert s2._current_position is None and s2._native_open_trade is None
    assert any(
        "position opened by hand" in r.getMessage() and side in r.getMessage()
        for r in caplog.records
    )


@DIRS
def test_operator_flatten_still_closes_a_hand_position(tmp_path, direction):
    """The explicit operator flatten keeps today's behaviour."""
    s, v = _session(tmp_path, direction)
    D.enter(s, v)
    R8._run(s, v, 1_500)
    s._submit_native_exit(D.ExitSignal("max_hold_time", v.px), v.px, B + v.t)
    R8._run(s, v, v.t + 2_000)
    side = "BUY" if direction == "LONG" else "SELL"
    _hand(v, side, 0.02)
    R8._run(s, v, v.t + 500)
    assert abs(v.pos) == pytest.approx(0.02)
    asked = v.req["close"]
    runner._flatten_strategy_position(s, v.inst.id)
    v.pump()
    _silence(v, 3_000)
    assert v.req["close"] > asked
    assert abs(v.pos) <= 1e-9


# ── point 2: an intervened episode is the bot's to close, whole ──────────

@DIRS
@CASES
def test_intervened_episode_closes_whole_with_stop_alive_until_filled(
    tmp_path, direction, case,
):
    s, v = _session(tmp_path, direction)
    D.enter(s, v)
    R8._run(s, v, 1_200)
    sg = 1 if direction == "LONG" else -1
    if case == "add":
        side, qty, expected = ("BUY" if sg > 0 else "SELL"), 0.02, 0.12 * sg
    elif case == "partial":
        side, qty, expected = ("SELL" if sg > 0 else "BUY"), 0.04, 0.06 * sg
    else:
        side, qty, expected = ("SELL" if sg > 0 else "BUY"), 0.15, -0.05 * sg
    _hand(v, side, qty)
    # Stop right after the hand fill, before the next market tick can close
    # the reversed episode by its own rules.
    v.run_to(v.t + 8)
    v.pump()
    assert v.pos == pytest.approx(expected, abs=1e-9)
    v.fail["close"] = lambda c: D.err(-1008, "overloaded")
    s.stop()
    v.pump()
    _silence(v, 2_500)
    # The close is refused: the whole venue quantity stays covered by a stop
    # on the real side until the close fills.
    assert v.pos == pytest.approx(expected, abs=1e-9)
    assert v.req["close"] >= 1
    stop_side = "SELL" if v.pos > 0 else "BUY"
    live_stops = [o for o in v.o.values() if o.get("algo") and o["live"]]
    assert live_stops, v.reqt
    assert all(o["S"] == stop_side for o in live_stops), [
        (o["S"], o["q"], o["z"]) for o in live_stops
    ]
    assert sum(o["q"] - o["z"] for o in live_stops) + 1e-9 >= abs(v.pos)
    # Once the venue answers, the bot closes the whole position and books the
    # whole venue result.
    v.fail.pop("close", None)
    end = v.t + 6_000
    while v.t < end and abs(v.pos) > 1e-9:
        v.run_to(v.t + 50)
        v.pump()
    assert abs(v.pos) <= 1e-9
    _silence(v, 500)
    assert v.stops() == 0 and v.closes() == 0
    assert not [o for o in v.o.values() if o.get("algo") and o["live"]]
    assert not s._native_result_incomplete_reason, s._native_result_incomplete_reason
    assert _booked(s) == pytest.approx(_cash(v), abs=.02)
    assert s._native_current_equity == pytest.approx(100_000.0 + _cash(v), abs=.05)
    assert any(r.get("intervened") for r in s.native_trade_history)


# ── point 3: a lost manual add is found by one read + confirmation ───────

@DIRS
def test_lost_manual_add_naked_time_is_one_venue_read_and_confirmation(
    tmp_path, direction,
):
    s, v = _session(tmp_path, direction, trailing=True)
    D.enter(s, v)
    R8._run(s, v, 1_200)
    sg = 1 if direction == "LONG" else -1
    side = "BUY" if sg > 0 else "SELL"
    _hand(v, side, 0.02, report=False)
    t_web = v.t + 5
    naked = longest = 0
    end = v.t + 45_000
    while v.t < end and (v.t < t_web + 500 or abs(v.pos) > 1e-9 or s._current_position is not None):
        px = 50_000.0
        if v.t >= t_web + 100 and v.t < t_web + 300:
            px = 50_000.0 - sg * 300.0  # the bot's stop fills, leaving the hand add
        if v.t >= t_web + 300:
            px = 50_000.0 - sg * 300.0 if abs(v.pos) > 1e-9 else 50_000.0
        D.tick(s, v, v.t + 50, px)
        if abs(v.pos) > 1e-9 and v.stops() + v.closes() + 1e-9 < abs(v.pos):
            naked += 50
            longest = max(longest, naked)
        else:
            naked = 0
    assert abs(v.pos) <= 1e-9
    assert longest <= 6_500, longest
    assert not s._native_result_incomplete_reason, s._native_result_incomplete_reason
    assert _booked(s) == pytest.approx(_cash(v), abs=.02)
    assert s._native_current_equity == pytest.approx(100_000.0 + _cash(v), abs=.05)


def test_rejected_stale_fill_reconciliation_does_not_halt_a_flat_venue():
    """S24/T24: only the overfill guard's flatten halts entries on rejection."""
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._instrument_id = "BTCUSDT-PERP.BINANCE"
    strat._native_compensating_close_ids = {"COMP-RECON"}
    strat._native_overfill_flatten_in_flight = True
    strat._native_overfill_unrecovered = False
    fake_cache = SimpleNamespace(order=lambda _cid: SimpleNamespace(
        tags={"RTB-LEG:reconcile_stale_fill"},
    ))
    portfolio = SimpleNamespace(net_position=lambda _iid: 0.05)
    with patch.object(YAMLSignalStrategy, "portfolio", new_callable=PropertyMock) as p, \
            patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock) as c:
        p.return_value = portfolio
        c.return_value = fake_cache
        strat._handle_exit_rejection(
            "denied", "reduce_only", client_order_id="COMP-RECON",
        )
    assert strat._native_overfill_unrecovered is False
    assert strat._native_overfill_flatten_in_flight is False
    assert "COMP-RECON" not in strat._native_compensating_close_ids
