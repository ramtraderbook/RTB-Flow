"""T39 - exit reason of a never-moved stop, and paper fees after instrument loads."""
from __future__ import annotations

import pytest

from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests.test_t21_trailing_and_exit import _configure_trailing


def _closed(s):
    return [r for r in s.native_trade_history if r.get("status") == "CLOSED"]


def _trailed_first_trade(tmp_path, direction):
    s, v = D.make(tmp_path, direction, cool=1)
    sign = 1 if direction == "LONG" else -1
    _configure_trailing(s, "breakeven", activation_rr=0.1)
    D.enter(s, v, 1_000)
    D.run(s, v, 1_010, 2_000, 50_000.0, 50)
    for k in range(1, 21):
        D.tick(s, v, 2_000 + k * 100, 50_000.0 + sign * 15.0 * k)
    for k in range(1, 20):
        v.run_to(4_000 + k * 100)
        v.pump()
    D.tick(s, v, v.t + 100, 50_000.0 - sign * 100.0)
    D.run(s, v, v.t, v.t + 1_000, 50_000.0 - sign * 100.0, 50)
    assert [r["exit_reason"] for r in _closed(s)] == ["trailing_stop"], _closed(s)
    D.run(s, v, v.t, v.t + 3_000, 50_000.0, 100)
    return s, v, sign


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
@pytest.mark.parametrize("case", ["full", "partial", "lost_reports", "refused_move"])
def test_initial_stop_after_a_trailed_trade_is_stop_loss(tmp_path, direction, case):
    s, v, sign = _trailed_first_trade(tmp_path, direction)
    if case != "refused_move":
        _configure_trailing(s, "breakeven", activation_rr=100.0)
    if case == "partial":
        v.entry_plan = [(5, 0.001)]
    if case == "lost_reports":
        v.drop = lambda m: m.get("e") == "ORDER_TRADE_UPDATE" and not m["o"]["R"]
    t = v.t + 100
    s._bridge._adapter.set("ohlcv_close", 50_010.0)
    D.tick(s, v, t, 50_000.0)
    D.tick(s, v, t + 10, 50_000.0)
    D.run(s, v, t + 10, t + 8_000, 50_000.0, 100)
    v.drop = None
    assert abs(v.pos) > 0, v.log
    if case == "refused_move":
        v.fail["stop"] = lambda _cid: D.err(-1008, "overloaded")
        start = v.t
        for k in range(1, 21):
            D.tick(s, v, start + k * 100, 50_000.0 + sign * 15.0 * k)
        assert v.req["stop"] >= 3, v.reqt
    gap = 50_000.0 - sign * 400.0
    D.tick(s, v, v.t + 100, gap)
    D.run(s, v, v.t, v.t + 3_000, gap, 50)
    assert v.pos == 0, v.hist
    assert [r["exit_reason"] for r in _closed(s)] == ["trailing_stop", "stop_loss"], _closed(s)


def test_paper_keeps_configured_fees_after_instrument_loads_and_reloads():
    import logging
    from decimal import Decimal
    from types import SimpleNamespace

    from nautilus_trader.common.providers import InstrumentProvider

    from backend_nautilus.data.catalog_helpers import INSTRUMENT_ID, make_instrument
    from backend_nautilus.live.paper_fees import pin_paper_fees

    venue_tier_0 = make_instrument(taker_fee=0.0005, maker_fee=0.0002)
    provider = InstrumentProvider()
    node = SimpleNamespace(kernel=SimpleNamespace(data_engine=SimpleNamespace(
        _clients={"BINANCE": SimpleNamespace(_instrument_provider=provider)})))
    assert pin_paper_fees(node, 0.0002, 0.00055, logging.getLogger(__name__)) == 1
    for _load in range(2):
        provider.add_bulk([venue_tier_0])
        loaded = provider.find(INSTRUMENT_ID)
        assert loaded.taker_fee == Decimal("0.00055")
        assert loaded.maker_fee == Decimal("0.0002")
        assert loaded.price_increment == venue_tier_0.price_increment


def test_a_built_node_exposes_the_provider_that_loads_instruments():
    import asyncio
    import logging

    from nautilus_trader.adapters.binance.common.enums import BinanceAccountType
    from nautilus_trader.adapters.binance.config import BinanceDataClientConfig
    from nautilus_trader.adapters.binance.factories import BinanceLiveDataClientFactory
    from nautilus_trader.config import LoggingConfig, TradingNodeConfig
    from nautilus_trader.live.node import TradingNode

    from backend_nautilus.live.paper_fees import pin_paper_fees

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    node = TradingNode(loop=loop, config=TradingNodeConfig(
        logging=LoggingConfig(bypass_logging=True),
        data_clients={"BINANCE": BinanceDataClientConfig(
            account_type=BinanceAccountType.USDT_FUTURES,
            base_url_http="http://127.0.0.1:1", base_url_ws="ws://127.0.0.1:1")},
    ))
    node.add_data_client_factory("BINANCE", BinanceLiveDataClientFactory)
    node.build()
    provider = next(iter(node.kernel.data_engine._clients.values()), None)
    try:
        assert pin_paper_fees(node, 0.0002, 0.00055, logging.getLogger(__name__)) == 1
    finally:
        if provider is not None:
            provider._instrument_provider.__dict__.pop("add", None)
        node.dispose()
