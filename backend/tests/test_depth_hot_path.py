"""Regresiones para el hot path de depth y broadcasts."""

from __future__ import annotations

import asyncio
import contextlib

from backend.api.ws_server import BroadcastQueue, ConnectionManager
from backend.main import AppState
from backend.engine.dom import DOMProcessor


def test_dom_processor_defers_snapshot_build_until_requested() -> None:
    """El libro crudo debe actualizarse sin pagar el costo del snapshot completo."""

    processor = DOMProcessor()
    processor.update_price(100.0)
    processor.initialize_book(
        bids=[[99.0, 1.5], [98.0, 2.0]],
        asks=[[101.0, 1.0], [102.0, 0.5]],
    )

    processor.apply_depth_update({"bids": [[99.0, 0.5]], "asks": [[101.0, 2.0]], "timestamp": 1_234})

    assert processor.last_snapshot == {}

    view = processor.get_book_snapshot()
    assert view["timestamp"] == 1_234
    assert {price for price, _ in view["bids"]} == {98.0, 99.0}
    assert {price for price, _ in view["asks"]} == {101.0, 102.0}

    snapshot = processor.build_snapshot()
    assert snapshot["timestamp"] == 1_234
    assert snapshot["bid_total"] > 0
    assert snapshot["ask_total"] > 0
    assert processor.last_snapshot == snapshot


def test_high_frequency_broadcasts_coalesce_to_latest_payload() -> None:
    """Una ráfaga síncrona de mensajes del mismo tipo colapsa al último payload.

    Diseño actual (commit hot-path-protection): los mensajes de alta frecuencia
    se coalescen en `_pending_coalesced` antes de que corra la task de drenado,
    así una ráfaga sin ceder el loop deja una sola entrega con el valor más
    reciente. La BroadcastQueue + worker entregan ese único mensaje vía
    `_broadcast_impl`. El backpressure ante consumidores lentos lo maneja la cola
    (drop-oldest), no el coalescing.
    """

    async def run() -> None:
        manager = ConnectionManager()
        manager._clients.add(object())  # type: ignore[arg-type]

        queue = BroadcastQueue()
        manager.set_broadcast_queue(queue)

        sent: list[int] = []

        async def fake_broadcast(message: dict) -> None:
            sent.append(message["data"]["seq"])

        manager._broadcast_impl = fake_broadcast  # type: ignore[method-assign]

        worker = asyncio.create_task(queue.worker(manager))
        try:
            # Ráfaga síncrona (sin await entre envíos) → coalescing al último.
            manager.send_dom_update({"seq": 1})
            manager.send_dom_update({"seq": 2})
            manager.send_dom_update({"seq": 3})

            await asyncio.wait_for(_wait_for_processed_count(sent, 1), timeout=1.0)
            # Dar margen a entregas extra: no deben ocurrir (2 fue coalescido).
            await asyncio.sleep(0.05)

            assert sent == [3]
        finally:
            worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await worker

    asyncio.run(run())


def test_depth_indicator_updates_coalesce_to_latest_pending_view() -> None:
    """El procesamiento depth debe conservar solo el snapshot más reciente pendiente."""

    async def run() -> None:
        state = AppState()
        state._depth_indicator_throttle_s = 0.0

        processed: list[int] = []
        started = asyncio.Event()
        release = asyncio.Event()

        class _FakeRegistry:
            async def process_depth(self, depth: dict) -> None:
                processed.append(depth["seq"])
                started.set()
                await release.wait()

        state.indicator_registry = _FakeRegistry()  # type: ignore[assignment]

        state.queue_depth_indicator_update({"seq": 1})
        await asyncio.wait_for(started.wait(), timeout=1.0)

        state.queue_depth_indicator_update({"seq": 2})
        state.queue_depth_indicator_update({"seq": 3})

        release.set()
        await asyncio.wait_for(_wait_for_processed_count(processed, 2), timeout=1.0)

        assert processed == [1, 3]

    asyncio.run(run())


def test_ws_broadcast_skips_clients_already_pending_disconnect() -> None:
    """Un cliente ya marcado para limpieza no debe volver a recibir broadcasts."""

    async def run() -> None:
        manager = ConnectionManager()
        websocket = object()
        manager._clients.add(websocket)  # type: ignore[arg-type]
        manager._pending_disconnects.add(websocket)  # type: ignore[arg-type]

        sent: list[dict] = []

        async def fake_send_to_single(ws: object, message: dict, timeout: float = 0.0) -> bool:
            sent.append(message)
            return True

        manager._send_to_single = fake_send_to_single  # type: ignore[method-assign]

        await manager._broadcast_impl({"type": "dom_update", "data": {"seq": 1}})

        assert sent == []
        assert websocket not in manager._clients

    asyncio.run(run())


async def _wait_for_processed_count(items: list[int], expected: int) -> None:
    while len(items) < expected:
        await asyncio.sleep(0.01)
