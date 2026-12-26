"""T22 (S24, S20, S6): the live session follows the venue trades.

X2: an intervened episode protects the whole venue quantity on its real side,
enters nothing, and the strategy becomes flat one second after the venue is
flat with no close alive. X3: commissions in another currency, a real zero
from the venue, and the incomplete mark that clears when venue trades explain
the result. Point 3: a hand position while the bot is flat is not adopted.
Point 5: what the next start reads and says after an unconfirmed close."""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest

import scripts.run_live_nautilus as runner
from backend_nautilus.live import episode_ledger as el
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R8
from backend_nautilus.tests._t9_live_venue_double import B

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


def _cash(v):
    return sum(
        (1 if o["S"] == "SELL" else -1) * q * px - q * px * .0005
        for _, _, o, q, px in v.trades
    )


def _booked(s):
    return sum(float(r.get("realized_pnl") or 0) for r in s.native_trade_history)


def _hand(v, side, qty, cid, price=None, report=True):
    o = dict(c=cid, S=side, k="MARKET", q=qty, r=False, p=None, f="GTC",
             z=0.0, oid=next(v.oid), live=True)
    v.o[cid] = o
    if not report:
        v.drop = lambda m: True
    if price is not None:
        v.px = price
    v.otu(o, "NEW", "NEW")
    v.at(5, lambda: v.fill(o, qty))
    if not report:
        v.at(20, lambda: setattr(v, "drop", None))
    return o


@DIRS
def test_manual_reverse_leaves_the_strategy_flat_with_no_order_alive(tmp_path, direction):
    s, v = R8._open(tmp_path, direction, 16_500)
    v.px = 50_000.0 - v.sign * 8.0
    _hand(v, "SELL" if v.sign > 0 else "BUY", .15, "web_rev")  # reverse by hand
    R8._run(s, v, v.t + 4_000, v.px)
    assert v.pos == 0
    assert s._current_position is None
    assert v.stops() == 0 and v.closes() == 0
    assert not [o for o in v.o.values() if o.get("algo") and o["live"]]
    state = s._sync_live_episode_state(force=True)
    assert state["intervened_active"] is False
    assert _booked(s) == pytest.approx(_cash(v), abs=.02)
    assert any(r.get("intervened") for r in s.native_trade_history)
    # no stop loop once the venue is flat: a silence leaves no request behind
    asked = len(v.reqt)
    R8._run(s, v, v.t + 5_000, v.px)
    after = [k for _, k, _ in v.reqt[asked:]]
    assert after.count("stop") <= 1, after


@DIRS
def test_hand_position_while_flat_is_not_adopted_and_blocks_entries(tmp_path, direction, caplog):
    caplog.set_level(logging.WARNING, logger="signals.yaml_signal_strategy")
    s, v = R8._make(tmp_path, direction, cool=.5)
    R8._run(s, v, v.t + 1_000)
    _hand(v, "BUY" if v.sign > 0 else "SELL", .02, "web_flat", price=50_000.0)
    R8._run(s, v, v.t + 4_000, 50_000.0)
    state = s._sync_live_episode_state(force=True)
    assert state["foreign_open"] is not None
    assert state["foreign_open"]["qty"] == pytest.approx(.02, abs=1e-9)
    assert state["adopted_open"] is False and state["intervened_active"] is False
    assert _booked(s) == pytest.approx(0.0, abs=1e-9)
    # not protected by the bot: no stop was sent for it
    assert not [o for o in v.o.values() if o.get("algo") and o["live"]]
    warnings = [
        r.getMessage() for r in caplog.records
        if "position opened by hand while the bot is flat" in r.getMessage()
    ]
    assert len(warnings) == 1
    # no entry while the hand position exists
    for x in s._strategies.values():
        x.cooldown_seconds = 0
    s._last_signal_time.clear()
    s._bridge._adapter.set("ohlcv_close", 50_003.0)
    asked = v.req["entry"]
    R8._run(s, v, v.t + 2_000, 50_000.0)
    assert v.req["entry"] == asked
    assert abs(v.pos) == pytest.approx(.02, abs=1e-9)
    assert s.live_episode_status()["foreign_position"] is not None
    # when the hand position disappears the bot works again without a restart
    _hand(v, "SELL" if v.sign > 0 else "BUY", .02, "web_flat_close", price=50_000.0)
    R8._run(s, v, v.t + 3_000, 50_000.0)
    state = s._sync_live_episode_state(force=True)
    assert state["foreign_open"] is None
    s._last_signal_time.clear()
    s._bridge._adapter.set("ohlcv_close", 50_005.0)
    R8._run(s, v, v.t + 2_000, 50_000.0)
    assert v.req["entry"] == asked + 1
    assert abs(v.pos) > .02
    # the hand trades were never counted
    assert abs(_booked(s)) < .02


@DIRS
@pytest.mark.parametrize("manual_side", ["same", "opposite"])
def test_own_entry_in_flight_with_manual_fill_first_ends_protected(
    tmp_path, direction, manual_side,
):
    s, v = R8._make(tmp_path, direction, entry=[(300, .05), (500, .05)])
    D.tick(s, v, 1_000, 50_000.0)
    s._bridge._adapter.set("ohlcv_close", 50_001.0)
    s._bridge._adapter.set("ohlcv_close", 50_003.0)
    D.tick(s, v, 1_010, 50_000.0)
    sign_side = "BUY" if direction == "LONG" else "SELL"
    side = sign_side if manual_side == "same" else ("SELL" if sign_side == "BUY" else "BUY")
    _hand(v, side, .02, "web_early", price=50_000.0)
    R8._run(s, v, v.t + 3_000, 50_000.0)
    state = s._sync_live_episode_state(force=True)
    assert state["adopted_open"] is True or state["intervened_active"] is True
    assert v.pos
    assert v.stops() + 1e-9 >= abs(v.pos), (v.pos, v.stops())
    live_stops = [o for o in v.o.values() if o.get("algo") and o["live"]]
    assert live_stops and all(
        o["S"] == ("SELL" if v.pos > 0 else "BUY") for o in live_stops
    )
    assert not D.problems(s, v), D.problems(s, v)
    # closing by the bot's rule books the result of all venue trades
    s._submit_native_exit(D.ExitSignal("max_hold_time", v.px), v.px, B + v.t)
    R8._run(s, v, v.t + 30_000, 50_000.0)
    assert v.pos == 0
    assert _booked(s) == pytest.approx(_cash(v), abs=.02)
    assert s._native_current_equity == pytest.approx(100_000.0 + _cash(v), abs=.02)
    assert any(r.get("intervened") for r in s.native_trade_history)


@pytest.mark.parametrize("asset,rate", [("BNB", .0005 / 600), ("USDC", .0005)])
def test_foreign_currency_commission_is_never_better_and_clears_with_venue_trades(
    tmp_path, asset, rate,
):
    s, v = R8._make(tmp_path, "LONG")
    send = v.ws

    def in_asset(m, dt=1):
        if m["e"] == "ORDER_TRADE_UPDATE" and m["o"].get("N"):
            m["o"]["N"] = asset
            m["o"]["n"] = "%.8f" % (float(m["o"]["l"]) * float(m["o"]["L"]) * rate)
        send(m, dt)
    v.ws = in_asset
    D.enter(s, v)
    R8._run(s, v, 16_500, 50_000.0)
    s._submit_native_exit(D.ExitSignal("max_hold_time", 50_000.0), 50_000.0, B + v.t)
    R8._run(s, v, v.t + 3_000, 50_000.0)
    truth = _cash(v)
    assert s._native_current_equity <= 100_000.0 + truth + .01
    assert s._native_result_incomplete_reason and asset in s._native_result_incomplete_reason
    # the venue trades in the account currency explain the result
    s._live_mass_status_reconciler.request_read()
    R8._run(s, v, v.t + 20_000, 50_000.0)
    assert s._native_result_incomplete_reason is None
    assert s._native_current_equity == pytest.approx(100_000.0 + truth, abs=.02)
    assert _booked(s) == pytest.approx(truth, abs=.02)


def test_real_zero_commission_is_not_imputed_but_a_synthetic_fill_is():
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.objects import Money

    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.signals.yaml_signal_strategy import (
        YAMLSignalStrategy, YAMLSignalStrategyConfig,
    )
    from backend_nautilus.backtest.config import BacktestConfig

    def _strategy():
        cfg = BacktestConfig(strategy_file="", taker_fee=0.00055, native_bracket_exits=False)
        return YAMLSignalStrategy(YAMLSignalStrategyConfig(
            strategies_dir="backend/signals/strategies", registry=RegistryAdapter(),
            backtest_config=cfg, execution_mode="nautilus_trade_fill", live_mode=True,
        ))

    def _fill(trade_id):
        return SimpleNamespace(
            ts_event=1, client_order_id="entry", order_id="order",
            position_id="position", order_side="BUY", last_px=100.0,
            last_qty=2.0, commission=Money(0, USDT), trade_id=trade_id,
            liquidity_side="TAKER",
        )

    real = _strategy()
    real.on_order_filled(_fill("12345"))
    assert real._native_open_trade["entry_fee"] == 0.0
    assert not real._native_open_trade.get("commission_imputed")

    synthetic = _strategy()
    synthetic.on_order_filled(_fill("60ece220-a2c7-5632-bcc4-99c9b6bcad06"))
    assert synthetic._native_open_trade["entry_fee"] == pytest.approx(2.0 * 100.0 * .00055)
    assert synthetic._native_open_trade.get("commission_imputed") is True


def test_next_start_says_the_prior_close_is_unconfirmed_and_incomplete(tmp_path, caplog):
    caplog.set_level(logging.WARNING)
    s, _ = R8._make(tmp_path, "LONG")
    persisted = {
        "capital": 100_000.0,
        "position": {"side": "LONG", "qty": .1, "entry_price": 50_000.0},
        "pending_exit": {"reason": "end_of_data_force_close"},
        "result_incomplete_reason": "shutdown close not booked",
    }
    outcome = runner._reconcile_paper_state(s, persisted, portfolio_position=None)
    assert outcome["outcome"] == "flat_restart"
    assert outcome["prior_result_incomplete_reason"]
    assert s._native_result_incomplete_reason
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "UNCONFIRMED CLOSE" in text
    assert "incomplete" in text


def test_crash_snapshot_with_pending_close_is_read_by_the_next_start(tmp_path, caplog):
    caplog.set_level(logging.WARNING)
    snapshot = tmp_path / "snap.json"
    snapshot.write_text(json.dumps({
        "status": "running",
        "capital": 99_500.0,
        "strategy": "bd",
        "position": {"side": "SHORT", "qty": .1, "entry_price": 50_000.0},
        "pending_exit": {"reason": "end_of_data_force_close"},
        "result_incomplete_reason": "shutdown close not booked",
    }), encoding="utf-8")
    state = runner._read_crash_recovery_state(str(tmp_path / "state.json"), str(snapshot), 100_000.0)
    assert state["position"]["side"] == "SHORT"
    assert state["pending_exit"]["reason"] == "end_of_data_force_close"
    assert state["result_incomplete_reason"] == "shutdown close not booked"
    s, _ = R8._make(tmp_path / "strat", "SHORT")
    outcome = runner._reconcile_paper_state(s, state, portfolio_position=None)
    assert outcome["outcome"] == "flat_restart"
    assert s._native_result_incomplete_reason
    assert "UNCONFIRMED CLOSE" in " ".join(r.getMessage() for r in caplog.records)


def test_saved_state_carries_the_unconfirmed_close_to_the_next_start(tmp_path, caplog):
    caplog.set_level(logging.WARNING)
    state_file = tmp_path / "state.json"
    runner._save_state(
        str(state_file), "bd", 99_000.0,
        {"unconfirmed_exit": True, "exit_reason": "shutdown_incomplete"},
        result_incomplete_reason="shutdown_incomplete",
        pending_exit={"reason": "end_of_data_force_close"},
    )
    state = runner._load_state(str(state_file), 100_000.0)
    assert state["position"]["unconfirmed_exit"] is True
    assert state["result_incomplete_reason"] == "shutdown_incomplete"
    assert state["pending_exit"]["reason"] == "end_of_data_force_close"
    s, _ = R8._make(tmp_path / "strat", "LONG")
    outcome = runner._reconcile_paper_state(s, state, portfolio_position=None)
    assert outcome["outcome"] == "flat_restart"
    assert s._native_result_incomplete_reason
    assert "UNCONFIRMED CLOSE" in " ".join(r.getMessage() for r in caplog.records)
