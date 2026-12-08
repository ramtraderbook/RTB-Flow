"""Public Binance BTCUSDT markPrice@1s feed for the funding actor.

The 1s stream matches the legacy parser (backend/binance/stream_parser.py:46)
 and FundingCalculator's expected cadence. E -> timestamp (exchange ms),
r -> funding_rate (raw float), T -> next_funding_time (ms), matching the
seed_mark_events contract (indicators/general/funding_actor.py:156) and the
synthetic backtest parity samples (tests/test_funding_parity.py:64-88).
There is currently no recorded funding-event loader: engine_runner.py:1417
states events must be seeded externally; the depth recorder records mark
price, not funding events. Do not invent a recorded funding schema.

Run on the node's owning asyncio loop so actor and native host mutations are
serialized with node callbacks. Wall time is used only for retry/log scheduling.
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
_STREAM = "btcusdt@markPrice@1s"
_DEFAULT_BASE = "wss://fstream.binance.com/market"


class FundingFeed:
    def __init__(self, actor: Any, connect: Callable = websockets.connect) -> None:
        self.actor = actor
        self.connect = connect
        self.missing_timestamps = 0
        self.malformed = 0
        self.events = 0
        self._last_warning = float('-inf')
        self.task = asyncio.create_task(self._run(), name="funding-feed")

    def _warn(self, message: str) -> None:
        now = asyncio.get_running_loop().time()
        if now - self._last_warning >= 60:
            self._last_warning = now
            _LOG.warning("Funding feed: %s", message)

    def _consume(self, raw: Any) -> None:
        try:
            payload = json.loads(raw)
            if isinstance(payload, dict) and 'stream' in payload:
                if payload['stream'] != _STREAM:
                    raise ValueError('unexpected stream')
                payload = payload.get('data')
            if not isinstance(payload, dict):
                raise ValueError('not an object')
            if payload.get('E') is None:
                self.missing_timestamps += 1
                self._warn('missing exchange timestamp; event dropped')
                return
            if payload.get('s') != 'BTCUSDT':
                raise ValueError('unexpected symbol')
            ts = int(payload['E'])
            next_time = int(payload['T'])
            rate = float(payload['r'])
            if ts <= 0 or next_time <= 0 or not math.isfinite(rate):
                raise ValueError('invalid event fields')
            self.actor.seed_mark_events([{'timestamp': ts, 'funding_rate': rate,
                                          'next_funding_time': next_time}])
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


def start_funding_feed(actor_or_host: Any, *, connect: Callable = websockets.connect) -> FundingFeed:
    """Start on the running node event loop; await handle.stop() at shutdown."""
    return FundingFeed(actor_or_host, connect)
