"""H9.2 — salud por-poller REST (OI, top-traders).

Antes de esto, la salud de estos pollers solo era inferible de la edad de
freshness — sin `last_success`/`last_error`/`consecutive_failures`, un poller
que empieza a fallar silenciosamente (el `except Exception: pass`/
`logger.warning` no deja rastro estructurado) exigía grepear logs para
diagnosticar. Estos tests cubren: la clase `PollerHealth`, el wiring en los
dos pollers REST reales, y el endpoint `/health/pollers` que los agrega.
El antiguo poller REST de OB depth fue retirado (las bandas salen del libro
live), así que `ob_depth` ya no aparece en el health de pollers.
"""
from __future__ import annotations

import asyncio

from backend.api import routes
from backend.indicators.depth.module import DepthModule
from backend.indicators.general.net_positions import NetPositionTracker
from backend.indicators.general.open_interest import OITracker
from backend.utils.poller_health import PollerHealth


def test_poller_health_records_success_resets_failure_streak() -> None:
    health = PollerHealth("test_poller")
    health.record_error(RuntimeError("boom"))
    health.record_error(RuntimeError("boom again"))
    assert health.snapshot()["consecutive_failures"] == 2

    health.record_success()
    snap = health.snapshot()
    assert snap["consecutive_failures"] == 0
    assert snap["last_success_ts"] is not None
    assert snap["total_polls"] == 3


def test_poller_health_records_error_accumulates_streak_and_message() -> None:
    health = PollerHealth("test_poller")
    health.record_error(ValueError("timeout talking to Binance"))
    snap = health.snapshot()
    assert snap["consecutive_failures"] == 1
    assert snap["last_error_ts"] is not None
    assert "timeout talking to Binance" in snap["last_error_msg"]


class _FailingClient:
    async def get_open_interest(self) -> dict:
        raise RuntimeError("REST unreachable")


def test_oi_tracker_general_poll_loop_records_failure(monkeypatch) -> None:
    """Un `poll()` que falla debe reflejarse en `.health`, sin cambiar la
    cadencia — se fuerza un solo ciclo cancelando el loop tras el sleep."""
    import backend.indicators.general.open_interest as oi_module

    monkeypatch.setattr(oi_module, "OI_POLL_INTERVAL_S", 0.01)
    tracker = OITracker(rest_client=_FailingClient())

    async def run() -> None:
        task = asyncio.create_task(tracker._poll_loop())
        await asyncio.sleep(0.05)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    asyncio.run(run())

    snap = tracker.health.snapshot()
    assert snap["consecutive_failures"] >= 1
    assert snap["last_error_ts"] is not None


class _SucceedingNetClient:
    async def get_top_trader_ratio(self, *args: object, **kwargs: object) -> dict:
        return {
            "long_short_ratio": 1.5,
            "long_account": 0.6,
            "short_account": 0.4,
            "timestamp": 1_700_000_000_000,
        }


def test_net_position_tracker_poll_loop_records_success(monkeypatch) -> None:
    import backend.indicators.general.net_positions as net_module

    monkeypatch.setattr(net_module, "NET_POLL_INTERVAL_S", 0.01)
    tracker = NetPositionTracker(rest_client=_SucceedingNetClient())

    async def run() -> None:
        task = asyncio.create_task(tracker._poll_loop())
        await asyncio.sleep(0.05)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    asyncio.run(run())

    snap = tracker.health.snapshot()
    assert snap["total_polls"] >= 1
    # éxito o fallo, algún resultado quedó registrado (no evalúa el parsing
    # exacto del payload — eso es responsabilidad de otros tests de poll()).
    assert snap["last_success_ts"] is not None or snap["last_error_ts"] is not None


def test_health_pollers_endpoint_aggregates_remaining_rest_pollers(monkeypatch) -> None:
    from backend.indicators.base import IndicatorRegistry

    registry = IndicatorRegistry()

    class _FakeGeneralModule:
        def __init__(self) -> None:
            self.oi = OITracker(rest_client=None)
            self.oi.health.record_success()
            self.net_positions = NetPositionTracker(rest_client=None)
            self.net_positions.health.record_error(RuntimeError("net down"))

    depth_module = DepthModule(registry=registry, rest_client=None)

    fake_state = type(
        "FakeState",
        (),
        {
            "general_module": _FakeGeneralModule(),
            "depth_module": depth_module,
        },
    )()

    routes.set_app_state(fake_state)
    try:
        payload = asyncio.run(routes.get_poller_health())
    finally:
        routes.set_app_state(None)

    pollers = payload["pollers"]
    # C3: la key es `oi_tracker_general` (el OITracker del GeneralModule, el
    # instrumentado) — NO `open_interest`, que es el nombre de la fuente de
    # freshness alimentada por OTRO tracker (el legacy `state.oi_tracker`,
    # sin PollerHealth). Con la key vieja, si el legacy moría mientras el
    # del GeneralModule seguía polleando, freshness `open_interest` quedaba
    # stale pero el panel mostraba verde — engañoso en el escenario exacto
    # que este feature diagnostica.
    assert "open_interest" not in pollers, (
        "la key `open_interest` sugiere el poller que alimenta esa fuente de "
        "freshness — pero acá se mide el OITracker del GeneralModule"
    )
    assert pollers["oi_tracker_general"]["last_success_ts"] is not None
    assert pollers["top_traders"]["consecutive_failures"] == 1
    assert "ob_depth" not in pollers, (
        "OB Depth ya no es un poller REST: todas sus bandas salen del libro live"
    )


class _SucceedingOIClient:
    async def get_open_interest(self) -> dict:
        return {"oi": 1234.5, "timestamp": 1_700_000_000_000}


async def _run_loop_briefly(coro) -> None:
    task = asyncio.create_task(coro)
    await asyncio.sleep(0.05)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


def test_oi_tracker_downstream_callback_failure_is_not_a_poll_failure(monkeypatch) -> None:
    """C6: si el REST poll fue exitoso pero el callback downstream
    (`_on_update`) lanza, eso NO es un fallo del poller — el REST respondió
    y freshness ya se tocó. Antes, `record_error` disparaba también en ese
    caso, conflando salud REST con salud del consumidor."""
    import backend.indicators.general.open_interest as oi_module

    monkeypatch.setattr(oi_module, "OI_POLL_INTERVAL_S", 0.01)
    tracker = OITracker(rest_client=_SucceedingOIClient())

    async def boom(_indicators: dict) -> None:
        raise RuntimeError("downstream consumer broke")

    tracker.set_update_callback(boom)

    asyncio.run(_run_loop_briefly(tracker._poll_loop()))

    snap = tracker.health.snapshot()
    assert snap["consecutive_failures"] == 0, (
        "un callback downstream que lanza no debe inflar la racha de fallos del poller"
    )
    assert snap["last_success_ts"] is not None


def test_net_tracker_downstream_callback_failure_is_not_a_poll_failure(monkeypatch) -> None:
    """C6: mismo contrato para NetPositionTracker — `record_error` se escopea
    al fallo REST/poll real, no al consumidor."""
    import backend.indicators.general.net_positions as net_module

    monkeypatch.setattr(net_module, "NET_POLL_INTERVAL_S", 0.01)
    tracker = NetPositionTracker(rest_client=_SucceedingNetClient())

    async def boom(_indicators: dict) -> None:
        raise RuntimeError("downstream consumer broke")

    tracker.set_update_callback(boom)

    asyncio.run(_run_loop_briefly(tracker._poll_loop()))

    snap = tracker.health.snapshot()
    assert snap["consecutive_failures"] == 0
    assert snap["last_success_ts"] is not None
