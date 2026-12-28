"""T43 exact adapter millis_to_nanos — live exchange timestamps without float loss."""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import msgspec
import pytest

from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.live.exact_time import (
    exact_millis_to_nanos,
    install_exact_binance_millis_to_nanos,
)
from backend_nautilus.live.tick_bar_builder import TickBarBuilder
from nautilus_trader.adapters.binance.common.enums import BinanceEnumParser
from nautilus_trader.adapters.binance.common.schemas.market import (
    BinanceAggregatedTradeMsg,
    BinanceCandlestickMsg,
    BinanceQuoteMsg,
)
from nautilus_trader.adapters.binance.futures.schemas.market import (
    BinanceFuturesMarkPriceMsg,
)

IID = make_instrument().id
ENUM_PARSER = BinanceEnumParser()
AGG_DECODER = msgspec.json.Decoder(BinanceAggregatedTradeMsg)
QUOTE_DECODER = msgspec.json.Decoder(BinanceQuoteMsg)
MARK_DECODER = msgspec.json.Decoder(BinanceFuturesMarkPriceMsg)
KLINE_DECODER = msgspec.json.Decoder(BinanceCandlestickMsg)


def _agg_raw(ms: int, i: int = 1) -> bytes:
    return json.dumps({
        "stream": "btcusdt@aggTrade",
        "data": {
            "e": "aggTrade", "E": ms, "s": "BTCUSDT", "a": i,
            "p": "48094.3", "q": "0.085", "f": i, "l": i, "T": ms, "m": False,
        },
    }).encode()


def _quote_raw(ms: int) -> bytes:
    return json.dumps({
        "stream": "btcusdt@bookTicker",
        "data": {
            "e": "bookTicker", "u": 1, "s": "BTCUSDT",
            "b": "48094.3", "B": "1.0", "a": "48094.4", "A": "1.0",
            "T": ms, "E": ms,
        },
    }).encode()


def _mark_raw(ms: int) -> bytes:
    return json.dumps({
        "stream": "btcusdt@markPrice@1s",
        "data": {
            "e": "markPriceUpdate", "E": ms, "s": "BTCUSDT",
            "p": "48094.3", "i": "48094.0", "P": "48094.3", "r": "0.0001",
            "T": ms + 1000,
        },
    }).encode()


def _kline_raw(close_ms: int) -> bytes:
    return json.dumps({
        "stream": "btcusdt@kline_5m",
        "data": {
            "e": "kline", "E": close_ms, "s": "BTCUSDT",
            "k": {
                "t": close_ms - 299_999, "T": close_ms, "s": "BTCUSDT", "i": "5m",
                "f": 1, "L": 1, "o": "48094.3", "c": "48094.3",
                "h": "48095.0", "l": "48094.0", "v": "1.0", "n": 1,
                "x": True, "q": "48094.3", "V": "1.0", "Q": "48094.3", "B": "0",
            },
        },
    }).encode()


def _parsed_events(ms: int):
    trade = AGG_DECODER.decode(_agg_raw(ms, ms)).data.parse_to_trade_tick(
        IID, ts_init=7,
    )
    quote = QUOTE_DECODER.decode(_quote_raw(ms)).data.parse_to_quote_tick(
        IID, ts_init=7,
    )
    mark = MARK_DECODER.decode(_mark_raw(ms)).data.parse_to_binance_futures_mark_price_update(
        IID, ts_init=7,
    )
    close_ms = ms
    bar = KLINE_DECODER.decode(_kline_raw(close_ms)).data.k.parse_to_binance_bar(
        IID, ENUM_PARSER, ts_init=7,
    )
    return trade, quote, mark, bar


def test_exact_millis_supports_whole_and_decimal_milliseconds():
    assert exact_millis_to_nanos(1798443329413) == 1798443329413 * 1_000_000
    assert exact_millis_to_nanos(0) == 0
    assert exact_millis_to_nanos(1.5) == 1_500_000
    assert exact_millis_to_nanos(-1) == -1_000_000
    assert exact_millis_to_nanos(1.0000005) == 1_000_001


def test_install_is_idempotent_and_keeps_core_function_untouched():
    from nautilus_trader.core import datetime as core_dt

    core_before = core_dt.millis_to_nanos
    install_exact_binance_millis_to_nanos()
    first = core_before(1798443329413)
    assert first != 1798443329413 * 1_000_000  # library float function unchanged
    install_exact_binance_millis_to_nanos()
    assert core_dt.millis_to_nanos is core_before


def test_missing_module_name_warns_once_and_does_not_raise(monkeypatch, caplog):
    import backend_nautilus.live.exact_time as et

    fake = SimpleNamespace(not_millis_to_nanos=1)
    monkeypatch.setitem(__import__("sys").modules, "fake.binance.market", fake)
    monkeypatch.setattr(et, "_INSTALLED", set())
    monkeypatch.setattr(et, "_WARNED", set())
    with caplog.at_level(logging.WARNING, logger="live.exact_time"):
        assert et._install_module("fake.binance.market") is False
        assert et._install_module("fake.binance.market") is False
    warnings = [r for r in caplog.records if "millis_to_nanos" in r.getMessage()]
    assert len(warnings) == 1


def test_adapter_parsers_keep_exact_ts_event_for_10000_consecutive_ms():
    install_exact_binance_millis_to_nanos()
    start_ms = 1798443329001
    for ms in range(start_ms, start_ms + 10_000):
        trade, quote, mark, bar = _parsed_events(ms)
        exact = ms * 1_000_000
        assert trade.ts_event == exact
        assert quote.ts_event == exact
        assert mark.ts_event == exact
        assert mark.next_funding_ns == (ms + 1000) * 1_000_000
        assert bar.ts_event == exact


def test_trade_at_exact_5am_boundary_lands_in_bar_starting_there():
    import datetime as _dt

    install_exact_binance_millis_to_nanos()
    # Literal 05:00:00.000 UTC, a 5-minute bar boundary (whole second).
    boundary = int(_dt.datetime(
        2026, 12, 28, 5, 0, 0, tzinfo=_dt.timezone.utc,
    ).timestamp() * 1000)
    assert boundary % 300_000 == 0
    tick = AGG_DECODER.decode(_agg_raw(boundary)).data.parse_to_trade_tick(IID)
    assert tick.ts_event == boundary * 1_000_000
    period_ns = 300_000 * 1_000_000
    bar_start_ns = (tick.ts_event // period_ns) * period_ns
    assert bar_start_ns == boundary * 1_000_000
    assert (boundary - 1) * 1_000_000 < tick.ts_event < (boundary + 300_000) * 1_000_000


def test_non_whole_second_bug_would_move_trade_to_previous_grid():
    install_exact_binance_millis_to_nanos()
    # 1798443329001 has ms residue 1: the old float conversion returned
    # 1798443329000_999936, whose //1_000_000 is 1798443329000 (-1 ms), moving
    # the trade from the 9100 depth boundary to the 9000 one.  Exact time keeps
    # it at 9001 (next 100 ms boundary is 9100).
    ms = 1798443329001
    tick = AGG_DECODER.decode(_agg_raw(ms)).data.parse_to_trade_tick(IID)
    assert tick.ts_event == ms * 1_000_000
    exact_ms = tick.ts_event // 1_000_000
    assert exact_ms == ms
    assert ((exact_ms + 99) // 100) * 100 == 1798443329100
    assert (((ms - 1) + 99) // 100) * 100 == 1798443329000
