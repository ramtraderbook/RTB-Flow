"""Indicator-only Nautilus node and loopback snapshot endpoint.

Snapshots preserve json's NaN/Infinity extension; tuples become JSON arrays.
Unknown objects are represented by repr. Publication is IO only and copies the
registry on the Nautilus event loop, never inside an indicator callback.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from backend_nautilus.backtest.actor_planner import SUPPORTED_NATIVE_SLOTS, native_engine_selection


def configure_engine():
    if os.environ.get('RTB_INDICATOR_NODE_ENGINE', '').lower() == 'python':
        os.environ['RTB_NATIVE_ENGINE'] = ''
    elif 'RTB_NATIVE_ENGINE' not in os.environ:
        os.environ['RTB_NATIVE_ENGINE'] = ','.join(sorted(SUPPORTED_NATIVE_SLOTS))
    return sorted(native_engine_selection())


def make_node_config(symbol, log_level, prepared=None):
    from backend_nautilus.live.tape_client import TapeClientConfig
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.live.config import TradingNodeConfig
    from nautilus_trader.model.identifiers import TraderId
    if symbol.upper() != 'BTCUSDT':
        raise ValueError('canonical live actors support BTCUSDT only')
    data = TapeClientConfig(last_replayed_id=prepared.context.last_trade_id if prepared else -1,
                            carry=prepared.carry if prepared else None, cold_start=prepared is None)
    return TradingNodeConfig(trader_id=TraderId('INDICATOR-001'), data_clients={'BINANCE': data},
                             exec_clients={}, logging=LoggingConfig(log_level=log_level))


class LiveFeeds:
    """Manage live inputs on the node loop, independently of one another."""
    def __init__(self, actors):
        self.actors = actors
        self.handles = {name: None for name in ('funding', 'net_positions', 'liquidation')}

    def start(self):
        import logging
        from backend_nautilus.live.actor_lookup import find_actor
        from backend_nautilus.live.feeds.funding_feed import start_funding_feed
        from backend_nautilus.live.feeds.net_positions_feed import start_net_positions_feed
        from backend_nautilus.live.feeds.liquidation_feed import start_liquidation_feed
        for name, starter in zip(self.handles, (start_funding_feed, start_net_positions_feed, start_liquidation_feed)):
            try:
                actor = find_actor(self.actors, name)
                if actor is None:
                    raise RuntimeError(f'no actor for {name}')
                self.handles[name] = starter(actor)
            except Exception:
                logging.getLogger(__name__).exception('Failed to start %s feed', name)

    async def stop(self):
        import logging
        for name in reversed(self.handles):
            handle = self.handles[name]
            if handle is not None:
                try:
                    await handle.stop()
                except Exception:
                    logging.getLogger(__name__).exception('Failed to stop %s feed', name)

    def health(self):
        return {name: {'running': handle is not None and not handle.task.done(),
                       'dropped_no_ts': handle.missing_timestamps if handle else 0,
                       'malformed': handle.malformed if handle else 0,
                       'events': getattr(handle, 'events', 0) if handle else 0}
                for name, handle in self.handles.items()}


class SnapshotPublisher:
    def __init__(self, registry, slots, last_trade, binary_sha256=None, feeds=None, warm=None, tape=None, maintenance=None, recorder=None):
        self.registry, self.slots, self.last_trade = registry, slots, last_trade
        self.binary_sha256 = binary_sha256
        self.feeds = feeds
        self.warm, self.tape = warm, tape
        self.maintenance = maintenance
        self.recorder = recorder
        self._lock = threading.Lock()
        self._snapshot = None
        self._seq = 0

    def publish(self):
        self._seq += 1
        engine = {'native_slots': self.slots}
        if self.binary_sha256:
            engine['binary_sha256'] = self.binary_sha256
        payload = {'schema': 1, 'seq': self._seq, 'last_trade_ts_ms': self.last_trade(),
                   'published_wall_ms': int(time.time() * 1000), 'engine': engine,
                   'values': self.registry._store.copy()}
        encoded = json.dumps(payload, default=repr, allow_nan=True).encode()
        with self._lock:
            self._snapshot = encoded

    def snapshot(self):
        with self._lock:
            return self._snapshot

    def health(self):
        raw = self.snapshot()
        if not raw:
            health = {'status': 'warming'}
        else:
            snap = json.loads(raw)
            last = snap['last_trade_ts_ms']
            age = int(time.time() * 1000) - last if last else None
            health = {'status': 'warming' if last is None else 'stale' if age > 10000 else 'ok',
                      'last_trade_ts_ms': last, 'seq': snap['seq']}
        if self.feeds is not None:
            health['feeds'] = self.feeds.health()
        if self.warm is not None:
            health['warm_start'] = self.warm
        if self.maintenance is not None:
            health['maintenance'] = self.maintenance.health()
        if self.recorder is not None:
            health['tape_recorder'] = self.recorder.state()
        if self.tape is not None:
            health['tape'] = self.tape()
            if health['tape'].get('stale'):
                health['status'] = 'stale'
        return health


def make_server(publisher, port):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == '/snapshot':
                body = publisher.snapshot()
                status = 200 if body else 503
                body = body or b'{}'
            elif self.path == '/health':
                status, body = 200, json.dumps(publisher.health()).encode()
            else:
                status, body = 404, b'{}'
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass
    return ThreadingHTTPServer(('127.0.0.1', port), Handler)


def build_node(symbol, log_level, prepared=None, recorder=None):
    if symbol.upper() != 'BTCUSDT':
        raise ValueError('canonical live actors support BTCUSDT only')
    from backend_nautilus.live.tape_client import TapeClientFactory
    from backend_nautilus.live.warm_state import restore_warm_state
    from backend_nautilus.backtest.state_checkpoint import RestoreActor
    from nautilus_trader.live.node import TradingNode
    from nautilus_trader.model.identifiers import InstrumentId
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.registry.adapter import RegistryAdapter
    from scripts.run_live_nautilus import _build_actors_and_strategy

    registry = RegistryAdapter()
    root = Path(__file__).resolve().parents[2]
    instrument = InstrumentId.from_str(f'{symbol.upper()}-PERP.BINANCE')
    with tempfile.TemporaryDirectory(prefix='indicator-node-plan-') as empty_dir:
        config = BacktestConfig(strategy_file='', strategy_name='', mode='precise', data_dir=str(root / 'data'))
        actors, host = _build_actors_and_strategy(registry, root / 'data', instrument,
            int(time.time() * 1000), empty_dir, config, preloaded_strategies={})
        if host._strategies or host._config.strategy_name:
            raise RuntimeError('indicator host must have no YAML strategies')
    class NodeTapeFactory(TapeClientFactory):
        client = None
        @classmethod
        def create(cls, *args, **kwargs):
            cls.client = super().create(*args, **kwargs)
            return cls.client
    NodeTapeFactory.recorder_callback = recorder
    node = TradingNode(config=make_node_config(symbol, log_level, prepared))
    node.add_data_client_factory('BINANCE', NodeTapeFactory)
    node.build()
    for actor in actors:
        node.trader.add_actor(actor)
    if prepared is not None:
        node.trader.add_actor(RestoreActor(lambda: restore_warm_state(actors, registry, prepared.blob, prepared.context)))
    node.tape_factory = NodeTapeFactory
    return node, registry, actors, instrument


def run(symbol, port, log_level, warm_state_dir='data/indicator_node_state', cold_start=False):
    from nautilus_trader.common.actor import Actor
    from backend_nautilus.native.engine_provenance import engine_provenance
    from backend_nautilus.live.actor_lookup import find_actor
    from scripts.run_live_nautilus import _OIPollerThread, _build_signal_handler
    import logging
    import signal

    slots = configure_engine()
    print('Indicator engine:', ','.join(slots) if slots else 'python', flush=True)
    from backend_nautilus.live.warm_startup import prepare_warm_state, binance_rest_fetch
    root = Path(__file__).resolve().parents[2]
    from backend_nautilus.live.daily_maintenance import DailyMaintenance
    maintenance = DailyMaintenance(root / 'data', warm_state_dir)
    if not cold_start:
        maintenance.download_before_startup()
    prepared = None if cold_start else prepare_warm_state(warm_state_dir, root / 'data', int(time.time() * 1000), binance_rest_fetch)
    from backend_nautilus.live.tape_recorder import TapeRecorder
    recorder = TapeRecorder(root / 'data' / 'btcusdt' / 'aggTrades_tape')
    try:
        node, registry, actors, instrument = build_node(symbol, log_level, prepared, recorder=recorder)
    except Exception:
        recorder.stop()
        raise

    class TradeObserver(Actor):
        def __init__(self):
            super().__init__()
            self.last_ms = None

        def on_start(self):
            self.subscribe_trade_ticks(instrument)

        def on_trade_tick(self, tick):
            self.last_ms = tick.ts_event // 1_000_000

    observer = TradeObserver()
    node.trader.add_actor(observer)
    provenance = engine_provenance()
    feeds = LiveFeeds(actors)
    warm = ({'checkpoint_day': prepared.checkpoint_day, 'replayed_count': prepared.replayed_count,
             'last_replayed_id': prepared.context.last_trade_id} if prepared else {'cold_start': True})
    publisher = SnapshotPublisher(registry, slots, lambda: observer.last_ms,
        provenance.get('artifact_sha256') if slots else None, feeds=feeds, warm=warm,
        tape=lambda: node.tape_factory.client.state(), maintenance=maintenance, recorder=recorder)
    server = make_server(publisher, port)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    maintenance.start()
    loop = node.kernel.loop
    stopped = threading.Event()
    def publish():
        if not stopped.is_set():
            publisher.publish()
            loop.call_later(2.0, publish)
    loop.call_soon(publish)
    loop.call_soon(feeds.start)
    oi_actor = find_actor(actors, 'oi_tracker')
    poller = _OIPollerThread(oi_actor) if oi_actor else None
    if poller:
        poller.start()
    previous = {}
    for sig in (signal.SIGINT, signal.SIGTERM):
        previous[sig] = signal.signal(sig, _build_signal_handler(node, stopped, logging.getLogger(__name__)))
    try:
        node.run()
    finally:
        stopped.set()
        maintenance.stop()
        loop.run_until_complete(feeds.stop())
        if poller:
            poller.stop()
            poller.join(timeout=30)
        server.shutdown()
        server_thread.join()
        server.server_close()
        try:
            node.dispose()
        finally:
            recorder.stop()
        for sig, handler in previous.items():
            signal.signal(sig, handler)
