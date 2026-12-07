import asyncio

from nautilus_trader.common.actor import Actor
from nautilus_trader.config import LoggingConfig, TradingNodeConfig
from nautilus_trader.live.node import TradingNode
from nautilus_trader.model.identifiers import TraderId

from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.live.tape_client import TapeClientConfig, TapeClientFactory


def test_offline_node_delivers_watermarked_tape_once_in_order():
    instrument = make_instrument()
    received = []

    async def source():
        for trade_id in (9, 10, 11, 11, 12, 13, 12):
            yield dict(agg_trade_id=trade_id, price=50000.0, quantity=0.01,
                       timestamp=1700000000000 + trade_id, is_buyer_maker=False)

    class Factory(TapeClientFactory):
        source_factory = staticmethod(source)

    class Probe(Actor):
        def on_start(self):
            self.subscribe_trade_ticks(instrument.id)

        def on_trade_tick(self, tick):
            received.append(str(tick.trade_id))

    async def run():
        loop = asyncio.get_running_loop()
        node = TradingNode(config=TradingNodeConfig(
            trader_id=TraderId('TAPE-001'), logging=LoggingConfig(log_level='ERROR'),
            data_clients={'BINANCE': TapeClientConfig(last_replayed_id=10)},
            timeout_connection=2.0, timeout_disconnection=2.0, timeout_post_stop=0.1,
        ), loop=loop)
        node.trader.add_actor(Probe())
        node.add_data_client_factory('BINANCE', Factory)
        node.build()
        task = asyncio.create_task(node.run_async())
        try:
            async with asyncio.timeout(5):
                while len(received) < 3:
                    await asyncio.sleep(0.01)
            await asyncio.sleep(0.05)
        finally:
            await node.stop_async()
            await task
        return node

    node = asyncio.run(run())
    node.dispose()
    assert received == ['11', '12', '13']
