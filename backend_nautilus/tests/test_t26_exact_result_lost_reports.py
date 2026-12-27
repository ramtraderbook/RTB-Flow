"""T26 (S20, S24): a lost report booked twice must still give the venue result.

A stop fill whose stream reports are lost is first repaired as a synthetic
position fill and later booked on its own order by an in-flight lookup with a
generated trade id.  The venue trades (journal / REST) also carry the real
numeric trade id of that same fill.  The episode ledger must book that fill
once, drop the synthetic stand-in, and leave rows, pnl_total and equity equal
to all venue trades with their real commissions.
"""
from __future__ import annotations

import pytest

from backend_nautilus.live import episode_ledger as el
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R8

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


def _venue_cash(v):
    return sum(
        (1 if o["S"] == "SELL" else -1) * q * px - q * px * .0005
        for _, _, o, q, px in v.trades
    )


def _booked(s):
    return sum(float(r.get("realized_pnl") or 0) for r in s.native_trade_history)


def _trade(tid, cid, order_id, side, qty, price, commission, *, synthetic=False):
    return {
        "trade_id": tid, "cid": cid, "order_id": order_id,
        "side": side, "qty": qty, "price": price,
        "commission": commission, "commission_currency": "USDT",
        "ts": 2000, "own": True, "synthetic": synthetic,
    }


@DIRS
def test_generated_fill_id_duplicate_of_a_venue_trade_is_booked_once(direction):
    """Smallest sequence: real venue trade id + generated UUID of the same fill."""
    buy, sell = ("BUY", "SELL") if direction == "LONG" else ("SELL", "BUY")
    entry = _trade("1", "EO-1", "101", buy, .1, 50000.0, 2.5)
    stop_real = _trade("2", "XO-2", "102", sell, .1, 50010.0, 2.5005)
    stop_generated = dict(
        stop_real, trade_id="60ece220-a2c7-5632-bcc4-99c9b6bcad06",
        commission=2.5 * 50010.0 / 50000.0, commission_imputed=True,
    )
    repair = _trade(
        "7aa35cbc-f498-5137-8f0e-a6263376b9fb", "RTB-RECON-POS-x", "RTB-RECON-x",
        buy, .1, 50010.0, 0.0, synthetic=True,
    )
    repair["own"] = False
    repair["commission_currency"] = None
    led = el.build_ledger(
        [entry, stop_real, stop_generated], [repair],
        venue_net=0.0, fee_rate=.00055,
        order_filled_qty={"102": .1},
    )
    expected = (
        (-.1 * 50000.0 - 2.5) if buy == "BUY" else (.1 * 50000.0 - 2.5)
    ) + (
        (.1 * 50010.0 - 2.5005) if sell == "SELL" else (-.1 * 50010.0 - 2.5005)
    )
    assert led["incomplete_reason"] is None
    assert len(led["episodes"]) == 1
    assert led["result_total"] == pytest.approx(expected, abs=1e-9)


@DIRS
def test_lost_stop_report_then_generated_fill_gives_the_venue_result(tmp_path, direction):
    """Minimal live sequence, LONG and SHORT, without the fuzz driver."""
    s, v = R8._make(
        tmp_path, direction, cool=10**7, eo="market",
        entry=[(5, .1)], lat=20, ack=20,
    )
    rec = s._live_mass_status_reconciler
    rec._exposure_interval_ms = 100_000.0
    # Every report of the stop order (acceptance, fill, FINISHED) is lost.
    stop_cids = set()
    real_algo = v.algo

    def capture_algo(o, X, dt=1):
        if o.get("algo"):
            stop_cids.add(o["c"])
        return real_algo(o, X, dt)

    v.algo = capture_algo
    v.drop = lambda m: (
        m.get("o", {}).get("c") in stop_cids
        or m.get("o", {}).get("caid") in stop_cids
    )
    D.tick(s, v, 1_000, 50_000.0)
    D.tick(s, v, 1_010, 50_000.0)
    s._last_signal_time.clear()
    s._bridge._adapter.set("ohlcv_close", 50_001.0)
    R8._run(s, v, 3_000, 50_000.0)
    sign = 1 if direction == "LONG" else -1
    px = 50_000.0 - sign * 300.0
    v.price(px)
    R8._run(s, v, 4_500, px)
    # First venue read: the stop is still in flight, so only the position is
    # repaired with a synthetic fill and the real venue trades enter the journal.
    rec._last_attempt_ms = 0.0
    rec._next_due_ms = 0.0
    R8._run(s, v, v.t + 500, px)
    # The in-flight lookup later books the lost stop on its own order with a
    # generated trade id (commission absent, imputed by the strategy).
    last = [0]

    def checks(t):
        if v.t >= 7_000 and v.t - last[0] >= 1_000:
            last[0] = v.t
            v.loop.create_task(v.ee._check_inflight_orders())
            for _ in range(10):
                v.pump()

    D.run(s, v, v.t, 15_000, px, 50, checks)
    # Next venue read reconciles the cached opposite position, and books the
    # real trade on the stop order (recording its real commission).
    for _ in range(2):
        rec.request_read()
        R8._run(s, v, v.t + 3_000, px)
    truth = _venue_cash(v)
    assert v.pos == 0
    assert s.live_episode_status()["incomplete"] is None
    assert s._sync_live_episode_state(force=True)["result_total"] == pytest.approx(
        truth, abs=.02,
    )
    assert _booked(s) == pytest.approx(truth, abs=.02)
    assert s._native_current_equity == pytest.approx(100_000.0 + truth, abs=.02)
    assert not D.problems(s, v), D.problems(s, v)


def test_journal_slice_of_a_booked_own_order_is_not_foreign(monkeypatch):
    """A journal slice read before its order id was mapped is still the bot's."""
    from backend_nautilus.signals import yaml_signal_strategy as y

    st = y.YAMLSignalStrategy.__new__(y.YAMLSignalStrategy)
    own_entry = _trade("1", "EO", "101", "BUY", .03, 50000.0, .75)
    own_exit = _trade("3", "XO", "102", "SELL", .1, 50010.0, 2.5005)
    journal_entry = _trade("2", "", "101", "BUY", .07, 50000.0, 1.75)
    journal_entry["own"] = False
    st.__dict__["_live_venue_trades"] = {"2": journal_entry}
    monkeypatch.setattr(y.YAMLSignalStrategy, "_native_external_fills", lambda self: [])
    monkeypatch.setattr(
        y.YAMLSignalStrategy, "_native_session_booked_fills",
        lambda self: [own_entry, own_exit],
    )
    monkeypatch.setattr(y.YAMLSignalStrategy, "_live_account_currency", lambda self: "USDT")
    monkeypatch.setattr(y.YAMLSignalStrategy, "_live_venue_net", lambda self: 0.0)
    monkeypatch.setattr(y.YAMLSignalStrategy, "_instrument_fee_rate", lambda self: .0005)
    monkeypatch.setattr(y.YAMLSignalStrategy, "_live_base_currency", lambda self: None)
    led = st._live_episode_ledger()
    assert led["incomplete_reason"] is None
    assert len(led["episodes"]) == 1
    episode = led["episodes"][0]
    assert episode["intervened"] is False
    assert episode["entry_qty"] == pytest.approx(.1)
    expected = (
        -.1 * 50000.0 - .75 - 1.75 + .1 * 50010.0 - 2.5005
    )
    assert episode["result"] == pytest.approx(expected, abs=1e-9)


def test_episode_rows_sharing_an_entry_order_are_kept_by_exit(monkeypatch):
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

    def ep(entry_side, exit_cid, exit_oid, entry_ts, exit_ts):
        return {
            "entry_side": entry_side, "own": True, "intervened": False,
            "opened_ts": entry_ts, "closed_ts": exit_ts, "result": -1.0,
            "trades": [
                {"own": True, "side": entry_side, "cid": "E", "order_id": "1",
                 "trade_id": str(entry_ts), "qty": .1, "price": 50000.0,
                 "commission_account": .5, "ts": entry_ts},
                {"own": True, "side": "BUY" if entry_side == "SELL" else "SELL",
                 "cid": exit_cid, "order_id": exit_oid,
                 "trade_id": str(exit_ts), "qty": .1, "price": 50000.0,
                 "commission_account": .5, "ts": exit_ts},
            ],
        }
    ep1 = ep("SELL", "X1", "2", 1, 2)
    ep2 = ep("SELL", "X2", "3", 3, 4)
    row1 = {
        "id": 10, "entry_client_order_id": "E", "entry_order_id": "1",
        "exit_client_order_id": "X1", "exit_order_id": "2", "entry_time": 1,
    }
    row2 = {
        "id": 11, "entry_client_order_id": "E", "entry_order_id": "1",
        "exit_client_order_id": "X2", "exit_order_id": "3", "entry_time": 3,
    }
    rows, _counter, _prev = YAMLSignalStrategy._project_episode_rows(
        [ep1, ep2], [row1, row2], next_id=11,
    )
    assert [r["exit_client_order_id"] for r in rows] == ["X1", "X2"]
    assert [r["id"] for r in rows] == [10, 11]
    assert sum(r["realized_pnl"] for r in rows) == pytest.approx(-2.0)


def test_episode_reconciliation_aligns_row_quantities(monkeypatch):
    from backend_nautilus.signals import yaml_signal_strategy as y

    st = y.YAMLSignalStrategy.__new__(y.YAMLSignalStrategy)
    row_a = {
        "id": 7, "status": "CLOSED", "realized_pnl": -2.7382784,
        "entry_quantity": .06, "exit_fill_quantity": .06,
        "entry_price": 49986.3, "exit_price": 49996.6, "exit_fee": 2.7382784,
        "entry_client_order_id": "E", "entry_order_id": "1",
        "exit_client_order_id": "X1", "exit_order_id": "2",
        "intervened": True,
    }
    row_b = {
        "id": 8, "status": "CLOSED", "realized_pnl": -23.7051376,
        "entry_quantity": .14, "exit_fill_quantity": .14,
        "entry_price": 50001.42, "exit_price": 50007.9, "exit_fee": 0.0,
        "entry_client_order_id": "E", "entry_order_id": "1",
        "exit_client_order_id": None, "exit_order_id": None,
    }
    ep = {
        "index": 7, "own": True, "intervened": False, "incomplete": False,
        "entry_side": "BUY", "entry_qty": .1, "exit_qty": .1,
        "result": -26.443416, "trades": [
            {"own": True, "side": "BUY", "cid": "E", "order_id": "1", "qty": .03, "price": 49986.3, "commission_account": .749795},
            {"own": True, "side": "BUY", "cid": "E", "order_id": "1", "qty": .07, "price": 50007.9, "commission_account": 1.750277},
            {"own": True, "side": "SELL", "cid": "X1", "order_id": "2", "qty": .03, "price": 49996.6, "commission_account": .749949, "close_order": True},
            {"own": True, "side": "SELL", "cid": "X2", "order_id": "3", "qty": .07, "price": 49697.0, "commission_account": 1.739395, "close_order": True},
        ],
    }
    ledger = {
        "episodes": [ep], "open_episode": None, "incomplete_reason": None,
        "adopted_open": False, "intervened_active": False, "venue_net": 0.0,
    }
    st.__dict__.update({
        "native_trade_history": [row_a, row_b],
        "_native_trade_counter": 8,
        "_instrument_id": None, "portfolio": None,
        "_native_result_incomplete_reason": None,
        "_native_current_equity": 100000.0, "_native_session_start_equity": 100000.0,
    })
    monkeypatch.setattr(y, "_live_intrabar_active", lambda self: True)
    monkeypatch.setattr(
        y.YAMLSignalStrategy, "_sync_live_episode_state",
        lambda self, force=False: ledger,
    )
    monkeypatch.setattr(
        y.YAMLSignalStrategy, "_native_equity_follows_rows",
        lambda self, position, force=False: None,
    )
    y.YAMLSignalStrategy._reconcile_native_ledger_on_close(st, {"ts_event": 0})
    rows = st.native_trade_history
    # X1 and X2 are both closes of the bot: one exit leg, one row (S24).
    assert len(rows) == 1
    assert sum(r["entry_quantity"] for r in rows) == pytest.approx(.1)
    assert sum(r["exit_fill_quantity"] for r in rows) == pytest.approx(.1)
    assert rows[0]["exit_client_order_ids"] == ["X1", "X2"]
    assert sum(r["realized_pnl"] for r in rows) == pytest.approx(-26.443416)
    assert not any(r.get("intervened") for r in rows)


def test_truth_close_retry_does_not_hide_the_position_difference(tmp_path):
    from decimal import Decimal
    from types import SimpleNamespace

    from nautilus_trader.model.enums import OrderSide

    s, v = R8._make(tmp_path, "LONG", cool=10**7)
    rec = s._live_mass_status_reconciler
    now = float(D.B + v.t)
    rec._order_activity_ms["truth"] = now - 100.0
    order = SimpleNamespace(
        side=OrderSide.BUY, leaves_qty=Decimal("0.02"), order_type=None,
        tags=["RTB-LEG:truth_close"],
    )
    assert rec._in_flight_explains_position({"truth"}, {"truth": order}, .02, now) is False
    order.tags = []
    assert rec._in_flight_explains_position({"truth"}, {"truth": order}, .02, now) is True


def test_intervened_episode_aligns_row_quantities_to_all_venue_trades(monkeypatch):
    from backend_nautilus.signals import yaml_signal_strategy as y

    st = y.YAMLSignalStrategy.__new__(y.YAMLSignalStrategy)
    row = {
        "id": 1, "status": "CLOSED", "realized_pnl": -11.419563,
        "entry_quantity": .1, "exit_fill_quantity": .1,
        "entry_price": 50000.0, "exit_price": 49957.1, "exit_fee": 2.997426,
        "entry_client_order_id": "E", "entry_order_id": "1",
        "exit_client_order_id": "X1", "exit_order_id": "2",
        "intervened": False,
    }
    ep = {
        "index": 1, "own": True, "foreign": True, "intervened": True,
        "incomplete": False, "entry_side": "BUY", "entry_qty": .12, "exit_qty": .12,
        "result": -11.419563, "trades": [
            {"own": True, "side": "BUY", "cid": "E", "order_id": "1", "qty": .1, "price": 50000.0, "commission_account": 2.5},
            {"own": False, "side": "BUY", "cid": "", "order_id": "3", "qty": .02, "price": 50013.7, "commission_account": .500137},
            {"own": True, "side": "SELL", "cid": "X1", "order_id": "2", "qty": .1, "price": 49957.1, "commission_account": 2.497855},
            {"own": True, "side": "SELL", "cid": "X2", "order_id": "4", "qty": .02, "price": 49957.1, "commission_account": .499571},
        ],
    }
    ledger = {
        "episodes": [ep], "open_episode": None, "incomplete_reason": None,
        "adopted_open": False, "intervened_active": False, "venue_net": 0.0,
    }
    st.__dict__.update({
        "native_trade_history": [row], "_native_trade_counter": 1,
        "_instrument_id": None, "portfolio": None,
        "_native_result_incomplete_reason": None,
        "_native_current_equity": 100000.0, "_native_session_start_equity": 100000.0,
    })
    monkeypatch.setattr(y, "_live_intrabar_active", lambda self: True)
    monkeypatch.setattr(
        y.YAMLSignalStrategy, "_sync_live_episode_state",
        lambda self, force=False: ledger,
    )
    monkeypatch.setattr(
        y.YAMLSignalStrategy, "_native_equity_follows_rows",
        lambda self, position, force=False: None,
    )
    y.YAMLSignalStrategy._reconcile_native_ledger_on_close(st, {"ts_event": 0})
    rows = st.native_trade_history
    assert sum(r["entry_quantity"] for r in rows) == pytest.approx(.12)
    assert sum(r["exit_fill_quantity"] for r in rows) == pytest.approx(.12)
    assert all(r["intervened"] is True for r in rows)
    assert sum(r["realized_pnl"] for r in rows) == pytest.approx(-11.419563)
