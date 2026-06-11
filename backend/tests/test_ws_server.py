"""Regresiones para ConnectionManager."""

from __future__ import annotations

import asyncio
import contextlib

from backend.api.ws_server import BroadcastQueue, ConnectionManager


async def _wait_for_count(items: list, expected: int) -> None:
    """Espera hasta que `items` tenga al menos `expected` elementos."""
    while len(items) < expected:
        await asyncio.sleep(0.01)


def test_zombie_disconnect_threshold_is_more_tolerant() -> None:
    """Unos pocos fallos transitorios no deben expulsar al cliente enseguida."""

    async def run() -> None:
        manager = ConnectionManager()
        websocket = object()
        manager._clients.add(websocket)  # type: ignore[arg-type]

        async def fake_send_to_single(ws: object, message: dict, timeout: float = 0.0) -> bool:
            return False

        manager._send_to_single = fake_send_to_single  # type: ignore[method-assign]

        for _ in range(5):
            await manager._broadcast_impl({"type": "dom_update", "data": {"seq": 1}})
            assert websocket in manager._clients

        await manager._broadcast_impl({"type": "dom_update", "data": {"seq": 2}})
        assert websocket not in manager._clients

    asyncio.run(run())


def test_frontend_broadcast_pressure_can_be_suppressed_runtime() -> None:
    """El switch runtime corta broadcasts (cuenta suprimidos) sin matar el loop.

    Modela el flujo de producción: los broadcasts pasan por la BroadcastQueue y
    su worker. Con la presión apagada, `broadcast_fire_and_forget` incrementa
    `suppressed_broadcasts` y NO entrega; al reactivarla, el mensaje vuelve a
    fluir por la cola hasta `_broadcast_impl`.
    """

    async def run() -> None:
        manager = ConnectionManager()
        manager._clients.add(object())  # type: ignore[arg-type]

        queue = BroadcastQueue()
        manager.set_broadcast_queue(queue)

        delivered: list[int] = []

        async def fake_broadcast_impl(message: dict) -> None:
            delivered.append(message["data"]["p"])

        manager._broadcast_impl = fake_broadcast_impl  # type: ignore[method-assign]

        worker = asyncio.create_task(queue.worker(manager))
        try:
            manager.set_broadcast_pressure_enabled(False)
            manager.broadcast_fire_and_forget({"type": "price", "data": {"p": 1}})
            await asyncio.sleep(0.05)
            assert delivered == []
            assert manager.get_runtime_state()["broadcast_pressure_enabled"] is False
            assert manager.get_runtime_state()["suppressed_broadcasts"] == 1

            manager.set_broadcast_pressure_enabled(True)
            manager.broadcast_fire_and_forget({"type": "price", "data": {"p": 2}})
            await asyncio.wait_for(_wait_for_count(delivered, 1), timeout=0.5)
            assert delivered == [2]
        finally:
            worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await worker

    asyncio.run(run())
