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


def test_launcher_rejects_order_flags():
    from scripts.run_indicator_node import make_parser
    with pytest.raises(SystemExit) as exc:
        make_parser().parse_args(['--mainnet-exec'])
    assert exc.value.code == 2
