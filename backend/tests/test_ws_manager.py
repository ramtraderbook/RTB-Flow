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


def test_aligned_depth_reports_queue_loss_and_never_relays_closed_generation(monkeypatch) -> None:
    monkeypatch.setattr(ws_manager_module, "WS_DEPTH_QUEUE_MAXSIZE", 1)

    async def run() -> None:
        events = []

        async def on_depth(frame):
            if frame["final_update_id"] == 4:
                raise asyncio.QueueFull
            events.append(("frame", frame["source_generation"], frame["final_update_id"]))

        manager = BinanceWSManager(
            "wss://example.test/stream", queue_maxsize=1, on_depth=on_depth,
            on_depth_lost=lambda gen: events.append(("lost", gen)),
        )

        def enqueue(last, gen):
            manager._enqueue("depth", {"U": last, "u": last, "pu": last - 1, "T": last}, gen)

        manager._running = True
        manager._active_generation = 2
        try:
            enqueue(1, 1)  # closed generation
            manager._ensure_workers()
            await asyncio.wait_for(manager._queues["depth"].join(), 1)
            assert events == []
            enqueue(2, 2)
            enqueue(3, 2)  # WS FIFO overflow
            assert events == [("lost", 2)]
            await asyncio.wait_for(manager._queues["depth"].join(), 1)
            enqueue(4, 2)  # callback's downstream FIFO overflow
            await asyncio.wait_for(manager._queues["depth"].join(), 1)
            assert events == [("lost", 2), ("frame", 2, 3), ("lost", 2)]
            assert manager.get_stats()["queues"]["depth"]["dropped"] == 1
        finally:
            manager._running = False
            await manager._stop_workers()

    asyncio.run(run())


def test_manager_accepts_split_futures_urls() -> None:
    """El manager debe soportar /market y /public en conexiones separadas."""

    urls = [
        "wss://fstream.binance.com/market/stream?streams=btcusdt@aggTrade/btcusdt@markPrice@1s/btcusdt@forceOrder",
        "wss://fstream.binance.com/public/stream?streams=btcusdt@depth@100ms",
    ]

    manager = BinanceWSManager(urls, queue_maxsize=8)

    assert manager._urls == urls


def test_get_stats_tracks_reconnect_and_disconnect_counts(monkeypatch) -> None:
    """H9.1 + C1: `reconnect_count` cuenta CICLOS LÓGICOS de reconexión
    (drop→reconexión), consistente con `disconnect_count`. La conexión
    inicial NO es una reconexión (un arranque fresco no es un reconnect)."""

    async def run() -> None:
        manager = BinanceWSManager("wss://example.test/stream", queue_maxsize=8)
        manager._running = True
        manager._ensure_workers()

        # Conexión inicial exitosa: NO debe contar como reconexión.
        monkeypatch.setattr(
            ws_manager_module.websockets,
            "connect",
            lambda *args, **kwargs: _FakeConnect(_FakeWS([])),
        )
        await manager._connect_and_listen()

        stats = manager.get_stats()
        assert stats["reconnect_count"] == 0, "la conexión inicial no es una reconexión"
        assert stats["disconnect_count"] == 0
        assert stats["last_reconnect_ts"] is None
        assert stats["last_disconnect_ts"] is None

        # Simular ciclos drop→reconexión vía _run_loop: cada ciclo cierra el
        # socket (StopAsyncIteration → "cerrado limpiamente") y reconecta.
        connect_calls = {"n": 0}

        def fake_connect(*args: Any, **kwargs: Any) -> _FakeConnect:
            connect_calls["n"] += 1
            return _FakeConnect(_FakeWS([]))

        monkeypatch.setattr(ws_manager_module, "WS_RECONNECT_DELAY", 0.01)
        monkeypatch.setattr(ws_manager_module.websockets, "connect", fake_connect)
        manager._reconnect_delay = 0.01

        loop_task = asyncio.create_task(manager._run_loop())
        deadline = asyncio.get_event_loop().time() + 2.0
        while (
            manager.get_stats()["reconnect_count"] < 1
            and asyncio.get_event_loop().time() < deadline
        ):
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
        assert stats["reconnect_count"] >= 1, "cada ciclo lógico drop→reconexión debe contar"
        assert stats["reconnect_count"] <= stats["disconnect_count"], (
            "a lo sumo una reconexión lógica por desconexión"
        )
        assert stats["last_disconnect_ts"] is not None
        assert stats["last_reconnect_ts"] is not None

    asyncio.run(run())


def test_multi_url_reconnect_counts_one_per_logical_cycle(monkeypatch) -> None:
    """C1: con dos URLs (public+market, el layout de producción), un único
    ciclo lógico de drop→reconexión debe incrementar `reconnect_count` en 1 —
    no una vez por socket. Antes, el `+= 1` vivía en `_connect_and_listen`
    (por URL), así que un solo drop real inflaba el contador 2× y el operador
    leía el doble de la tasa real de reconexión en /health/hot-path."""

    async def run() -> None:
        manager = BinanceWSManager(
            ["wss://a.test/market/stream", "wss://b.test/public/stream"],
            queue_maxsize=8,
        )
        manager._running = True
        manager._ensure_workers()

        def fake_connect(*args: Any, **kwargs: Any) -> _FakeConnect:
            return _FakeConnect(_FakeWS([]))

        monkeypatch.setattr(ws_manager_module, "WS_RECONNECT_DELAY", 0.01)
        monkeypatch.setattr(ws_manager_module.websockets, "connect", fake_connect)
        manager._reconnect_delay = 0.01

        loop_task = asyncio.create_task(manager._run_loop())
        # Esperar al menos 2 ciclos completos de desconexión para poder
        # comparar tasas (con el bug viejo, reconnect ≈ 2× disconnect).
        deadline = asyncio.get_event_loop().time() + 3.0
        while (
            manager.get_stats()["disconnect_count"] < 2
            and asyncio.get_event_loop().time() < deadline
        ):
            await asyncio.sleep(0.01)

        manager._running = False
        loop_task.cancel()
        try:
            await loop_task
        except asyncio.CancelledError:
            pass
        await manager._stop_workers()

        stats = manager.get_stats()
        assert stats["disconnect_count"] >= 2
        assert stats["reconnect_count"] >= 1
        assert stats["reconnect_count"] <= stats["disconnect_count"], (
            f"reconnect_count={stats['reconnect_count']} debe ser 1 por ciclo "
            f"lógico, no por socket (disconnect_count={stats['disconnect_count']})"
        )

    asyncio.run(run())


async def _wait_for_count(items: list[Any], expected: int) -> None:
    while len(items) < expected:
        await asyncio.sleep(0.01)
