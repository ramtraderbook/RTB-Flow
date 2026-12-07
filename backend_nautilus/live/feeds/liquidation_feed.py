"""Public Binance BTCUSDT forceOrder feed (at most one event per 1000 ms).

The legacy parser (backend/binance/stream_parser.py:70-88) maps order T,
falling back to exchange E, to timestamp, ap to price, q to quantity, and S
to side. LiquidationRecorder (backend/recorder/liquidation_recorder.py:79-102)
records only those four fields; DataLoader (backend_nautilus/backtest/
data_loader.py:384-394) returns them, and LiquidationActor injects the same
shape at backend_nautilus/indicators/orderflow/liquidations_actor.py:329-342.
Missing exchange timestamps are dropped, never replaced with wall time.

Run on the node's owning asyncio loop; wall time is only for retry/logging.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
from typing import Any, Callable

import websockets

_LOG = logging.getLogger(__name__)
_STREAM = "btcusdt@forceOrder"
_DEFAULT_BASE = "wss://fstream.binance.com/market"


class LiquidationFeed:
    def __init__(self, actor: Any, connect: Callable = websockets.connect) -> None:
        self.actor = actor
        self.connect = connect
        self.missing_timestamps = 0
        self.malformed = 0
        self.events = 0
        self._last_warning = float('-inf')
        self.task = asyncio.create_task(self._run(), name="liquidation-feed")

    def _warn(self, message: str) -> None:
        now = asyncio.get_running_loop().time()
        if now - self._last_warning >= 60:
            self._last_warning = now
            _LOG.warning("Liquidation feed: %s", message)

    def _consume(self, raw: Any) -> None:
        try:
            payload = json.loads(raw)
            if isinstance(payload, dict) and 'stream' in payload:
                if payload['stream'] != _STREAM:
                    raise ValueError('unexpected stream')
                payload = payload.get('data')
            if not isinstance(payload, dict) or not isinstance(payload.get('o'), dict):
                raise ValueError('invalid order')
            order = payload['o']
            timestamp = order.get('T')
            if timestamp is None:
                timestamp = payload.get('E')
            if timestamp is None:
                self.missing_timestamps += 1
                self._warn('missing exchange timestamp; event dropped')
                return
            if order.get('s') != 'BTCUSDT':
                raise ValueError('unexpected symbol')
            ts = int(timestamp)
            price = float(order['ap'])
            quantity = float(order['q'])
            side = order['S']
            if (ts <= 0 or not math.isfinite(price) or price <= 0
                    or not math.isfinite(quantity) or quantity <= 0
                    or side not in ('BUY', 'SELL')):
                raise ValueError('invalid event fields')
            self.actor.inject_liquidation_live({'timestamp': ts, 'price': price,
                                                'quantity': quantity, 'side': side})
            self.events += 1
        except Exception as exc:
            self.malformed += 1
            self._warn(f'event rejected ({type(exc).__name__})')

    async def _run(self) -> None:
        while True:
            try:
                base = os.environ.get('RTB_BINANCE_FUTURES_MARKET_WS', _DEFAULT_BASE).rstrip('/')
                async with self.connect(f'{base}/stream?streams={_STREAM}') as socket:
                    async for raw in socket:
                        self._consume(raw)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._warn(f'connection failed ({type(exc).__name__})')
            await asyncio.sleep(5)

    async def stop(self) -> None:
        self.task.cancel()
        try:
            await self.task
        except asyncio.CancelledError:
            pass


def start_liquidation_feed(actor_or_host: Any, *, connect: Callable = websockets.connect) -> LiquidationFeed:
    """Start on the running node event loop; await handle.stop() at shutdown."""
    return LiquidationFeed(actor_or_host, connect)
