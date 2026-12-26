"""T29: residual price/fee honesty and the row projection of the ledger."""
from __future__ import annotations

import math

import pytest

from backend_nautilus.live import episode_ledger as ledger
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

RATE = 0.0005


def _fill(tid, side, qty, price, order, cid, ts):
    return {
        "trade_id": tid, "order_id": order, "cid": cid, "side": side,
        "qty": qty, "price": price, "commission": qty * price * RATE,
        "commission_currency": "USDT", "ts": ts, "own": True,
        "synthetic": False,
    }


def _invented(tid, side, qty, price, order, cid, ts):
    return {
        "trade_id": tid, "order_id": order, "cid": cid, "side": side,
        "qty": qty, "price": price, "commission": 0.0,
        "commission_currency": None, "ts": ts, "own": True,
        "synthetic": True,
    }


def _cash(t):
    return (-t["qty"] * t["price"] if t["side"] == "BUY" else t["qty"] * t["price"]) - (
        t["qty"] * t["price"] * RATE
    )


def test_known_residual_price_and_fee_equal_the_truth_while_incomplete():
    entry_truth = [
        _fill("1", "BUY", .04, 100.0, "OE", "EO", 10),
        _fill("2", "BUY", .03, 200.0, "OE", "EO", 11),
        _fill("3", "BUY", .03, 300.0, "OE", "EO", 12),
    ]
    exit_truth = [
        _fill("11", "SELL", .10, 400.0, "OX", "XO", 20),
    ]
    vwap = (4.0 + 6.0 + 9.0) / .10
    agg_in = _invented("agg-in", "BUY", .10, vwap, "OE", "EO", 12)
    agg_out = _invented("agg-out", "SELL", .10, 400.0, "OX", "XO", 20)
    # Only the first two entry fills and the aggregate exit have arrived.
    led = ledger.build_ledger(
        entry_truth[:2] + [agg_in, agg_out], [],
        venue_net=0.0, fee_rate=RATE,
        order_filled_qty={"OE": .10, "EO": .10, "OX": .10, "XO": .10},
    )
    truth = math.fsum(_cash(t) for t in (*entry_truth, *exit_truth))
    assert led["incomplete_reason"]
    assert "residual_price_unknown" not in led["incomplete_reason"]
    assert "residual_fee_unknown" not in led["incomplete_reason"]
    residual = next(
        t for t in led["trades"] if t.get("invented_residual")
        and t.get("side") == "BUY"
    )
    assert residual["price"] == pytest.approx(300.0)
    assert residual["residual_price_known"] is True
    assert led["result_total"] == pytest.approx(truth, abs=1e-9)
    assert led["result_total"] <= truth + 1e-9


def test_unknown_residual_price_and_fee_are_declared():
    real = _fill("1", "BUY", .04, 100.0, "OE", "EO", 10)
    exit_ = _fill("11", "SELL", .10, 400.0, "OX", "XO", 20)
    led = ledger.build_ledger(
        [real, exit_], [], venue_net=0.0, fee_rate=None,
        order_filled_qty={"OE": .10, "EO": .10, "OX": .10, "XO": .10},
    )
    assert "residual_price_unknown" in (led["incomplete_reason"] or "")
    assert "residual_fee_unknown" not in (led["incomplete_reason"] or "")
    residual = next(
        t for t in led["trades"] if t.get("invented_residual")
        and t.get("side") == "BUY"
    )
    assert residual["residual_price_known"] is False


def test_unknown_residual_fee_is_declared_when_no_rate_is_known():
    invented = _invented("agg", "BUY", .10, 100.0, "OE", "EO", 10)
    led = ledger.build_ledger(
        [invented], [], venue_net=0.0, fee_rate=None,
        order_filled_qty={"OE": .10, "EO": .10},
    )
    assert "residual_fee_unknown" in (led["incomplete_reason"] or "")
    assert "residual_price_unknown" not in (led["incomplete_reason"] or "")


def test_row_projection_has_one_row_per_episode_and_exit_leg():
    ep = {
        "entry_side": "BUY", "own": True, "intervened": False,
        "opened_ts": 10, "closed_ts": 30, "result": -7.5,
        "trades": [
            {"own": True, "side": "BUY", "cid": "E", "order_id": "1",
             "qty": .1, "price": 100.0, "commission_account": .005, "ts": 10},
            {"own": True, "side": "SELL", "cid": "X1", "order_id": "2",
             "qty": .04, "price": 110.0, "commission_account": .0022, "ts": 20,
             "close_order": True, "close_reason": "max_hold_time"},
            {"own": True, "side": "SELL", "cid": "X2", "order_id": "3",
             "qty": .06, "price": 90.0, "commission_account": .0027, "ts": 30,
             "close_order": True, "close_reason": "max_hold_time"},
        ],
    }
    rows, _counter, _prev = YAMLSignalStrategy._project_episode_rows(
        [ep], [], next_id=0,
    )
    # Two closes of the bot are one exit leg: one row with both order ids.
    assert [r["exit_client_order_ids"] for r in rows] == [["X1", "X2"]]
    assert [r["exit_reason"] for r in rows] == ["max_hold_time"]
    assert sum(r["entry_quantity"] for r in rows) == pytest.approx(.1)
    assert sum(r["exit_fill_quantity"] for r in rows) == pytest.approx(.1)
    assert sum(r["realized_pnl"] for r in rows) == pytest.approx(-7.5)
    # Projecting the same episodes again over its own rows keeps the sum.
    rows2, _c2, _p2 = YAMLSignalStrategy._project_episode_rows(
        [ep], rows, next_id=10,
    )
    assert len(rows2) == len(rows) == 1
    assert sum(r["realized_pnl"] for r in rows2) == pytest.approx(-7.5)


def test_projection_drops_duplicate_old_rows_and_keeps_the_ledger_sum():
    def ep(exit_cid, exit_oid, result, ts):
        return {
            "entry_side": "BUY", "own": True, "intervened": False,
            "opened_ts": ts, "closed_ts": ts + 10, "result": result,
            "trades": [
                {"own": True, "side": "BUY", "cid": "E", "order_id": "1",
                 "qty": .1, "price": 100.0, "commission_account": .005, "ts": ts},
                {"own": True, "side": "SELL", "cid": exit_cid,
                 "order_id": exit_oid, "qty": .1, "price": 100.0,
                 "commission_account": .005, "ts": ts + 10},
            ],
        }
    ep1 = ep("X42", "42", -1.0, 10)
    ep2 = ep("X43", "43", -2.0, 30)
    duplicate_rows = [
        {"id": 1, "entry_client_order_id": "E", "entry_order_id": "1",
         "exit_client_order_id": "X42", "exit_order_id": "42",
         "realized_pnl": -2.483424, "entry_time": 10},
        {"id": 2, "entry_client_order_id": "EO", "entry_order_id": "1",
         "exit_client_order_id": "X42", "exit_order_id": "42",
         "realized_pnl": -2.483424, "entry_time": 20},
    ]
    rows, _counter, _prev = YAMLSignalStrategy._project_episode_rows(
        [ep1, ep2], duplicate_rows, next_id=2,
    )
    assert len(rows) == 2
    assert [r["exit_client_order_id"] for r in rows] == ["X42", "X43"]
    assert sum(r["realized_pnl"] for r in rows) == pytest.approx(-3.0)
