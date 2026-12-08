import asyncio
import json
from decimal import Decimal

import pandas as pd
import pytest

from nautilus_trader.common.actor import Actor
from nautilus_trader.common.providers import InstrumentProvider
from nautilus_trader.config import LoggingConfig, TradingNodeConfig
from nautilus_trader.live.node import TradingNode
from nautilus_trader.model.identifiers import TraderId

from backend_nautilus.data.catalog_helpers import (BarCarry, bar_types_for, bars_from_df, make_instrument)
from nautilus_trader.backtest.config import BacktestEngineConfig
from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AccountType, AggressorSide, OmsType
from nautilus_trader.model.identifiers import ClientId, TradeId, Venue
from nautilus_trader.model.objects import Money
from backend_nautilus.live.tape_client import TapeClientConfig, TapeClientFactory, parse_aggtrade


def row(trade_id):
    return dict(agg_trade_id=trade_id, price=50000.0, quantity=0.01,
                timestamp=1700000000000 + trade_id, is_buyer_maker=False)


def run_node(ids, rest, recorder=None):
    instrument = make_instrument()
    received = []

    async def source():
        for trade_id in ids:
            yield row(trade_id)

    class Factory(TapeClientFactory):
        source_factory = staticmethod(source)
        rest_fetch = staticmethod(rest)
        recorder_callback = recorder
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


@pytest.mark.parametrize('release', [True, False])
def test_release_gate_blocks_then_flushes_ordered(release):
    instrument = make_instrument()
    received = []
    bars = []
    async def source():
        yield row(11)
        later = row(13)
        later['timestamp'] += 600000
        yield later
    class Factory(TapeClientFactory):
        source_factory = staticmethod(source)
        rest_fetch = staticmethod(lambda start: [row(12)])
        client = None
        @classmethod
        def create(cls, *args, **kwargs):
            cls.client = super().create(*args, **kwargs)
            return cls.client
    class Probe(Actor):
        def on_start(self):
            self.subscribe_trade_ticks(instrument.id)
            self.subscribe_bars(bar_types_for(instrument)[0])
        def on_trade_tick(self, tick): received.append(str(tick.trade_id))
        def on_bar(self, bar): bars.append(bar)
    async def run():
        node = TradingNode(config=TradingNodeConfig(trader_id=TraderId('GATE-001'), logging=LoggingConfig(log_level='ERROR'),
            data_clients={'BINANCE': TapeClientConfig(last_replayed_id=10, gate=True)},
            timeout_connection=2.0, timeout_disconnection=2.0, timeout_post_stop=0.1), loop=asyncio.get_running_loop())
        node.trader.add_actor(Probe())
        node.add_data_client_factory('BINANCE', Factory)
        node.build()
        task = asyncio.create_task(node.run_async())
        try:
            async with asyncio.timeout(5):
                while Factory.client._tape_task is None: await asyncio.sleep(.01)
                await asyncio.sleep(.1)
                assert not received and not bars and Factory.client.state()['published'] == 0
                if release:
                    Factory.client.release()
                    while not Factory.client.state()['finished']: await asyncio.sleep(.01)
                    await asyncio.sleep(.05)
                    assert received == ['11', '12', '13'] and bars
                else:
                    await asyncio.sleep(.1)
                    assert not received and not bars and Factory.client.state()['published'] == 0
        finally:
            await node.stop_async()
            await task
        return node
    node = asyncio.run(run())
    node.dispose()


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


@pytest.mark.parametrize('raises', [False, True])
def test_recorder_receives_published_rows_and_cannot_stop_tape(raises):
    seen = []
    class Recorder:
        def record(self, item):
            seen.append(item.copy())
            if raises:
                raise RuntimeError('recorder failure')
    received, state = run_node((10, 11, 11, 14), lambda _: [row(12), row(13)], Recorder())
    assert received == ['11', '12', '13', '14']
    assert seen == [row(i) for i in (11, 12, 13, 14)]
    assert state['recorder_errors'] == (4 if raises else 0)
    assert not state['stale']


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


@pytest.mark.parametrize('split', [False, True])
def test_bar_and_tick_delivery_matches_backtest(split):
    instrument = make_instrument()
    bar_types = bar_types_for(instrument)
    start = 1_728_000_000_000
    times = [start + 1000, start + 2000, start + 300000, start + 901000, start + 1800000]
    rows = [dict(agg_trade_id=11 + i, timestamp=ts, price=50000.0 + i,
                 quantity=0.01 * (i + 1), is_buyer_maker=False) for i, ts in enumerate(times)]
    prefix = rows[:1] if split else []
    live_rows = rows[1:] if split else rows
    carry = BarCarry()
    if prefix:
        frame = pd.DataFrame(prefix)
        assert not bars_from_df(frame, instrument, carry=carry, window_end_ms=times[0] + 1)
    carry_dict = {'last': carry.last, 'pending': carry.pending}

    def record(data):
        if isinstance(data, TradeTick):
            return ('tick', data.ts_event, str(data.trade_id))
        return ('bar', data.ts_event, str(data.bar_type), str(data.open), str(data.high),
                str(data.low), str(data.close), str(data.volume), data.ts_init)

    def probe(events):
        class Probe(Actor):
            def on_start(self):
                self.subscribe_trade_ticks(instrument.id)
                for bar_type in bar_types:
                    self.subscribe_bars(bar_type)
            def on_trade_tick(self, tick):
                events.append(record(tick))
            def on_bar(self, bar):
                events.append(record(bar))
        return Probe()

    expected = []
    engine = BacktestEngine(BacktestEngineConfig(trader_id=TraderId('BARS-001'), logging=LoggingConfig(log_level='ERROR')))
    engine.add_venue(venue=Venue('BINANCE'), oms_type=OmsType.NETTING, account_type=AccountType.MARGIN,
                     base_currency=USDT, starting_balances=[Money(500, USDT)], default_leverage=Decimal('5'))
    engine.add_instrument(instrument)
    engine.add_actor(probe(expected))
    ticks = [TradeTick(instrument_id=instrument.id, price=instrument.make_price(r['price']),
                       size=instrument.make_qty(r['quantity']), aggressor_side=AggressorSide.BUYER,
                       trade_id=TradeId(str(r['agg_trade_id'])), ts_event=r['timestamp'] * 1000000,
                       ts_init=r['timestamp'] * 1000000) for r in live_rows]
    bars = bars_from_df(pd.DataFrame(rows[:-1]), instrument, carry=BarCarry(), window_end_ms=times[-1])
    engine.add_data(ticks, sort=False)
    engine.add_data(bars, sort=False)
    engine.sort_data()
    engine.run()
    engine.dispose()

    actual = []
    async def source():
        for item in live_rows:
            yield item
    class Factory(TapeClientFactory):
        source_factory = staticmethod(source)
        rest_fetch = staticmethod(lambda _: [])
        client = None
        @classmethod
        def create(cls, *args, **kwargs):
            cls.client = super().create(*args, **kwargs)
            return cls.client
    async def run():
        node = TradingNode(config=TradingNodeConfig(
            trader_id=TraderId('TAPE-002'), logging=LoggingConfig(log_level='ERROR'),
            data_clients={'BINANCE': TapeClientConfig(last_replayed_id=11 if split else 10, carry=carry_dict)},
            timeout_connection=2.0, timeout_disconnection=2.0, timeout_post_stop=0.1),
            loop=asyncio.get_running_loop())
        node.trader.add_actor(probe(actual))
        node.add_data_client_factory('BINANCE', Factory)
        node.build()
        task = asyncio.create_task(node.run_async())
        try:
            async with asyncio.timeout(5):
                while not Factory.client.state()['finished']:
                    await asyncio.sleep(0.01)
                await asyncio.sleep(0.05)
            assert not Factory.client.state()['stale']
        finally:
            await node.stop_async()
            await task
        return node
    node = asyncio.run(run())
    node.dispose()
    assert actual == expected


def test_bot_mode_requires_cached_instrument():
    async def run():
        node = TradingNode(config=TradingNodeConfig(trader_id=TraderId('CACHE-001'), logging=LoggingConfig(log_level='ERROR'),
            data_clients={'BINANCE': TapeClientConfig(publish_instrument=False)}), loop=asyncio.get_running_loop())
        node.add_data_client_factory('BINANCE', TapeClientFactory)
        node.build()
        client = node.kernel.data_engine._clients[ClientId('BINANCE')]
        from types import SimpleNamespace
        await client._subscribe_trade_ticks(SimpleNamespace(instrument_id=make_instrument().id))
        assert client.state()['stale'] and client.state()['error']
        assert client.state()['published'] == 0
        return node
    node = asyncio.run(run())
    node.dispose()


def test_explicit_default_bases_override_environment(monkeypatch):
    from backend_nautilus.live.tape_client import _resolve_bases
    monkeypatch.setenv('RTB_BINANCE_FUTURES_MARKET_WS', 'wss://override.test')
    monkeypatch.setenv('RTB_BINANCE_FUTURES_REST', 'https://override.test')
    assert _resolve_bases(TapeClientConfig(ws_base='wss://fstream.binance.com/market', rest_base='https://fapi.binance.com')) == ('wss://fstream.binance.com/market', 'https://fapi.binance.com')
    assert _resolve_bases(TapeClientConfig()) == ('wss://override.test', 'https://override.test')


def test_configured_bases_reach_source_and_gap_fill():
    seen = []
    async def source(base):
        seen.append(('ws', base))
        yield row(12)
    def rest(start, base_url=None):
        seen.append(('rest', base_url))
        return [row(11)]
    class Factory(TapeClientFactory):
        source_factory = staticmethod(source)
        rest_fetch = staticmethod(rest)
        client = None
        @classmethod
        def create(cls, *args, **kwargs):
            cls.client = super().create(*args, **kwargs)
            return cls.client
    async def run():
        node = TradingNode(config=TradingNodeConfig(trader_id=TraderId('BASE-001'),
            logging=LoggingConfig(log_level='ERROR'),
            data_clients={'BINANCE': TapeClientConfig(last_replayed_id=10, ws_base='wss://example.test', rest_base='https://example.test')},
            timeout_connection=2.0, timeout_disconnection=2.0, timeout_post_stop=0.1), loop=asyncio.get_running_loop())
        class Probe(Actor):
            def on_start(self): self.subscribe_trade_ticks(make_instrument().id)
        node.trader.add_actor(Probe())
        node.add_data_client_factory('BINANCE', Factory)
        node.build()
        task = asyncio.create_task(node.run_async())
        try:
            async with asyncio.timeout(5):
                while not Factory.client.state()['finished']: await asyncio.sleep(.01)
        finally:
            await node.stop_async()
            await task
        return node
    node = asyncio.run(run())
    node.dispose()
    assert seen == [('ws', 'wss://example.test'), ('rest', 'https://example.test')]


@pytest.mark.parametrize('cached', ['none', 'equal', 'different', 'no_publish'])
def test_provider_instrument_and_existing_cache(cached):
    instrument = make_instrument(taker_fee=0.001)
    class Provider(InstrumentProvider):
        async def load_all_async(self, filters=None):
            self.add(instrument)
    provider = Provider()
    async def run():
        node = TradingNode(config=TradingNodeConfig(trader_id=TraderId('PROVIDER-001'),
            logging=LoggingConfig(log_level='ERROR'), data_clients={'BINANCE': TapeClientConfig(instrument_provider=provider, publish_instrument=cached != 'no_publish')}), loop=asyncio.get_running_loop())
        node.add_data_client_factory('BINANCE', TapeClientFactory)
        node.build()
        if cached not in ('none', 'no_publish'):
            node.kernel.cache.add_instrument(instrument if cached == 'equal' else make_instrument(taker_fee=0.002))
        client = node.kernel.data_engine._clients[ClientId('BINANCE')]
        node.kernel.data_engine.start()
        if cached == 'different':
            with pytest.raises(ValueError, match='instrument'):
                await client._connect()
        elif cached == 'no_publish':
            await client._connect()
            await asyncio.sleep(0.05)
            assert node.kernel.cache.instrument(instrument.id) is None
        else:
            await client._connect()
            await asyncio.sleep(0.05)
            assert node.kernel.cache.instrument(instrument.id) == instrument
            assert float(node.kernel.cache.instrument(instrument.id).taker_fee) == 0.001
        node.kernel.data_engine.stop()
        return node
    node = asyncio.run(run())
    node.dispose()


def test_testnet_provider_factory_publishes_before_subscription(monkeypatch):
    from nautilus_trader.adapters.binance import factories
    from nautilus_trader.adapters.binance.config import BinanceDataClientConfig
    from nautilus_trader.adapters.binance.common.enums import BinanceAccountType, BinanceEnvironment
    from nautilus_trader.common.config import InstrumentProviderConfig
    instrument = make_instrument(taker_fee=0.001)
    observed = []
    class Provider(InstrumentProvider):
        async def initialize(self, reload=False):
            observed.append('initialize')
            self.add(instrument)
    provider = Provider()
    monkeypatch.setattr(factories, 'get_cached_binance_http_client', lambda **kw: observed.append(('http', kw)) or object())
    monkeypatch.setattr(factories, 'get_cached_binance_futures_instrument_provider', lambda **kw: observed.append(('provider', kw)) or provider)
    cfg = BinanceDataClientConfig(account_type=BinanceAccountType.USDT_FUTURES,
        environment=BinanceEnvironment.TESTNET, instrument_provider=InstrumentProviderConfig(load_all=True, filters={'contract_types': ['PERPETUAL']}))
    received = []
    async def source():
        yield row(11)
    class Factory(TapeClientFactory):
        source_factory = staticmethod(source)
        rest_fetch = staticmethod(lambda _: [])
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
        node = TradingNode(config=TradingNodeConfig(trader_id=TraderId('TESTNET-001'), logging=LoggingConfig(log_level='ERROR'),
            data_clients={'BINANCE': TapeClientConfig(binance_data_config=cfg, publish_instrument=True, last_replayed_id=10)},
            timeout_connection=2.0, timeout_disconnection=2.0, timeout_post_stop=0.1), loop=asyncio.get_running_loop())
        node.trader.add_actor(Probe())
        node.add_data_client_factory('BINANCE', Factory)
        node.build()
        assert node.kernel.cache.instrument(instrument.id) is None
        task = asyncio.create_task(node.run_async())
        try:
            async with asyncio.timeout(5):
                while not Factory.client.state()['finished']:
                    await asyncio.sleep(.01)
                await asyncio.sleep(.05)
            assert node.kernel.cache.instrument(instrument.id) == instrument
            assert not Factory.client.state()['stale']
            assert received == ['11']
        finally:
            await node.stop_async()
            await task
        return node
    node = asyncio.run(run())
    node.dispose()
    assert observed[0][1]['environment'] == BinanceEnvironment.TESTNET
    assert observed[1][1]['config'] == cfg.instrument_provider
    assert observed[2] == 'initialize'


@pytest.mark.parametrize('timeout,cold,source_error', [(False, False, False), (False, True, False), (True, False, False), (False, False, True)])
def test_bounded_gate_overflow_and_timeout(timeout, cold, source_error):
    instrument = make_instrument()
    received = []
    async def source():
        for trade_id in range(11, 31):
            yield row(trade_id)
        if timeout:
            await asyncio.Event().wait()
        if source_error:
            raise RuntimeError('source failure')
    class Factory(TapeClientFactory):
        source_factory = staticmethod(source)
        rest_fetch = staticmethod(lambda start: [row(i) for i in range(start, 31)])
        client = None
        @classmethod
        def create(cls, *args, **kwargs):
            cls.client = super().create(*args, **kwargs)
            return cls.client
    class Probe(Actor):
        def on_start(self): self.subscribe_trade_ticks(instrument.id)
        def on_trade_tick(self, tick): received.append(int(str(tick.trade_id)))
    async def run():
        node = TradingNode(config=TradingNodeConfig(trader_id=TraderId('BOUND-001'),
            logging=LoggingConfig(log_level='ERROR'),
            data_clients={'BINANCE': TapeClientConfig(last_replayed_id=10, gate=True, cold_start=cold,
                max_buffered_rows=3, max_gate_wait_s=.2 if timeout else 3)},
            timeout_connection=2.0, timeout_disconnection=2.0, timeout_post_stop=.1),
            loop=asyncio.get_running_loop())
        node.trader.add_actor(Probe())
        node.add_data_client_factory('BINANCE', Factory)
        node.build()
        task = asyncio.create_task(node.run_async())
        try:
            async with asyncio.timeout(5):
                while Factory.client.state()['overflowed'] < 17: await asyncio.sleep(.01)
                state = Factory.client.state()
                assert state['buffered_rows'] <= 3 and not received
                if cold:
                    Factory.client._next_expected = None
                if not timeout: Factory.client.release()
                while not Factory.client.state()['finished']: await asyncio.sleep(.01)
                await asyncio.sleep(.05)
                state = Factory.client.state()
                if timeout:
                    assert state['stale'] and 'gate timed out' in state['error']
                    assert Factory.client._source_task.done()
                    assert not received
                elif source_error:
                    assert state['stale'] and 'source failure' in state['error']
                    assert Factory.client._source_task.done()
                else:
                    assert not state['stale'] and received == list(range(11, 31))
        finally:
            await node.stop_async()
            await task
        return node
    node = asyncio.run(run())
    node.dispose()


def test_overflow_during_blocked_rest_fill():
    import threading
    entered, resume = threading.Event(), threading.Event()
    produced = asyncio.Event()
    received = []
    async def source():
        yield row(13)
        while not entered.is_set():
            await asyncio.sleep(.001)
        for i in range(14, 31):
            yield row(i)
        produced.set()
    def rest(start):
        entered.set()
        if not resume.wait(4):
            raise TimeoutError('test REST blocked')
        return [row(i) for i in range(start, 31)]
    class Factory(TapeClientFactory):
        source_factory = staticmethod(source)
        rest_fetch = staticmethod(rest)
        client = None
        @classmethod
        def create(cls, *args, **kwargs):
            cls.client = super().create(*args, **kwargs)
            return cls.client
    class Probe(Actor):
        def on_start(self): self.subscribe_trade_ticks(make_instrument().id)
        def on_trade_tick(self, tick): received.append(int(str(tick.trade_id)))
    async def run():
        node = TradingNode(config=TradingNodeConfig(trader_id=TraderId('STALL-001'),
            logging=LoggingConfig(log_level='ERROR'),
            data_clients={'BINANCE': TapeClientConfig(last_replayed_id=10, max_buffered_rows=3)},
            timeout_connection=2, timeout_disconnection=2, timeout_post_stop=.1),
            loop=asyncio.get_running_loop())
        node.trader.add_actor(Probe())
        node.add_data_client_factory('BINANCE', Factory)
        node.build()
        task = asyncio.create_task(node.run_async())
        try:
            async with asyncio.timeout(5):
                await produced.wait()
                assert Factory.client.state()['buffered_rows'] <= 3
                assert Factory.client.state()['overflowed'] == 14
                assert Factory.client._source_task.done()
                resume.set()
                while not Factory.client.state()['finished']: await asyncio.sleep(.01)
                await asyncio.sleep(.05)
                assert not Factory.client.state()['stale']
                assert received == list(range(11, 31))
        finally:
            resume.set()
            await node.stop_async()
            await task
        return node
    node = asyncio.run(run())
    node.dispose()


def test_parse_combined_ws_envelope():
    raw = json.dumps({'stream': 'btcusdt@aggTrade', 'data': {'a': 12, 'p': '50000.0', 'q': '0.010', 'T': 12345, 'm': True, 'f': 101, 'l': 103}})
    assert parse_aggtrade(raw) == dict(agg_trade_id=12, price=50000.0, quantity=0.01,
                                       timestamp=12345, is_buyer_maker=True, first_trade_id=101, last_trade_id=103)
