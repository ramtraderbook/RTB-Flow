import json
import math
import threading
import urllib.request

import pytest

from backend_nautilus.live import indicator_node as subject


def test_engine_selection(monkeypatch):
    monkeypatch.delenv('RTB_NATIVE_ENGINE', raising=False)
    monkeypatch.delenv('RTB_INDICATOR_NODE_ENGINE', raising=False)
    assert len(subject.configure_engine()) == 27
    monkeypatch.setenv('RTB_NATIVE_ENGINE', 'vwap')
    assert subject.configure_engine() == ['vwap']
    monkeypatch.setenv('RTB_INDICATOR_NODE_ENGINE', 'python')
    assert subject.configure_engine() == []


def test_node_config_has_only_data_client():
    config = subject.make_node_config('BTCUSDT', 'INFO')
    assert not config.exec_clients
    assert not config.strategies
    assert list(config.data_clients) == ['BINANCE']


def test_snapshot_server():
    registry = type('Registry', (), {'_store': {'tuple': (1, 2), 'nan': float('nan')}})()
    publisher = subject.SnapshotPublisher(registry, [], lambda: 123)
    publisher.publish()
    assert registry._store['tuple'] == (1, 2)
    server = subject.make_server(publisher, 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        assert server.server_address[0] == '127.0.0.1'
        with urllib.request.urlopen(f'http://127.0.0.1:{server.server_port}/snapshot') as response:
            data = json.load(response)
        assert data['schema'] == 1 and data['last_trade_ts_ms'] == 123
        assert data['values']['tuple'] == [1, 2] and math.isnan(data['values']['nan'])
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_build_reuses_full_live_actor_plan_without_registering_host(monkeypatch):
    from backend_nautilus.backtest.actor_planner import FULL_ACTOR_ORDER
    from nautilus_trader.live import node as node_module
    from scripts import run_live_nautilus as live
    original_builder = live._build_actors_and_strategy
    def checked_builder(*args, **kwargs):
        actors, host = original_builder(*args, **kwargs)
        assert host._strategies == {}
        assert not host._config.strategy_name
        assert not host._config.backtest_config.strategy_file
        assert host._config.preloaded_strategies == {}
        return actors, host
    monkeypatch.setattr(live, '_build_actors_and_strategy', checked_builder)
    monkeypatch.setenv('RTB_INDICATOR_NODE_ENGINE', 'python')
    subject.configure_engine()
    class Trader:
        def __init__(self):
            self.actors = []
        def add_actor(self, actor):
            self.actors.append(actor)
    class Node:
        def __init__(self, config):
            assert not config.exec_clients and not config.strategies
            self.trader = Trader()
        def add_data_client_factory(self, name, factory):
            pass
        def build(self):
            pass
    monkeypatch.setattr(node_module, 'TradingNode', Node)
    node, registry, actors, instrument = subject.build_node('BTCUSDT', 'INFO')
    assert [type(actor).__name__ for actor in actors] == list(FULL_ACTOR_ORDER)
    assert node.trader.actors == actors


@pytest.mark.parametrize('native', [False, True])
def test_feed_lifecycle_and_health(monkeypatch, native):
    import asyncio
    from backend_nautilus.live import actor_lookup
    from backend_nautilus.live.feeds import funding_feed, net_positions_feed, liquidation_feed
    import sys
    import types

    slots = ('funding', 'net_positions', 'liquidation')
    if native:
        class Host:
            def __init__(self, slot): self._native_slot = slot
        monkeypatch.setitem(sys.modules, 'backend_nautilus.indicators.native_engine_actor',
                            types.SimpleNamespace(NativeEngineActor=Host))
        actors = [Host(slot) for slot in slots]
    else:
        actors = [object.__new__(type('Fake' + slot, (), {})) for slot in slots]
        monkeypatch.setattr(actor_lookup, '_PYTHON_ACTORS', dict(zip(slots, map(type, actors))))
    calls = []
    class Handle:
        missing_timestamps = 2
        malformed = 1
        events = 7
        def __init__(self): self.task = asyncio.current_task()
        async def stop(self): calls.append(('stop', self.name))
    for slot, module in zip(slots, (funding_feed, net_positions_feed, liquidation_feed)):
        def start(actor, slot=slot):
            calls.append(('start', slot, actor))
            if slot == 'net_positions': raise RuntimeError('failure')
            handle = Handle(); handle.name = slot
            return handle
        monkeypatch.setattr(module, 'start_' + slot + '_feed', start)
    async def exercise():
        feeds = subject.LiveFeeds(actors)
        feeds.start()
        registry = type('Registry', (), {'_store': {}})()
        publisher = subject.SnapshotPublisher(registry, [], lambda: None, feeds=feeds)
        server = subject.make_server(publisher, 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{server.server_port}/health') as response:
                health = json.load(response)
            assert health['feeds']['funding']['running']
            assert health['feeds']['funding']['dropped_no_ts'] == 2
            assert health['feeds']['funding']['events'] == 7
            assert health['feeds']['liquidation']['events'] == 7
            assert health['feeds']['net_positions']['events'] == 0
            assert not health['feeds']['net_positions']['running']
            assert health['feeds']['liquidation']['running']
        finally:
            server.shutdown(); thread.join(); server.server_close()
        await feeds.stop()
    asyncio.run(exercise())
    assert calls[:3] == [('start', slot, actor) for slot, actor in zip(slots, actors)]
    assert calls[3:] == [('stop', 'liquidation'), ('stop', 'funding')]


def test_launcher_rejects_order_flags():
    from scripts.run_indicator_node import make_parser
    with pytest.raises(SystemExit) as exc:
        make_parser().parse_args(['--mainnet-exec'])
    assert exc.value.code == 2
