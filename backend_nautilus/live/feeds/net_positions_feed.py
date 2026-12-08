"""Public Binance BTCUSDT top-trader position ratio, polled every five minutes.

The legacy poller uses /futures/data/topLongShortPositionRatio, 5m, limit 1
(backend/indicators/general/net_positions.py:144-152). Data's historical writer
(backend/backtest/data_downloader.py:413-423) stores timestamp (int ms),
longAccount, shortAccount and longShortRatio (float) in parquet. The actor
loader (backend_nautilus/indicators/general/net_positions_actor.py:191-215)
uses those records and its live seam at :352 accepts the same fields. REST
symbol is discarded; no wall-clock timestamp or fabricated price is added.
Backtest enriches with the current tick price at drain time (:308-321), but
this live seam does not: price-dependent divergence is therefore not equivalent.
Run on the node loop; wall time is used only for polling and log throttling.
"""
from __future__ import annotations

import asyncio
import logging
import math
from typing import Any, Callable

import httpx

_LOG = logging.getLogger(__name__)
_URL = 'https://fapi.binance.com/futures/data/topLongShortPositionRatio'
_PARAMS = {'symbol': 'BTCUSDT', 'period': '5m', 'limit': 1}


class NetPositionsFeed:
    def __init__(self, actor: Any, client_factory: Callable) -> None:
        self.actor = actor
        self.client_factory = client_factory
        self.missing_timestamps = 0
        self.malformed = 0
        self._last_timestamp = 0
        self._last_warning = float('-inf')
        self.task = asyncio.create_task(self._run(), name='net-positions-feed')

    def _warn(self, message: str) -> None:
        now = asyncio.get_running_loop().time()
        if now - self._last_warning >= 60:
            self._last_warning = now
            _LOG.warning('Net positions feed: %s', message)

    def _consume(self, payload: Any) -> None:
        try:
            if not isinstance(payload, list) or len(payload) != 1 or not isinstance(payload[0], dict):
                raise ValueError('invalid response')
            row = payload[0]
            if row.get('timestamp') is None:
                self.missing_timestamps += 1
                self._warn('missing exchange timestamp; event dropped')
                return
            if row.get('symbol', 'BTCUSDT') != 'BTCUSDT':
                raise ValueError('unexpected symbol')
            ts = int(row['timestamp'])
            event = {'timestamp': ts}
            for key in ('longAccount', 'shortAccount', 'longShortRatio'):
                value = float(row[key])
                if not math.isfinite(value) or value < 0:
                    raise ValueError('invalid ratio')
                event[key] = value
            if ts <= 0:
                raise ValueError('invalid timestamp')
            if ts <= self._last_timestamp:
                return
            self.actor.inject_net_live(event)
            self._last_timestamp = ts
        except Exception as exc:
            self.malformed += 1
            self._warn(f'event rejected ({type(exc).__name__})')

    async def _run(self) -> None:
        while True:
            try:
                async with self.client_factory() as client:
                    response = await client.get(_URL, params=_PARAMS)
                    response.raise_for_status()
                    self._consume(response.json())
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._warn(f'poll failed ({type(exc).__name__})')
            await asyncio.sleep(300)

    async def stop(self) -> None:
        self.task.cancel()
        try:
            await self.task
        except asyncio.CancelledError:
            pass


def start_net_positions_feed(actor_or_host: Any, *, client_factory: Callable = lambda: httpx.AsyncClient(timeout=30.0)) -> NetPositionsFeed:
    """Start on the running node event loop; await handle.stop() at shutdown."""
    return NetPositionsFeed(actor_or_host, client_factory)
