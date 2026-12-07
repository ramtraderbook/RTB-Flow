import asyncio
import json

from nautilus_trader.common.actor import Actor
from nautilus_trader.config import LoggingConfig, TradingNodeConfig
from nautilus_trader.live.node import TradingNode
from nautilus_trader.model.identifiers import TraderId

from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.live.tape_client import TapeClientConfig, TapeClientFactory, parse_aggtrade


def row(trade_id):
    return dict(agg_trade_id=trade_id, price=50000.0, quantity=0.01,
                timestamp=1700000000000 + trade_id, is_buyer_maker=False)


def run_node(ids, rest):
    instrument = make_instrument()
    received = []

    async def source():
        for trade_id in ids:
            yield row(trade_id)

    class Factory(TapeClientFactory):
        source_factory = staticmethod(source)
        rest_fetch = staticmethod(rest)
        client = None

        @classmethod
        def create(cls, *args, **kwargs):
            cls.client = super().create(*args, **kwargs)
            return cls.client

    class Probe(Actor):
        def on_start(self):
            self.subscribe_trade_ticks(instrument.id)

        def on_trade_tick(self, tick):
            received.append(str(tick.trade_id))

    async def run():
        node = TradingNode(config=TradingNodeConfig(
            trader_id=TraderId('TAPE-001'), logging=LoggingConfig(log_level='ERROR'),
            data_clients={'BINANCE': TapeClientConfig(last_replayed_id=10)},
            timeout_connection=2.0, timeout_disconnection=2.0, timeout_post_stop=0.1,
        ), loop=asyncio.get_running_loop())
        node.trader.add_actor(Probe())
        node.add_data_client_factory('BINANCE', Factory)
        node.build()
        task = asyncio.create_task(node.run_async())
        try:
            async with asyncio.timeout(5):
                while not Factory.client.state()['finished']:
                    await asyncio.sleep(0.01)
                await asyncio.sleep(0.05)
            state = Factory.client.state()
        finally:
            await node.stop_async()
            await task
        return node, state

    node, state = asyncio.run(run())
    node.dispose()
    return received, state


def test_offline_node_delivers_watermarked_tape_once_in_order():
    received, state = run_node((9, 10, 11, 11, 12, 13, 12), lambda _: [])
    assert received == ['11', '12', '13']
    assert state['dropped'] == 4
    assert not state['stale']


def test_gap_is_filled_before_buffered_live_trade():
    calls = []
    def rest(start):
        calls.append(start)
        return [row(12), row(13), row(14)]
    received, state = run_node((11, 14, 15), rest)
    assert received == ['11', '12', '13', '14', '15']
    assert calls == [12]
    assert not state['stale'] and state['next_expected'] == 16


def test_non_contiguous_rest_retries_then_stops_stale():
    calls = []
    def rest(start):
        calls.append(start)
        return [row(12), row(14)]
    received, state = run_node((11, 14, 15), rest)
    assert received == ['11']
    assert calls == [12, 12]
    assert state['stale'] and state['next_expected'] == 12
    assert state['error']


def test_parse_combined_ws_envelope():
    raw = json.dumps({'stream': 'btcusdt@aggTrade', 'data': {'a': 12, 'p': '50000.0', 'q': '0.010', 'T': 12345, 'm': True}})
    assert parse_aggtrade(raw) == dict(agg_trade_id=12, price=50000.0, quantity=0.01,
                                       timestamp=12345, is_buyer_maker=True)
