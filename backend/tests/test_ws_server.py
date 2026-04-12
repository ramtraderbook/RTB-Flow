"""Regresiones para ConnectionManager."""

from __future__ import annotations

import asyncio

from backend.api.ws_server import ConnectionManager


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
    """El switch runtime debe cortar broadcasts sin matar el WS client loop."""

    async def run() -> None:
        manager = ConnectionManager()
        manager._clients.add(object())  # type: ignore[arg-type]

        called = asyncio.Event()

        async def fake_broadcast_impl(message: dict) -> None:
            called.set()

        manager._broadcast_impl = fake_broadcast_impl  # type: ignore[method-assign]

        manager.set_broadcast_pressure_enabled(False)
        manager.broadcast_fire_and_forget({"type": "price", "data": {"p": 1}})
        await asyncio.sleep(0.05)
        assert called.is_set() is False
        assert manager.get_runtime_state()["broadcast_pressure_enabled"] is False
        assert manager.get_runtime_state()["suppressed_broadcasts"] == 1

        manager.set_broadcast_pressure_enabled(True)
        manager.broadcast_fire_and_forget({"type": "price", "data": {"p": 2}})
        await asyncio.wait_for(called.wait(), timeout=0.5)

    asyncio.run(run())
