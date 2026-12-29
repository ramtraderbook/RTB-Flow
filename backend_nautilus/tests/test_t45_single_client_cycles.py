"""Run5: one RTB exec client for bar_close MARKET and maker cycles."""
from __future__ import annotations

import pytest
from nautilus_trader.model.identifiers import ClientOrderId

from backend_nautilus.live import position_net as PN
from backend_nautilus.signals.execution_config import ExecutionConfig
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R8
from backend_nautilus.tests.test_t38_position_net import NetVenue

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


def _session(tmp_path, direction, monkeypatch, *, eo="market", entry=None,
             maker=False, brackets=True):
    from backend_nautilus.tests import test_intrabar_partial_entries as H

    original, D.Venue = D.Venue, NetVenue
    build = H._build
    monkeypatch.setattr(
        H, "_build", lambda *a, **k: build(*a, **{**k, "mode": "bar_close"}),
    )
    try:
        s, v = D.make(tmp_path, direction, eo=eo, entry=entry)
    finally:
        D.Venue = original
    v.sign = 1 if direction == "LONG" else -1
    s._native_bracket_exits = brackets
    if maker:
        for spec in s._strategies.values():
            spec.execution = ExecutionConfig(
                entry_order="limit", entry_offset_bps=1.0,
                entry_timeout_seconds=10,
            )
    PN.install_position_net(s, v.client, v.loop)
    assert type(v.client).__name__ == "RTBBinanceFuturesExecutionClient"
    D.tick(s, v, 1_000, 50_000.0)
    s._bridge._adapter.set("ohlcv_close", 50_000.0)
    s._evaluate(float(D.B + v.t))
    v.pump()
    return s, v


def _order_by_tag(s, tag):
    return next(
        o for o in s.cache.orders()
        if tag in [str(t) for t in (o.tags or ())]
        and not getattr(o, "is_closed", False)
    )


def _venue_order(v, cid):
    return v.o[str(cid)]


@DIRS
def test_bar_close_market_accept_event_fill_stop_fired(tmp_path, direction, monkeypatch):
    s, v = _session(tmp_path, direction, monkeypatch, eo="market", entry=[(5, 0.1)])
    R8._run(s, v, v.t + 1_500, 50_000.0)
    assert v.pos == pytest.approx(v.sign * 0.1)
    entry = next(o for o in v.o.values() if not o["r"])
    entry_order = v.cache.order(ClientOrderId(entry["c"]))
    assert entry_order is not None and entry_order.status.name == "FILLED"
    assert s._native_open_trade is not None
    stop = _order_by_tag(s, "RTB-LEG:stop_loss")
    assert float(stop.quantity) == pytest.approx(0.1)
    stop_v = _venue_order(v, stop.client_order_id)
    assert stop_v["live"]
    # Stop fired: price crosses the trigger; custom client books the ALGO fill once.
    v.price(stop_v["sp"] - v.sign * 50.0)
    R8._run(s, v, v.t + 1_500, v.px)
    assert v.pos == 0
    assert s._current_position is None
    assert [r["exit_reason"] for r in s.native_trade_history] == ["stop_loss"]
    assert not v.nets()
    assert s._live_position_net.state == "none"


@DIRS
def test_bar_close_market_fill_by_query_partial_target_and_close(tmp_path, direction, monkeypatch):
    s, v = _session(tmp_path, direction, monkeypatch, eo="market", entry=[(5, 0.1)])
    v.drop = lambda m: m.get("e") == "ORDER_TRADE_UPDATE"
    R8._run(s, v, v.t + 2_500, 50_000.0)
    assert v.pos == pytest.approx(v.sign * 0.1)
    assert s._native_open_trade is not None
    v.drop = None  # the stream is back for the rest of the cycle
    # Partial target: fill part of TP1.
    tp1 = _order_by_tag(s, "RTB-LEG:take_profit_1")
    v.fill(_venue_order(v, tp1.client_order_id), 0.02)
    R8._run(s, v, v.t + 100, 50_000.0)
    assert abs(v.pos) == pytest.approx(0.08)
    # Full target: fill TP2.
    tp2 = _order_by_tag(s, "RTB-LEG:take_profit_2")
    v.fill(_venue_order(v, tp2.client_order_id), float(tp2.quantity))
    R8._run(s, v, v.t + 100, 50_000.0)
    assert abs(v.pos) == pytest.approx(0.03)
    # Close the remainder at the end.
    s._submit_native_exit(D.ExitSignal("max_hold_time", v.px), v.px, D.B + v.t)
    R8._run(s, v, v.t + 1_000, v.px)
    assert v.pos == 0
    assert s._native_open_trade is None or s._native_open_trade.get("status") != "OPEN"
    assert not v.nets()


@DIRS
def test_maker_limit_accept_event_fill_partial_target_cancel(tmp_path, direction, monkeypatch):
    s, v = _session(
        tmp_path, direction, monkeypatch, entry=[(50, 0.1)], maker=True,
    )
    R8._run(s, v, v.t + 1_000, 50_000.0)
    assert v.pos == pytest.approx(v.sign * 0.1)
    entry = next(o for o in v.o.values() if not o["r"])
    entry_order = v.cache.order(ClientOrderId(entry["c"]))
    assert entry_order is not None and entry_order.status.name == "FILLED"
    assert _order_by_tag(s, "RTB-LEG:stop_loss").quantity.as_double() == pytest.approx(0.1)
    tp1 = _order_by_tag(s, "RTB-LEG:take_profit_1")
    v.fill(_venue_order(v, tp1.client_order_id), 0.02)
    R8._run(s, v, v.t + 100, 50_000.0)
    assert abs(v.pos) == pytest.approx(0.08)
    # Cancel a resting target through the custom client.
    tp2 = _order_by_tag(s, "RTB-LEG:take_profit_2")
    s.cancel_order(tp2)
    R8._run(s, v, v.t + 100, 50_000.0)
    assert not _venue_order(v, tp2.client_order_id)["live"]
    assert v.cache.order(ClientOrderId(str(tp2.client_order_id))).is_closed


@DIRS
def test_maker_limit_fill_by_query_and_close_at_end(tmp_path, direction, monkeypatch):
    s, v = _session(tmp_path, direction, monkeypatch, entry=[(5, 0.1)], maker=True)
    v.drop = lambda m: m.get("e") == "ORDER_TRADE_UPDATE"
    R8._run(s, v, v.t + 2_500, 50_000.0)
    assert v.pos == pytest.approx(v.sign * 0.1)
    assert s._native_open_trade is not None
    assert _order_by_tag(s, "RTB-LEG:stop_loss") is not None
    v.drop = None  # the stream is back for the close
    # Close at the end of the session.
    s.close_all_positions(s._instrument_id)
    R8._run(s, v, v.t + 1_000, v.px)
    assert v.pos == 0
    assert not [o for o in v.o.values() if o["live"]]
