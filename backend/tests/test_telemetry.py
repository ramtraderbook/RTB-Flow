"""Regresiones para RuntimeTelemetry y el endpoint de profiling."""

from __future__ import annotations

import asyncio
import time

from backend.api import routes
from backend.telemetry import RuntimeTelemetry


def test_runtime_telemetry_records_rolling_stats() -> None:
    """La telemetría debe resumir ventanas rodantes sin dependencias externas."""

    telemetry = RuntimeTelemetry(window_seconds=60.0, max_samples=8)
    telemetry.record_stage("dom.process_trade", 10.0)
    telemetry.record_stage("dom.process_trade", 20.0)
    telemetry.record_stage("dom.process_trade", 30.0, {"side": "buy"})

    snapshot = telemetry.snapshot()
    stage = snapshot["stages"]["dom.process_trade"]

    assert stage["count"] == 3
    assert stage["avg_ms"] == 20.0
    assert stage["p95_ms"] == 30.0
    assert stage["metadata"] == {"side": "buy"}


def test_runtime_telemetry_event_loop_probe_records_lag() -> None:
    """El probe de event-loop lag debe producir muestras vivas."""

    async def run() -> None:
        telemetry = RuntimeTelemetry(window_seconds=60.0, max_samples=16, lag_interval_s=0.01)
        telemetry.start()
        try:
            await asyncio.sleep(0.05)
        finally:
            await telemetry.stop()

        snapshot = telemetry.snapshot()
        assert snapshot["running"] is False
        assert snapshot["event_loop_lag"]["count"] > 0

    asyncio.run(run())


def test_runtime_telemetry_endpoint_exposes_runtime_snapshot() -> None:
    """El endpoint debe exponer telemetría sin depender del frontend."""

    class _FakeQueue:
        def __init__(self, size: int, maxsize: int) -> None:
            self._size = size
            self.maxsize = maxsize

        def qsize(self) -> int:
            return self._size

    class _FakeWSManagerServer:
        client_count = 2

        def get_runtime_state(self) -> dict[str, object]:
            return {"broadcast_pressure_enabled": True, "suppressed_broadcasts": 0}

    telemetry = RuntimeTelemetry(window_seconds=60.0, max_samples=8)
    telemetry.record_stage("ws.broadcast.total", 4.2, {"message_type": "dom_update"})

    fake_state = type(
        "FakeState",
        (),
        {
            "start_time": time.time() - 15,
            "telemetry": telemetry,
            "ws_manager_server": _FakeWSManagerServer(),
            "frontend_broadcast_pressure_enabled": False,
            "_critical_event_queue": _FakeQueue(1, 10),
            "_critical_ui_queue": _FakeQueue(0, 10),
            "_discardable_ui_queue": _FakeQueue(3, 10),
            "_depth_indicator_throttle_s": 0.5,
            "_last_dom_broadcast": time.monotonic() - 1.0,
            "_last_depth_indicator_update": time.monotonic() - 2.0,
        },
    )()

    routes.set_app_state(fake_state)

    async def run() -> None:
        payload = await routes.get_runtime_telemetry(limit=5)
        assert payload["runtime"]["ws_clients"] == 2
        assert payload["runtime"]["frontend_broadcast_pressure_enabled"] is False
        assert payload["runtime"]["queues"]["discardable_ui"]["size"] == 3
        assert payload["telemetry"]["top_stages"]

    try:
        asyncio.run(run())
    finally:
        routes.set_app_state(None)


def test_runtime_frontend_pressure_endpoint_toggles_state() -> None:
    """El endpoint debe permitir activar y suprimir broadcasts en caliente."""

    class _FakeWSManagerServer:
        client_count = 1

        def __init__(self) -> None:
            self._enabled = True

        def set_broadcast_pressure_enabled(self, enabled: bool) -> None:
            self._enabled = enabled

        def get_runtime_state(self) -> dict[str, object]:
            return {"broadcast_pressure_enabled": self._enabled, "suppressed_broadcasts": 0}

    class _FakeState:
        def __init__(self) -> None:
            self.frontend_broadcast_pressure_enabled = True
            self.ws_manager_server = _FakeWSManagerServer()

        def set_frontend_broadcast_pressure_enabled(self, enabled: bool) -> None:
            self.frontend_broadcast_pressure_enabled = enabled
            self.ws_manager_server.set_broadcast_pressure_enabled(enabled)

    fake_state = _FakeState()
    routes.set_app_state(fake_state)

    async def run() -> None:
        current = await routes.get_frontend_pressure_state()
        assert current["frontend_broadcast_pressure_enabled"] is True

        updated = await routes.set_frontend_pressure_state(enabled=False)
        assert updated["frontend_broadcast_pressure_enabled"] is False

        current = await routes.get_frontend_pressure_state()
        assert current["frontend_broadcast_pressure_enabled"] is False
        assert current["ws_runtime"]["broadcast_pressure_enabled"] is False

    try:
        asyncio.run(run())
    finally:
        routes.set_app_state(None)
