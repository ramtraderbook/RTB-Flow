"""B1, H1, H2: a taker close completes on the trades that follow it."""
from __future__ import annotations

import math

import pytest

from backend_nautilus.tests.model_bot.venue import (
    NOW, decide, deliver, fill, open_position, restart,
)

T = NOW + 1_000_000


def _sell_price(trade, bps=1.5):
    return math.floor(trade * (1 - bps / 10_000) * 10 + 1e-9) / 10


def _trade(session, venue, price, at, size=0.003):
    session.on_tick(price, at, at, size)
    deliver(session, venue, at)


def test_close_takes_successive_trades_at_their_own_worsened_prices(tmp_path):
    session, venue, cfg, acc = open_position(tmp_path)
    held = session.state["position_qty"]
    _trade(session, venue, 42000.0, T)  # breaches the drawdown limit
    assert session.state["status"] == "closing"
    assert venue.closes() == []  # the breaching trade is not a fill
    prices = [41990.0, 41980.0, 42010.0]
    for i, price in enumerate(prices):
        _trade(session, venue, price, T + 1000 * (i + 1), size=0.05)
    assert [(o["quantity"], o["price"]) for o in venue.closes()] == [
        (0.05, _sell_price(p)) for p in prices]
    assert session.state["status"] == "closing"
    assert session.state["position_qty"] == pytest.approx(held - 0.15)
    _trade(session, venue, 42000.0, T + 5000, size=5.0)
    assert venue.closes()[-1]["quantity"] == pytest.approx(held - 0.15)
    assert (session.state["position_qty"], session.state["status"],
            session.state["pause_reason"]) == (0.0, "paused", "day_loss_pause")
    assert session.state["counters"]["orders_posted"] == 1  # taker closes are counted apart
    assert session.state["counters"]["taker_closes"] == len(venue.closes())


def test_close_fills_the_rest_after_10_seconds_5_bps_worse(tmp_path):
    session, venue, cfg, acc = open_position(tmp_path)
    session.process_command("flatten", T)
    assert session.state["status"] == "closing"
    _trade(session, venue, 50000.0, T + 1000, size=0.001)
    session.advance_close(T + 10_999)  # 10 s run from the first trade of the close
    deliver(session, venue, T + 10_999)
    assert session.state["position_qty"] > 0
    session.advance_close(T + 11_000)  # no further trade
    deliver(session, venue, T + 11_000)
    assert venue.closes()[-1]["price"] == _sell_price(50000.0, 5.0)
    assert (session.state["position_qty"], session.state["status"]) == (0.0, "running")


def test_close_waits_for_the_cancel_and_takes_late_fills(tmp_path):
    session, venue, cfg, acc = open_position(tmp_path, target=0.4)
    decide(session, tmp_path, NOW + 4 * 3_600_000, 0.8)
    resting = venue.limit_orders[-1]
    at = NOW + 5 * 3_600_000
    session.process_command("flatten", at)
    session.on_tick(50000.0, at + 100, at + 100, 1.0)
    assert venue.closes() == []  # the resting order is not gone yet
    fill(session, resting, at + 200, quantity=0.02, rate=0.0002)  # late fill before the ack
    deliver(session, venue, at + 300)
    _trade(session, venue, 50000.0, at + 400, size=5.0)
    assert venue.closes()[0]["quantity"] == pytest.approx(0.08 + 0.02)
    assert (session.state["position_qty"], session.state["status"]) == (0.0, "running")
    assert session.state["open_order"] is None


def test_decisions_repeats_and_restarts_keep_closing(tmp_path):
    session, venue, cfg, acc = open_position(tmp_path)
    _trade(session, venue, 42000.0, T)
    _trade(session, venue, 42000.0, T + 1000, size=0.01)
    held = session.state["position_qty"]
    assert session.process_command("resume", T + 1500) is False
    session.process_command("flatten", T + 1600)
    decide(session, tmp_path, NOW + 4 * 3_600_000, -0.5, price=42000.0)
    assert session.state["status"] == "closing"
    fresh, again = restart(session, cfg, acc, T + 20 * 3_600_000)
    assert (fresh.state["status"], fresh.state["position_qty"]) == ("closing", pytest.approx(held))
    assert again.closes() == []  # nothing is resent from before the restart
    _trade(fresh, again, 41000.0, T + 20 * 3_600_000 + 1000, size=9.0)
    assert (fresh.state["position_qty"], fresh.state["status"]) == (0.0, "paused")
    assert again.limit_orders == []


def test_end_limit_reached_while_closing_ends_the_test(tmp_path):
    session, venue, cfg, acc = open_position(tmp_path)
    _trade(session, venue, 42000.0, T)
    _trade(session, venue, 30000.0, T + 1000, size=0.001)
    assert session.state["status"] == "closing"
    _trade(session, venue, 30000.0, T + 2000, size=9.0)
    assert (session.state["status"], session.state["end_reason"]) == ("ended", "drawdown_end")


def test_older_trades_are_ignored(tmp_path):
    session, venue, cfg, acc = open_position(tmp_path)
    session.on_tick(50100.0, T, T)
    session.on_tick(40000.0, T - 5000, T + 10, 1.0)
    assert (session.state["last_price"], session.state["status"]) == (50100.0, "running")


def test_restarts_do_not_push_back_the_10_second_fallback(tmp_path):
    session, venue, cfg, acc = open_position(tmp_path)
    session.process_command("flatten", T)
    _trade(session, venue, 50000.0, T + 1_000, size=0.001)
    fresh, again = restart(session, cfg, acc, T + 9_000)
    _trade(fresh, again, 50000.0, T + 11_500, size=0.001)
    assert again.closes()[-1]["price"] == _sell_price(50000.0, 5.0)
    assert fresh.state["position_qty"] == 0.0
