import asyncio
import json

import pytest

from backend_nautilus.live.feeds.funding_feed import start_funding_feed


class Actor:
    def __init__(self):
        self.events = []

    def seed_mark_events(self, events):
        self.events.extend(events)


@pytest.mark.parametrize('base', [None, 'wss://example.test/market/'])
def test_stream_mapping_drops_bad_events_and_stops(monkeypatch, base):
    if base is None:
        monkeypatch.delenv('RTB_BINANCE_FUTURES_MARKET_WS', raising=False)
    else:
        monkeypatch.setenv('RTB_BINANCE_FUTURES_MARKET_WS', base)
    async def run():
        actor = Actor()
        entered = asyncio.Event()
        urls = []
        class Socket:
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass
            def __aiter__(self):
                return self
            async def __anext__(self):
                if not hasattr(self, 'sent'):
                    self.sent = True
                    return json.dumps({'stream': 'btcusdt@markPrice@1s', 'data': {'e': 'markPriceUpdate', 's': 'BTCUSDT', 'E': 1800000, 'p': '100.0', 'r': '0.001', 'T': 28800000}})
                if not hasattr(self, 'bad'):
                    self.bad = True
                    return json.dumps({'s': 'BTCUSDT', 'r': '0.002', 'T': 28800000})
                if not hasattr(self, 'malformed'):
                    self.malformed = True
                    return '{'
                entered.set()
                await asyncio.Future()
        handle = start_funding_feed(actor, connect=lambda url: (urls.append(url), Socket())[1])
        await asyncio.wait_for(entered.wait(), 2)
        assert urls == [(base or 'wss://fstream.binance.com/market').rstrip('/') + '/stream?streams=btcusdt@markPrice@1s']
        assert handle.events == 1
        assert actor.events == [{'timestamp': 1800000, 'funding_rate': 0.001, 'next_funding_time': 28800000}]
        assert handle.missing_timestamps == 1
        assert handle.malformed == 1
        await handle.stop()
        assert handle.task.done()
    asyncio.run(run())
