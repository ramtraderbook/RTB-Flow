"""T22 (S24, S20): one pure rule for every episode from flat to flat.

The venue trades are the only source: own fills and foreign fills, each by
order id and trade id. An episode in which the bot traded belongs to it; if a
foreign order took part in it the episode is intervened and its result is the
result of ALL the venue trades of the episode. A position opened by hand while
the bot is flat is not adopted."""
from __future__ import annotations

import pytest

from backend_nautilus.live import episode_ledger as el


def _t(tid, side, qty, price, own, *, ccy="USDT", comm=None, ts=1000, cid=None, order=None, synthetic=False):
    if comm is None:
        comm = qty * price * .0005
    return {
        "trade_id": str(tid),
        "order_id": str(order if order is not None else ("O" if own else "W") + str(tid)),
        "cid": cid if cid is not None else ("RTB-EO-" if own else "web_") + str(tid),
        "side": side,
        "qty": qty,
        "price": price,
        "commission": comm,
        "commission_currency": ccy,
        "ts": ts,
        "own": own,
        "synthetic": synthetic,
    }


def _cash(trade, fee):
    s = 1.0 if trade["side"] == "SELL" else -1.0
    return s * trade["qty"] * trade["price"] - fee


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_own_only_episode_keeps_todays_result(direction):
    buy, sell = ("BUY", "SELL") if direction == "LONG" else ("SELL", "BUY")
    own = [_t(1, buy, .1, 50000.0, True, ts=1000), _t(2, sell, .1, 50010.0, True, ts=2000)]
    led = el.build_ledger(own, [], venue_net=0.0)
    assert len(led["episodes"]) == 1
    ep = led["episodes"][0]
    assert ep["intervened"] is False
    assert ep["incomplete"] is False
    expected = sum(_cash(t, t["qty"] * t["price"] * .0005) for t in own)
    assert ep["result"] == pytest.approx(expected, abs=1e-9)
    assert led["result_total"] == pytest.approx(expected, abs=1e-9)
    assert led["incomplete_reason"] is None
    assert led["intervened_active"] is False and led["foreign_open"] is None


def test_foreign_close_makes_the_episode_intervened_and_counts_all_venue_trades():
    own = [_t(1, "BUY", .1, 50000.0, True, ts=1000)]
    foreign = [_t(2, "SELL", .1, 50028.1, False, ts=2000)]
    led = el.build_ledger(own, foreign, venue_net=0.0)
    ep = led["episodes"][0]
    expected = sum(_cash(t, t["qty"] * t["price"] * .0005) for t in (*own, *foreign))
    assert ep["intervened"] is True
    assert ep["incomplete"] is False
    assert ep["result"] == pytest.approx(expected, abs=1e-9)
    assert led["result_total"] == pytest.approx(expected, abs=1e-9)


def test_foreign_add_then_bot_close_counts_the_foreign_add():
    own = [_t(1, "BUY", .1, 50000.0, True, ts=1000), _t(3, "SELL", .12, 50004.3, True, ts=3000)]
    foreign = [_t(2, "BUY", .02, 49988.5, False, ts=2000)]
    led = el.build_ledger(own, foreign, venue_net=0.0)
    ep = led["episodes"][0]
    expected = sum(_cash(t, t["qty"] * t["price"] * .0005) for t in (*own, *foreign))
    assert ep["intervened"] is True
    assert ep["result"] == pytest.approx(expected, abs=1e-9)


def test_manual_reverse_splits_stretches_and_only_foreign_residual_is_not_adopted():
    own = [_t(1, "BUY", .1, 50000.0, True, ts=1000)]
    foreign = [_t(2, "SELL", .15, 49988.9, False, ts=2000)]
    led = el.build_ledger(own, foreign, venue_net=-0.05)
    ep = led["episodes"][0]
    # only the closing .1 of the reverse belongs to the bot's stretch
    assert ep["result"] == pytest.approx(_cash(_t(0, "SELL", .1, 49988.9, False), .1 * 49988.9 * .0005) - 5000.0 - 2.5, abs=1e-9)
    assert ep["intervened"] is True
    assert led["intervened_active"] is True
    assert led["foreign_open"] is not None
    assert led["foreign_open"]["side"] == "SELL"
    assert led["foreign_open"]["qty"] == pytest.approx(.05, abs=1e-9)
    assert led["troubled"] and led["troubled"][0]["own"] is False


def test_manual_position_while_flat_is_not_adopted_and_not_counted():
    foreign = [
        _t(1, "BUY", .02, 50000.0, False, ts=1000),
        _t(2, "SELL", .02, 50100.0, False, ts=2000),
    ]
    led = el.build_ledger([], foreign, venue_net=0.0)
    assert led["episodes"] == []
    assert led["result_total"] == 0.0
    assert len(led["troubled"]) == 1
    assert led["troubled"][0]["own"] is False
    assert led["troubled"][0]["result"] == pytest.approx(
        sum(_cash(t, t["qty"] * t["price"] * .0005) for t in foreign), abs=1e-9)
    assert led["foreign_open"] is None


def test_hand_position_open_while_bot_flat_is_shown_as_foreign_open():
    own = [_t(1, "BUY", .1, 50000.0, True, ts=1000), _t(2, "SELL", .1, 50010.0, True, ts=2000)]
    foreign = [_t(3, "BUY", .02, 50020.0, False, ts=3000)]
    led = el.build_ledger(own, foreign, venue_net=0.02)
    assert len(led["episodes"]) == 1
    assert led["result_total"] == pytest.approx(
        sum(_cash(t, t["qty"] * t["price"] * .0005) for t in own), abs=1e-9)
    assert led["foreign_open"]["side"] == "BUY"
    assert led["foreign_open"]["qty"] == pytest.approx(.02, abs=1e-9)
    assert led["intervened_active"] is False


def test_the_same_trade_seen_twice_is_booked_once_and_real_beats_synthetic():
    own = [
        _t(1, "BUY", .1, 50000.0, True, ts=1000),
        _t(2, "SELL", .1, 50010.0, True, ts=2000, ccy=None, comm=0.0, synthetic=True),
    ]
    real = [_t(2, "SELL", .1, 50010.0, True, ts=2000)]
    alone = el.build_ledger(own, [], venue_net=0.0, fee_rate=.0005)
    assert alone["incomplete_reason"] == "synthetic_fill_used"
    # the REST trade explains the synthetic repair fill; dedupe by trade id
    merged = el.merge_venue_trades(own, real)
    assert [t["trade_id"] for t in merged].count("2") == 1
    ep = el.build_ledger([own[0], real[0]], [], venue_net=0.0)["episodes"][0]
    assert ep["result"] == pytest.approx(
        _cash(own[0], .1 * 50000 * .0005) + _cash(own[1], .1 * 50010 * .0005), abs=1e-9)


def test_a_lost_foreign_close_is_incomplete_and_closes_with_venue_flat():
    own = [_t(1, "BUY", .1, 50000.0, True, ts=1000)]
    led = el.build_ledger(own, [], venue_net=0.0, booked_results={1: -0.68})
    ep = led["episodes"][0]
    assert ep["incomplete"] is True
    assert ep["reason"]
    assert led["incomplete_reason"]
    # worst known value: never better than the truth (-3.18) and never the
    # whole entry notional (-5002)
    assert ep["result"] <= -3.0
    assert ep["result"] >= -20.0


def test_the_incomplete_mark_clears_when_the_real_venue_trade_explains_it():
    own = [
        _t(1, "BUY", .1, 50000.0, True, ts=1000),
        _t(2, "SELL", .1, 50018.22, True, ts=2000, ccy=None, comm=0.0, synthetic=True),
    ]
    lost = el.build_ledger(own, [], venue_net=0.0)
    assert lost["incomplete_reason"]
    real = [_t(2, "SELL", .1, 50018.22, True, ts=2000, comm=.1 * 50018.22 * .0005)]
    fixed = el.build_ledger([own[0], real[0]], [], venue_net=0.0)
    assert fixed["incomplete_reason"] is None
    assert fixed["episodes"][0]["incomplete"] is False
    assert fixed["result_total"] == pytest.approx(
        sum(_cash(t, t["qty"] * t["price"] * .0005) for t in (own[0], real[0])), abs=1e-9)


def test_a_real_zero_commission_in_account_currency_is_not_imputed():
    own = [_t(1, "BUY", .1, 50000.0, True, comm=0.0, ts=1000),
           _t(2, "SELL", .1, 50010.0, True, comm=0.0, ts=2000)]
    led = el.build_ledger(own, [], venue_net=0.0, fee_rate=.00055)
    ep = led["episodes"][0]
    assert ep["result"] == pytest.approx(1.0, abs=1e-9)
    assert ep["incomplete"] is False


def test_a_missing_commission_is_imputed_and_never_better_than_the_instrument_rate():
    own = [_t(1, "BUY", .1, 50000.0, True, ccy=None, comm=0.0, ts=1000),
           _t(2, "SELL", .1, 50010.0, True, ccy=None, comm=0.0, ts=2000)]
    led = el.build_ledger(own, [], venue_net=0.0, fee_rate=.00055)
    fees = .1 * 50000 * .00055 + .1 * 50010 * .00055
    assert led["episodes"][0]["result"] == pytest.approx(1.0 - fees, abs=1e-9)
    assert led["episodes"][0]["incomplete"] is True


def test_commission_in_another_currency_uses_a_known_price_when_the_session_has_one():
    own = [_t(1, "BUY", .1, 50000.0, True, ccy="BNB", comm=.1 * 50000 * .0005 / 600, ts=1000),
           _t(2, "SELL", .1, 50010.0, True, ccy="BNB", comm=.1 * 50010 * .0005 / 600, ts=2000)]
    led = el.build_ledger(own, [], venue_net=0.0, fee_rate=.0005,
                          conversion_prices={"BNB": 600.0})
    fees = .1 * 50000 * .0005 + .1 * 50010 * .0005
    assert led["episodes"][0]["result"] == pytest.approx(1.0 - fees, abs=1e-9)
    assert led["episodes"][0]["incomplete"] is False


def test_commission_in_another_currency_without_a_price_takes_the_worse_of_imputed_and_known():
    own = [_t(1, "BUY", .1, 50000.0, True, ccy="USDC", comm=.1 * 50000 * .0005, ts=1000),
           _t(2, "SELL", .1, 50010.0, True, ccy="USDC", comm=.1 * 50010 * .0005, ts=2000)]
    led = el.build_ledger(own, [], venue_net=0.0, fee_rate=.00055)
    fees = .1 * 50000 * .00055 + .1 * 50010 * .00055
    assert led["episodes"][0]["result"] == pytest.approx(1.0 - fees, abs=1e-9)
    assert led["episodes"][0]["incomplete"] is True
    # with a conversion price known later, the same trades explain the result
    fixed = el.build_ledger(own, [], venue_net=0.0, fee_rate=.00055,
                            conversion_prices={"USDC": 1.0})
    assert fixed["episodes"][0]["result"] == pytest.approx(1.0 - (.1 * 50000 * .0005 + .1 * 50010 * .0005), abs=1e-9)
    assert fixed["incomplete_reason"] is None


def test_two_episodes_in_the_same_second_are_kept_apart_in_trade_id_order():
    own = [
        _t(1, "BUY", .1, 50000.0, True, ts=1000, cid="RTB-EO-a"),
        _t(2, "SELL", .1, 50010.0, True, ts=1000, cid="RTB-XO-a"),
        _t(3, "BUY", .1, 50020.0, True, ts=1000, cid="RTB-EO-b"),
        _t(4, "SELL", .1, 50030.0, True, ts=1000, cid="RTB-XO-b"),
    ]
    foreign = [_t(5, "SELL", .1, 50025.0, False, ts=1000)]
    led = el.build_ledger(own, foreign, venue_net=0.0)
    results = [e["result"] for e in led["episodes"]]
    # episode 1: 1 -> 2; episode 2: 3 -> 5 (4 never fills? no: 4 closes 3 first)
    assert len(led["episodes"]) == 2
    assert led["episodes"][0]["result"] == pytest.approx(
        sum(_cash(t, t["qty"] * t["price"] * .0005) for t in (own[0], own[1])), abs=1e-9)
    assert results[1] == pytest.approx(
        sum(_cash(t, t["qty"] * t["price"] * .0005) for t in (own[2], own[3])), abs=1e-9)


def test_tp1_partial_plus_foreign_close_is_one_intervened_episode():
    own = [
        _t(1, "BUY", .1, 50000.0, True, ts=1000),
        _t(2, "SELL", .04, 50500.0, True, ts=2000),   # TP1
    ]
    foreign = [_t(3, "SELL", .06, 50100.0, False, ts=3000)]
    led = el.build_ledger(own, foreign, venue_net=0.0)
    assert len(led["episodes"]) == 1
    ep = led["episodes"][0]
    expected = sum(_cash(t, t["qty"] * t["price"] * .0005) for t in (*own, *foreign))
    assert ep["intervened"] is True
    assert ep["result"] == pytest.approx(expected, abs=1e-9)
    assert ep["entry_qty"] == pytest.approx(.1, abs=1e-9)
    assert ep["exit_qty"] == pytest.approx(.1, abs=1e-9)


def test_own_entry_in_flight_with_a_foreign_fill_first_ends_adopted_and_intervened():
    own = [_t(2, "BUY", .1, 50000.0, True, ts=1010)]
    foreign = [_t(1, "BUY", .02, 49999.0, False, ts=1000)]
    led = el.build_ledger(own, foreign, venue_net=0.12)
    assert led["adopted_open"] is True
    assert led["intervened_active"] is True
    ep = led["open_episode"]
    assert ep["intervened"] is True
    assert led["foreign_open"] is None
