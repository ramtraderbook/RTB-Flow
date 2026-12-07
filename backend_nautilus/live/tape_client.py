"""Offline-capable, trade-only Nautilus tape client.

The source must yield trades in ascending exchange ID order. This narrow client
has no gap recovery or bars and is not wired into the indicator launcher.
"""
from __future__ import annotations

from collections.abc import AsyncIterator, Callable

from nautilus_trader.common.providers import InstrumentProvider
from nautilus_trader.config import LiveDataClientConfig
from nautilus_trader.live.data_client import LiveMarketDataClient
from nautilus_trader.live.factories import LiveDataClientFactory
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import ClientId, TradeId, Venue

from backend_nautilus.data.catalog_helpers import make_instrument


class TapeClientConfig(LiveDataClientConfig, frozen=True):
    last_replayed_id: int = -1


class TapeClient(LiveMarketDataClient):
    def __init__(self, *, loop, name, config, msgbus, cache, clock,
                 source: AsyncIterator[dict], last_replayed_id: int):
        instrument = make_instrument()
        provider = InstrumentProvider()
        provider.add(instrument)
        super().__init__(loop=loop, client_id=ClientId(name), venue=Venue('BINANCE'),
                         msgbus=msgbus, cache=cache, clock=clock,
                         instrument_provider=provider, config=config)
        self._instrument = instrument
        self._source = source
        self._watermark = last_replayed_id
        self._last_id = last_replayed_id
        self._tape_task = None

    async def _connect(self):
        self._handle_data(self._instrument)

    async def _disconnect(self):
        if self._tape_task is not None:
            self._tape_task.cancel()

    async def _subscribe_trade_ticks(self, command):
        if command.instrument_id != self._instrument.id:
            raise ValueError(f'unsupported instrument: {command.instrument_id}')
        if self._tape_task is None:
            self._tape_task = self.create_task(self._consume())

    async def _consume(self):
        async for row in self._source:
            trade_id = int(row['agg_trade_id'])
            if trade_id <= self._watermark or trade_id == self._last_id:
                continue
            if trade_id < self._last_id:
                # Old duplicates are harmless; an out-of-order unseen ID cannot
                # be recovered without a gap-filling source.
                continue
            timestamp = int(row['timestamp']) * 1_000_000
            tick = TradeTick(instrument_id=self._instrument.id,
                             price=self._instrument.make_price(float(row['price'])),
                             size=self._instrument.make_qty(float(row['quantity'])),
                             aggressor_side=AggressorSide.SELLER if row['is_buyer_maker'] else AggressorSide.BUYER,
                             trade_id=TradeId(str(trade_id)), ts_event=timestamp, ts_init=timestamp)
            self._handle_data(tick)
            self._last_id = trade_id


class TapeClientFactory(LiveDataClientFactory):
    # Subclasses provide a fresh asynchronous iterator; no network default.
    source_factory: Callable[[], AsyncIterator[dict]] | None = None

    @classmethod
    def create(cls, loop, name, config, msgbus, cache, clock):
        if cls.source_factory is None:
            raise ValueError('tape source_factory is required')
        return TapeClient(loop=loop, name=name, config=config, msgbus=msgbus,
                          cache=cache, clock=clock, source=cls.source_factory(),
                          last_replayed_id=config.last_replayed_id)
