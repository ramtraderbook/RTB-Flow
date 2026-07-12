"""Tests de regresión para BinanceWSManager."""
from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from backend.binance import ws_manager as ws_manager_module
from backend.binance.ws_manager import BinanceWSManager


class _FakeWS:
    def __init__(self, messages: list[str]) -> None:
        self._messages = messages

    def __aiter__(self) -> _FakeWS:
        return self

    async def __anext__(self) -> str:
        if not self._messages:
            raise StopAsyncIteration
        return self._messages.pop(0)


class _FakeConnect:
    def __init__(self, ws: _FakeWS) -> None:
        self._ws = ws

    async def __aenter__(self) -> _FakeWS:
        return self._ws

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False


def test_reader_is_decoupled_from_slow_callbacks(monkeypatch) -> None:
    """El reader debe terminar aunque el callback siga ocupado."""

    messages = [
        json.dumps({"stream": "btcusdt@aggTrade", "data": {"T": 1, "p": "100.0", "q": "0.1", "m": False, "a": 1}}),
        json.dumps({"stream": "btcusdt@aggTrade", "data": {"T": 2, "p": "101.0", "q": "0.2", "m": True, "a": 2}}),
    ]

    async def run() -> None:
        started = asyncio.Event()
        release = asyncio.Event()
        parsed_trades: list[dict[str, Any]] = []

        async def slow_trade(trade: dict[str, Any]) -> None:
            parsed_trades.append(trade)
            started.set()
            await release.wait()

        manager = BinanceWSManager(
            "wss://example.test/stream",
            on_trade=slow_trade,
            queue_maxsize=8,
        )
        monkeypatch.setattr(
            ws_manager_module.websockets,
            "connect",
            lambda *args, **kwargs: _FakeConnect(_FakeWS(messages.copy())),
        )

        manager._running = True
        manager._ensure_workers()

        reader_task = asyncio.create_task(manager._connect_and_listen())
        await asyncio.wait_for(started.wait(), timeout=1.0)
        await asyncio.wait_for(reader_task, timeout=1.0)

        stats = manager.get_stats()
        assert stats["queues"]["aggTrade"]["enqueued"] == 2
        assert stats["queues"]["aggTrade"]["processed"] == 0
        assert stats["queues"]["aggTrade"]["size"] == 1

        release.set()
        await asyncio.wait_for(_wait_for_count(parsed_trades, 2), timeout=1.0)

        stats = manager.get_stats()
        assert stats["queues"]["aggTrade"]["processed"] == 2

        manager._running = False
        await manager._stop_workers()

    asyncio.run(run())


def test_aggtrade_overflow_fails_fast_without_dropping_oldest(monkeypatch) -> None:
    """aggTrade no debe recortar mensajes viejos silenciosamente."""

    monkeypatch.setattr(ws_manager_module, "WS_AGG_TRADE_QUEUE_MAXSIZE", 1)
    manager = BinanceWSManager("wss://example.test/stream", queue_maxsize=1)

    manager._enqueue("aggTrade", {"seq": 1})

    with pytest.raises(RuntimeError, match="aggTrade queue overflow"):
        manager._enqueue("aggTrade", {"seq": 2})

    stats = manager.get_stats()["queues"]["aggTrade"]
    assert stats["enqueued"] == 1
    assert stats["dropped"] == 0
    assert stats["overflowed"] == 1
    assert stats["size"] == 1

    item = manager._queues["aggTrade"].get_nowait()
    assert item.data["seq"] == 1


def test_depth_queue_accumulates_all_messages_in_order() -> None:
    """Depth NO coalesce: acumula todos los diffs en orden.

    El coalescing previo (latest_only=True) drenaba la cola por cada evento
    nuevo, rompiendo la cadena de secuencia U/u/pu y disparando gaps falsos.
    Ahora se procesan todos los diffs en orden FIFO.
    """

    manager = BinanceWSManager("wss://example.test/stream", queue_maxsize=8)

    manager._enqueue("depth", {"seq": 1})
    manager._enqueue("depth", {"seq": 2})
    manager._enqueue("depth", {"seq": 3})

    stats = manager.get_stats()["queues"]["depth"]
    assert stats["dropped"] == 0
    assert stats["size"] == 3
    assert stats["latest_only"] is False

    assert manager._queues["depth"].get_nowait().data["seq"] == 1
    assert manager._queues["depth"].get_nowait().data["seq"] == 2
    assert manager._queues["depth"].get_nowait().data["seq"] == 3


def test_manager_accepts_split_futures_urls() -> None:
    """El manager debe soportar /market y /public en conexiones separadas."""

    urls = [
        "wss://fstream.binance.com/market/stream?streams=btcusdt@aggTrade/btcusdt@markPrice@1s/btcusdt@forceOrder",
        "wss://fstream.binance.com/public/stream?streams=btcusdt@depth@100ms",
    ]

    manager = BinanceWSManager(urls, queue_maxsize=8)

    assert manager._urls == urls


def test_get_stats_tracks_reconnect_and_disconnect_counts(monkeypatch) -> None:
    """H9.1: antes solo `reconnect_delay_s`/`connected` estaban expuestos —
    no había forma de saber CUÁNTAS veces se reconectó/desconectó sin contar
    líneas de log. `get_stats()` debe surfacear ambos contadores + timestamps."""

    async def run() -> None:
        manager = BinanceWSManager("wss://example.test/stream", queue_maxsize=8)
        manager._running = True
        manager._ensure_workers()

        # Primera conexión exitosa: reconnect_count pasa de 0 a 1.
        monkeypatch.setattr(
            ws_manager_module.websockets,
            "connect",
            lambda *args, **kwargs: _FakeConnect(_FakeWS([])),
        )
        await manager._connect_and_listen()

        stats = manager.get_stats()
        assert stats["reconnect_count"] == 1
        assert stats["disconnect_count"] == 0
        assert stats["last_reconnect_ts"] is not None
        assert stats["last_disconnect_ts"] is None

        # Simular una desconexión limpia + reconexión vía _run_loop: el
        # primer ciclo cierra el socket (StopAsyncIteration → "cerrado
        # limpiamente"), el segundo se cancela antes de reconectar.
        connect_calls = {"n": 0}

        def fake_connect(*args: Any, **kwargs: Any) -> _FakeConnect:
            connect_calls["n"] += 1
            return _FakeConnect(_FakeWS([]))

        monkeypatch.setattr(ws_manager_module, "WS_RECONNECT_DELAY", 0.01)
        monkeypatch.setattr(ws_manager_module.websockets, "connect", fake_connect)
        manager._reconnect_delay = 0.01

        loop_task = asyncio.create_task(manager._run_loop())
        deadline = asyncio.get_event_loop().time() + 1.0
        while connect_calls["n"] < 2 and asyncio.get_event_loop().time() < deadline:
            await asyncio.sleep(0.01)

        manager._running = False
        loop_task.cancel()
        try:
            await loop_task
        except asyncio.CancelledError:
            pass
        await manager._stop_workers()

        stats = manager.get_stats()
        assert stats["disconnect_count"] >= 1, "cada ciclo del loop cerrado limpiamente debe contar"
        assert stats["reconnect_count"] >= 2, "cada reconexión exitosa debe contar"
        assert stats["last_disconnect_ts"] is not None

    asyncio.run(run())


async def _wait_for_count(items: list[Any], expected: int) -> None:
    while len(items) < expected:
        await asyncio.sleep(0.01)
