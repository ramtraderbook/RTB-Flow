import asyncio
import json

import pytest

from backend_nautilus.live.feeds.liquidation_feed import start_liquidation_feed


class Actor:
    def __init__(self):
        self.events = []

    def inject_liquidation_live(self, event):
        self.events.append(event)


@pytest.mark.parametrize('base', [None, 'wss://example.test/market/'])
def test_mapping_bad_payloads_and_stop(monkeypatch, base):
    if base is None:
        monkeypatch.delenv('RTB_BINANCE_FUTURES_MARKET_WS', raising=False)
    else:
        monkeypatch.setenv('RTB_BINANCE_FUTURES_MARKET_WS', base)
    async def run():
        actor = Actor()
        entered = asyncio.Event()
        urls = []
        payloads = [
            {'stream': 'btcusdt@forceOrder', 'data': {'e': 'forceOrder', 'E': 1100, 'o': {'s': 'BTCUSDT', 'T': 1000, 'ap': '101.5', 'q': '0.25', 'S': 'SELL', 'o': 'LIMIT'}}},
            {'e': 'forceOrder', 'E': 1200, 'o': {'s': 'BTCUSDT', 'ap': '102', 'q': '1', 'S': 'BUY'}},
            {'e': 'forceOrder', 'o': {'s': 'BTCUSDT', 'ap': '102', 'q': '1', 'S': 'BUY'}},
            '{',
            {'e': 'forceOrder', 'E': 1300, 'o': {'s': 'BTCUSDT', 'ap': 'NaN', 'q': '1', 'S': 'BUY'}},
        ]
        class Socket:
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass
            def __aiter__(self):
                return self
            async def __anext__(self):
                if payloads:
                    item = payloads.pop(0)
                    return item if isinstance(item, str) else json.dumps(item)
                entered.set()
                await asyncio.Future()
        def connect(url):
            urls.append(url)
            return Socket()
        handle = start_liquidation_feed(actor, connect=connect)
        await asyncio.wait_for(entered.wait(), 2)
        assert urls == [(base or 'wss://fstream.binance.com/market').rstrip('/') + '/stream?streams=btcusdt@forceOrder']
        assert handle.events == 2
        assert actor.events == [
            {'timestamp': 1000, 'price': 101.5, 'quantity': 0.25, 'side': 'SELL'},
            {'timestamp': 1200, 'price': 102.0, 'quantity': 1.0, 'side': 'BUY'},
        ]
        assert handle.missing_timestamps == 1
        assert handle.malformed == 2
        await handle.stop()
        assert handle.task.done()
    asyncio.run(run())
