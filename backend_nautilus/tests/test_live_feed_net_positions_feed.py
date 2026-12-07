import asyncio

from backend_nautilus.live.feeds.net_positions_feed import start_net_positions_feed


class Actor:
    def __init__(self):
        self.events = []

    def inject_net_live(self, event):
        self.events.append(event)


def test_poll_mapping_rejections_and_stop():
    async def run():
        actor = Actor()
        entered = asyncio.Event()
        calls = []

        class Response:
            def raise_for_status(self):
                pass

            def json(self):
                return [{'symbol': 'BTCUSDT', 'timestamp': 1234567,
                         'longAccount': '0.6', 'shortAccount': '0.4',
                         'longShortRatio': '1.5'}]

        class Client:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def get(self, url, *, params):
                calls.append((url, params))
                entered.set()
                return Response()

        handle = start_net_positions_feed(actor, client_factory=Client)
        await asyncio.wait_for(entered.wait(), 2)
        await asyncio.sleep(0)
        assert calls == [('https://fapi.binance.com/futures/data/topLongShortPositionRatio',
                          {'symbol': 'BTCUSDT', 'period': '5m', 'limit': 1})]
        assert actor.events == [{'timestamp': 1234567, 'longAccount': 0.6,
                                 'shortAccount': 0.4, 'longShortRatio': 1.5}]
        handle._consume([{'longAccount': '0.6', 'shortAccount': '0.4', 'longShortRatio': '1.5'}])
        for bad in (None, {}, [None], [{'timestamp': 9}], [{'timestamp': 9, 'longAccount': 'nan', 'shortAccount': '0.4', 'longShortRatio': '1'}]):
            handle._consume(bad)
        assert handle.missing_timestamps == 1
        assert handle.malformed == 5
        assert len(actor.events) == 1
        await handle.stop()
        assert handle.task.done()
    asyncio.run(run())
