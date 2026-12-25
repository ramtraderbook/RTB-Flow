"""T16 (S21): a changed exchange clock offset is adopted only when two measurements agree."""
import asyncio
from types import SimpleNamespace as NS

import pytest
from nautilus_trader.adapters.binance.futures.execution import BinanceFuturesExecutionClient

from backend_nautilus.live import binance_exec_client as BC


class _Client(BC.RTBBinanceFuturesExecutionClient):
    """Production client without network; a queue of wrong_by answers per request."""

    def __init__(self, local_minus_exchange=0, wrong_by=()):
        self.exchange, self.local = 10**12, local_minus_exchange
        self.wrong_by = list(wrong_by)
        self._http_market = NS(request_server_time=self._server_time)

    _log = NS(info=lambda *a: None)

    @property
    def _clock(self):
        return NS(timestamp_ms=lambda: self.exchange + self.local)

    async def _server_time(self):
        self.exchange += 50
        wrong = self.wrong_by.pop(0) if self.wrong_by else 0
        now = self.exchange + wrong
        self.exchange += 50
        return now


@pytest.fixture
def connect(monkeypatch):
    async def base(self):
        await self._http_market.request_server_time()
    monkeypatch.setattr(BinanceFuturesExecutionClient, "_connect", base)
    return lambda client: asyncio.run(client._connect())


def test_connection_offset_is_adopted_at_once(connect):
    client = _Client(local_minus_exchange=300)
    connect(client)
    assert client.rtb_clock_offset_ms() == pytest.approx(300)


def test_one_wrong_answer_does_not_replace_a_good_offset(connect):
    client = _Client(local_minus_exchange=300)
    connect(client)
    # First answer is plausible (-500 ms) but wrong; the confirmation is right.
    client.wrong_by = [800, 0]
    assert not asyncio.run(client.rtb_refresh_clock_offset())
    assert client.rtb_clock_offset_ms() == pytest.approx(300)


@pytest.mark.parametrize("step", [600, -900])
def test_a_real_clock_jump_is_adopted_in_the_same_refresh(connect, step):
    client = _Client(local_minus_exchange=300)
    connect(client)
    client.local = 300 + step
    assert asyncio.run(client.rtb_refresh_clock_offset())
    assert client.rtb_clock_offset_ms() == pytest.approx(300 + step)
