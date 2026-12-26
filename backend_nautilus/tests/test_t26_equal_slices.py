"""T26/S20: distinct equal slices and invented lookup ids.

An invented trade id may replace or be replaced by a real one only one for one
within the same order, side, quantity and price, and never below the filled
quantity that the order itself or the venue position proves.
"""
from __future__ import annotations

import pytest

from backend_nautilus.live import episode_ledger as ledger


def _exec(tid, ts, order, side, qty=.05, price=50000.0, **extra):
    out = dict(
        trade_id=tid, ts=ts, order_id=order, cid="cid-" + order,
        side=side, qty=qty, price=price, commission=qty * price * .0005,
        commission_currency="USDT",
    )
    out.update(extra)
    return out


@pytest.mark.parametrize("reverse_arrival", (False, True))
def test_two_arrival_orders_keep_both_equal_slices(reverse_arrival):
    fills = [
        _exec("60ece220-a2c7-5632-bcc4-99c9b6bcad06", 100, "1001", "BUY"),
        _exec("11", 350, "1001", "BUY"),
        _exec("7aa35cbc-f498-5137-8f0e-a6263376b9fb", 2000, "1002", "SELL"),
        _exec("21", 2300, "1002", "SELL"),
    ]
    if reverse_arrival:
        fills.reverse()
    result = ledger.build_ledger(fills, [], venue_net=0.0, fee_rate=.0005)
    assert result["incomplete_reason"] is None
    assert result["result_total"] == pytest.approx(-5.0)
    assert len(result["episodes"]) == 1
    assert result["episodes"][0]["entry_qty"] == pytest.approx(.1)
    assert result["episodes"][0]["exit_qty"] == pytest.approx(.1)


@pytest.mark.parametrize("with_proof", (False, True))
@pytest.mark.parametrize("reverse_arrival", (False, True))
def test_three_equal_slices_are_not_collapsed(with_proof, reverse_arrival):
    if with_proof:
        # Two real slices and one lookup slice; the order proves .15 filled.
        entry = [
            _exec("11", 100, "1001", "BUY", order_filled_qty=.15),
            _exec("12", 150, "1001", "BUY", order_filled_qty=.15),
            _exec("generated-e", 900, "1001", "BUY", order_filled_qty=.15),
        ]
        exit_ = [
            _exec("21", 2100, "1002", "SELL", order_filled_qty=.15),
            _exec("22", 2150, "1002", "SELL", order_filled_qty=.15),
            _exec("generated-x", 2900, "1002", "SELL", order_filled_qty=.15),
        ]
    else:
        # One real slice and two lookup slices: keep the whole quantity.
        entry = [
            _exec("11", 100, "1001", "BUY"),
            _exec("generated-e1", 500, "1001", "BUY"),
            _exec("generated-e2", 900, "1001", "BUY"),
        ]
        exit_ = [
            _exec("21", 2100, "1002", "SELL"),
            _exec("generated-x1", 2500, "1002", "SELL"),
            _exec("generated-x2", 2900, "1002", "SELL"),
        ]
    fills = entry + exit_
    if reverse_arrival:
        fills.reverse()
    result = ledger.build_ledger(fills, [], venue_net=0.0, fee_rate=.0005)
    # With an order proof the remaining invented lookup slice is a residual
    # until the real trade id arrives; without a proof its reported fill stays.
    if with_proof:
        assert result["incomplete_reason"]
    else:
        assert result["incomplete_reason"] is None
    assert result["result_total"] == pytest.approx(-7.5)
    assert len(result["episodes"]) == 1
    assert result["episodes"][0]["entry_qty"] == pytest.approx(.15)
    assert result["episodes"][0]["exit_qty"] == pytest.approx(.15)


@pytest.mark.parametrize("reverse_arrival", (False, True))
def test_partial_lookup_covering_two_slices_is_replaced_by_real_slices(
    reverse_arrival,
):
    entry = [
        _exec("11", 100, "1001", "BUY", order_filled_qty=.1),
        _exec("12", 150, "1001", "BUY", order_filled_qty=.1),
        _exec("generated-e", 900, "1001", "BUY", qty=.1, order_filled_qty=.1),
    ]
    exit_ = [
        _exec("21", 2100, "1002", "SELL", order_filled_qty=.1),
        _exec("22", 2150, "1002", "SELL", order_filled_qty=.1),
        _exec("generated-x", 2900, "1002", "SELL", qty=.1, order_filled_qty=.1),
    ]
    fills = entry + exit_
    if reverse_arrival:
        fills.reverse()
    result = ledger.build_ledger(fills, [], venue_net=0.0, fee_rate=.0005)
    assert result["incomplete_reason"] is None
    assert result["result_total"] == pytest.approx(-5.0)
    assert len(result["episodes"]) == 1
    assert result["episodes"][0]["entry_qty"] == pytest.approx(.1)
    assert result["episodes"][0]["exit_qty"] == pytest.approx(.1)
