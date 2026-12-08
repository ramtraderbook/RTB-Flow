"""Binance tape client with a fail-closed replay/live boundary.

This client is not yet wired into the indicator launcher.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
from collections.abc import AsyncIterator, Callable
from functools import partial
import inspect
import msgspec

import websockets
from nautilus_trader.common.providers import InstrumentProvider
from nautilus_trader.config import LiveDataClientConfig
from nautilus_trader.live.data_client import LiveMarketDataClient
from nautilus_trader.live.factories import LiveDataClientFactory
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import ClientId, TradeId, Venue

from backend_nautilus.data.catalog_helpers import BarCarry, bar_types_for, make_instrument
from backend_nautilus.live.tick_bar_builder import TickBarBuilder
from backend_nautilus.live.warm_startup import binance_rest_fetch

_LOG = logging.getLogger(__name__)
_STREAM = 'btcusdt@aggTrade'
_DEFAULT_BASE = 'wss://fstream.binance.com/market'


def parse_aggtrade(raw):
    envelope = json.loads(raw)
    if not isinstance(envelope, dict) or envelope.get('stream') != _STREAM:
        raise ValueError('unexpected aggTrade envelope')
    data = envelope['data']
    if not isinstance(data['m'], bool):
        raise ValueError('invalid maker flag')
    result = dict(agg_trade_id=int(data['a']), price=float(data['p']),
                  quantity=float(data['q']), timestamp=int(data['T']),
                  is_buyer_maker=data['m'])
    if 'f' in data and 'l' in data:
        result.update(first_trade_id=int(data['f']), last_trade_id=int(data['l']))
    if (result['agg_trade_id'] < 0 or result['timestamp'] <= 0 or
            not math.isfinite(result['price']) or result['price'] <= 0 or
            not math.isfinite(result['quantity']) or result['quantity'] <= 0):
        raise ValueError('invalid aggTrade values')
    return result


async def binance_ws_source(base=None, connect=websockets.connect):
    """Reconnect the public combined stream; only exchange timestamps enter ticks."""
    delay = 1.0
    while True:
        try:
            resolved = (base or os.environ.get('RTB_BINANCE_FUTURES_MARKET_WS', _DEFAULT_BASE)).rstrip('/')
            async with connect(f'{resolved}/stream?streams={_STREAM}') as socket:
                async for raw in socket:
                    item = parse_aggtrade(raw)
                    delay = 1.0
                    yield item
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _LOG.warning('aggTrade websocket disconnected: %s', exc)
        await asyncio.sleep(delay)
        delay = min(delay * 2, 30.0)


class TapeClientConfig(LiveDataClientConfig, frozen=True):
    last_replayed_id: int = -1
    carry: dict | None = None
    cold_start: bool = False
    ws_base: str | None = None
    rest_base: str | None = None
    instrument_provider: object = None
    binance_data_config: object = None
    publish_instrument: bool = True
    gate: bool = False
    # One million rows provides roughly an hour of typical BTCUSDT aggTrade flow.
    max_buffered_rows: int = 1_000_000
    max_gate_wait_s: float = 3600.0


class TapeClient(LiveMarketDataClient):
    def __init__(self, *, loop, name, config, msgbus, cache, clock,
                 source: AsyncIterator[dict], last_replayed_id: int, rest_fetch: Callable,
                 recorder=None):
        instrument = make_instrument()
        provider = config.instrument_provider
        if provider is None:
            provider = InstrumentProvider()
            provider.add(instrument)
        # Nautilus serializes component configs; runtime provider objects are not JSON.
        serialized_config = msgspec.structs.replace(config, instrument_provider=None)
        super().__init__(loop=loop, client_id=ClientId(name), venue=Venue('BINANCE'),
                         msgbus=msgbus, cache=cache, clock=clock,
                         instrument_provider=provider, config=serialized_config)
        self._provider = provider
        self._external_provider = config.instrument_provider is not None
        self._binance_provider = config.binance_data_config is not None
        self._publish_instrument = config.publish_instrument
        self._instrument = instrument
        carry = BarCarry()
        if config.carry is not None:
            carry.last = config.carry['last']
            carry.pending = config.carry['pending']
        self._carry = carry
        self._bar_builder = TickBarBuilder(instrument, bar_types_for(instrument), carry)
        self._bar_types = set()
        if config.max_buffered_rows <= 0 or not math.isfinite(config.max_gate_wait_s) or config.max_gate_wait_s <= 0:
            raise ValueError('tape buffer size and gate timeout must be positive')
        self._max_gate_wait_s = config.max_gate_wait_s
        self._overflowed = 0
        self._queue = asyncio.Queue(maxsize=config.max_buffered_rows)
        self._source = source
        self._rest_fetch = rest_fetch
        # Recorder callbacks must be non-blocking (TapeRecorder.record enqueues only).
        self._recorder = recorder
        self._recorder_errors = 0
        self._next_expected = last_replayed_id + 1
        self._dropped = 0
        self._published = 0
        self._gap_fills = 0
        self._cold_start = config.cold_start
        self._stale = False
        self._error = None
        self._finished = False
        self._tape_task = None
        self._cached_bound = False
        self._release_gate = asyncio.Event()
        if not config.gate:
            self._release_gate.set()
        self._source_task = None

    def state(self):
        return dict(next_expected=self._next_expected, dropped=self._dropped,
                    dropped_duplicates=self._dropped, published=self._published,
                    gap_fills=self._gap_fills, stale=self._stale, error=self._error, finished=self._finished,
                    gate_released=self._release_gate.is_set(), recorder_errors=self._recorder_errors,
                    overflowed=self._overflowed, buffered_rows=self._queue.qsize())

    def release(self):
        self._release_gate.set()

    async def _connect(self):
        if not self._publish_instrument and not self._external_provider:
            return  # Bot execution owns the instrument; it may load after connect.
        if self._external_provider:
            if self._binance_provider:
                await self._provider.initialize()
            else:
                await self._provider.load_all_async()
            instrument = self._provider.find(self._instrument.id)
            if instrument is None:
                raise ValueError(f'provider missing instrument {self._instrument.id}')
            self._instrument = instrument
            self._bar_builder = TickBarBuilder(instrument, bar_types_for(instrument), self._carry)
        cached = self._cache.instrument(self._instrument.id)
        if cached is not None:
            if type(cached) is not type(self._instrument) or type(cached).to_dict(cached) != type(self._instrument).to_dict(self._instrument):
                raise ValueError(f'cached instrument mismatch: {self._instrument.id}')
        elif self._publish_instrument:
            self._handle_data(self._instrument)

    async def _disconnect(self):
        if self._tape_task is not None:
            self._tape_task.cancel()
        if self._source_task is not None:
            self._source_task.cancel()

    def _bind_cached_instrument(self):
        if self._stale:
            return False
        if self._publish_instrument or self._external_provider or self._cached_bound:
            return True
        instrument = self._cache.instrument(self._instrument.id)
        if instrument is None:
            self._stale = True
            self._error = f'cached instrument unavailable: {self._instrument.id}'
            self._log.error(self._error)
            return False
        self._instrument = instrument
        self._bar_builder = TickBarBuilder(instrument, bar_types_for(instrument), self._carry)
        self._cached_bound = True
        return True

    async def _subscribe_trade_ticks(self, command):
        if not self._bind_cached_instrument():
            return
        if command.instrument_id != self._instrument.id:
            raise ValueError(f'unsupported instrument: {command.instrument_id}')
        if self._tape_task is None:
            self._tape_task = self.create_task(self._consume())

    async def _subscribe_bars(self, command):
        if not self._bind_cached_instrument():
            return
        if command.bar_type not in bar_types_for(self._instrument):
            raise ValueError(f'unsupported bar type: {command.bar_type}')
        self._bar_types.add(command.bar_type)

    async def _unsubscribe_bars(self, command):
        self._bar_types.discard(command.bar_type)

    def _publish(self, row):
        trade_id = int(row['agg_trade_id'])
        if trade_id != self._next_expected:
            raise ValueError(f'expected id {self._next_expected}, got {trade_id}')
        timestamp = int(row['timestamp']) * 1_000_000
        tick = TradeTick(instrument_id=self._instrument.id,
                         price=self._instrument.make_price(float(row['price'])),
                         size=self._instrument.make_qty(float(row['quantity'])),
                         aggressor_side=AggressorSide.SELLER if row['is_buyer_maker'] else AggressorSide.BUYER,
                         trade_id=TradeId(str(trade_id)), ts_event=timestamp, ts_init=timestamp)
        for bar in self._bar_builder.on_tick(timestamp, row['price'], row['quantity'], row['is_buyer_maker']):
            if bar.bar_type in self._bar_types:
                self._handle_data(bar)
        self._handle_data(tick)
        if self._recorder is not None:
            try:
                callback = getattr(self._recorder, 'record', self._recorder)
                callback(row.copy())
            except Exception:
                self._recorder_errors += 1
                _LOG.exception('aggTrade recorder callback failed')
        self._next_expected += 1
        self._published += 1

    async def _fill(self, until):
        while self._next_expected < until:
            error = None
            for _ in range(2):
                try:
                    page = await asyncio.to_thread(self._rest_fetch, self._next_expected)
                    if not page:
                        raise ValueError('empty REST batch')
                    for i, row in enumerate(page):
                        if int(row['agg_trade_id']) != self._next_expected + i:
                            raise ValueError('non-contiguous REST batch')
                    break
                except Exception as exc:
                    error = exc
            else:
                raise ValueError(f'REST gap fill failed after retry: {error}') from error
            for row in page:
                if self._next_expected >= until:
                    break
                self._publish(row)

    async def _consume(self):
        queue = self._queue
        changed = asyncio.Event()
        source_done = False
        source_error = None
        overflow_high = -1
        async def collect():
            nonlocal overflow_high, source_done, source_error
            try:
                async for item in self._source:
                    try:
                        queue.put_nowait(item)
                        changed.set()
                    except asyncio.QueueFull:
                        self._overflowed += 1
                        overflow_high = max(overflow_high, int(item['agg_trade_id']))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                source_error = exc
            finally:
                source_done = True
                changed.set()
        self._source_task = self.create_task(collect())
        try:
            try:
                await asyncio.wait_for(self._release_gate.wait(), timeout=self._max_gate_wait_s)
            except TimeoutError:
                raise TimeoutError('tape warm-start gate timed out') from None
            while True:
                if queue.empty():
                    if source_done:
                        if source_error is not None:
                            raise source_error
                        if self._next_expected is not None and overflow_high >= self._next_expected:
                            await self._fill(overflow_high + 1)
                            self._gap_fills += 1
                        break
                    changed.clear()
                    await changed.wait()
                    continue
                row = queue.get_nowait()
                trade_id = int(row['agg_trade_id'])
                if self._cold_start:
                    self._next_expected = trade_id
                    self._cold_start = False
                if trade_id < self._next_expected:
                    self._dropped += 1
                    continue
                if trade_id > self._next_expected:
                    await self._fill(trade_id)
                    self._gap_fills += 1
                self._publish(row)
                # Refill even a dropped tail when no subsequent WS row arrives.
                if queue.empty() and self._next_expected is not None and overflow_high >= self._next_expected:
                    await self._fill(overflow_high + 1)
                    self._gap_fills += 1
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._stale = True
            self._error = f'{type(exc).__name__}: {exc}'
            self._log.error(f'Tape stopped stale: {self._error}')
        finally:
            if self._source_task is not None:
                self._source_task.cancel()
                try:
                    await self._source_task
                except asyncio.CancelledError:
                    pass
            self._finished = True


def _resolve_bases(config):
    """Explicit endpoint settings win; environment only supplies absent values."""
    return (config.ws_base if config.ws_base is not None else os.environ.get('RTB_BINANCE_FUTURES_MARKET_WS', _DEFAULT_BASE),
            config.rest_base if config.rest_base is not None else os.environ.get('RTB_BINANCE_FUTURES_REST', 'https://fapi.binance.com'))


class TapeClientFactory(LiveDataClientFactory):
    source_factory: Callable[[], AsyncIterator[dict]] = staticmethod(binance_ws_source)
    rest_fetch: Callable = staticmethod(binance_rest_fetch)
    recorder_callback = None

    @classmethod
    def create(cls, loop, name, config, msgbus, cache, clock):
        # Existing injected sources and fetchers take no base argument.
        source_params = inspect.signature(cls.source_factory).parameters
        rest_params = inspect.signature(cls.rest_fetch).parameters
        ws_base, rest_base = _resolve_bases(config)
        if config.binance_data_config is not None:
            from nautilus_trader.adapters.binance.factories import (
                get_cached_binance_http_client, get_cached_binance_futures_instrument_provider,
            )
            binance = config.binance_data_config
            http = get_cached_binance_http_client(
                clock=clock, account_type=binance.account_type, api_key=binance.api_key,
                api_secret=binance.api_secret, key_type=binance.key_type,
                base_url=binance.base_url_http, environment=binance.environment,
                is_us=binance.us, proxy_url=binance.proxy_url,
            )
            provider = get_cached_binance_futures_instrument_provider(
                client=http, clock=clock, account_type=binance.account_type,
                config=binance.instrument_provider, venue=binance.venue,
            )
            config = msgspec.structs.replace(config, instrument_provider=provider)
        source = cls.source_factory(ws_base) if source_params else cls.source_factory()
        fetch = partial(cls.rest_fetch, base_url=rest_base) if 'base_url' in rest_params else cls.rest_fetch
        recorder = inspect.getattr_static(cls, 'recorder_callback')
        if isinstance(recorder, staticmethod):
            recorder = recorder.__func__
        return TapeClient(loop=loop, name=name, config=config, msgbus=msgbus,
                          cache=cache, clock=clock, source=source,
                          last_replayed_id=config.last_replayed_id, rest_fetch=fetch,
                          recorder=recorder)
