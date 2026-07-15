"""H9.2 — salud por-poller REST (OI, top-traders, OB depth).

Antes de esto, la salud de estos pollers solo era inferible de la edad de
freshness — sin `last_success`/`last_error`/`consecutive_failures`, un poller
que empieza a fallar silenciosamente (el `except Exception: pass`/
`logger.warning` no deja rastro estructurado) exigía grepear logs para
diagnosticar. Estos tests cubren: la clase `PollerHealth`, el wiring en los
tres pollers reales, y el endpoint `/health/pollers` que los agrega.
"""
from __future__ import annotations

import asyncio

from backend.api import routes
from backend.indicators.depth.module import DepthModule
from backend.indicators.depth.ob_depth import OBDepthCalculator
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


class _FailingRestClient:
    async def get_depth(self, *args: object, **kwargs: object) -> dict:
        raise RuntimeError("OB depth REST unreachable")


class _SucceedingRestClient:
    async def get_depth(self, *args: object, **kwargs: object) -> dict:
        # Mismo shape que `BinanceRESTClient.get_depth`: listas [precio, qty]
        # ya convertidas a float por el cliente real.
        return {"bids": [[100.0, 1.0]], "asks": [[101.0, 1.0]]}


def test_ob_depth_calculator_update_rest_depth_records_error_and_returns_false() -> None:
    """`update_rest_depth` traga su propia excepción por diseño (un fallo
    puntual no debe tumbar el indicador) — la salud se registra ADENTRO,
    en el mismo try/except que ve el error real, y el return value permite
    al llamador distinguir un refresh real de uno silenciosamente fallido."""
    calc = OBDepthCalculator(rest_client=_FailingRestClient())

    refreshed = asyncio.run(calc.update_rest_depth(calc.rest_client))

    assert refreshed is False
    snap = calc.health.snapshot()
    assert snap["consecutive_failures"] == 1
    assert "OB depth REST unreachable" in snap["last_error_msg"]


class _EmptyRestClient:
    async def get_depth(self, *args: object, **kwargs: object) -> dict:
        return {}


def test_ob_depth_empty_rest_response_records_error_and_returns_false() -> None:
    """C4: una respuesta REST falsy (`{}`/None — proxy degradado, body 200
    vacío) es un poll que NO produjo datos usables. Antes no registraba NI
    éxito NI error: freshness quedaba stale (correcto) pero el panel mostraba
    `consecutive_failures=0` sin `last_error` — punto ciego para justo el
    modo de falla que este feature diagnostica."""
    calc = OBDepthCalculator(rest_client=_EmptyRestClient())

    refreshed = asyncio.run(calc.update_rest_depth(calc.rest_client))

    assert refreshed is False
    snap = calc.health.snapshot()
    assert snap["consecutive_failures"] == 1
    assert snap["last_error_msg"] is not None
    assert "empty" in snap["last_error_msg"].lower()


def test_depth_module_empty_rest_response_does_not_touch_freshness() -> None:
    """C4: con respuesta REST vacía, freshness `ob_depth` NO debe tocarse
    (el dato NO se actualizó) — pero el health del poller SÍ registra el
    fallo, así el panel muestra la degradación."""
    from backend.indicators.base import IndicatorRegistry

    registry = IndicatorRegistry()
    module = DepthModule(registry=registry, rest_client=_EmptyRestClient())

    touched: list[str] = []

    class _FakeSignalEngine:
        def touch_source(self, name: str, ts_ms: float) -> None:
            touched.append(name)

    module.set_signal_engine(_FakeSignalEngine())

    async def run_one_cycle() -> None:
        original_sleep = asyncio.sleep

        async def _fast_sleep(_seconds: float) -> None:
            # Cede el control una vez sin dormir de verdad (ver test análogo
            # con _FailingRestClient para el detalle del busy-loop).
            await original_sleep(0)

        asyncio.sleep = _fast_sleep  # type: ignore[assignment]
        try:
            task = asyncio.create_task(module._periodic_ob_depth_refresh())
            for _ in range(5):
                await original_sleep(0)
        finally:
            asyncio.sleep = original_sleep  # type: ignore[assignment]
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    asyncio.run(run_one_cycle())

    assert touched == [], "freshness NO debe tocarse con respuesta REST vacía"
    assert module.ob_depth.health.snapshot()["consecutive_failures"] >= 1


def test_ob_depth_calculator_update_rest_depth_records_success_and_returns_true() -> None:
    calc = OBDepthCalculator(rest_client=_SucceedingRestClient())

    refreshed = asyncio.run(calc.update_rest_depth(calc.rest_client))

    assert refreshed is True
    snap = calc.health.snapshot()
    assert snap["last_success_ts"] is not None
    assert snap["consecutive_failures"] == 0
    # El deep book se parseó desde el shape real de `get_depth`.
    assert calc._deep_bids == {100.0: 1.0}
    assert calc._deep_asks == {101.0: 1.0}


def test_ob_depth_update_rest_depth_calls_get_depth_not_a_phantom_method() -> None:
    """Red de seguridad del bug `get_order_book` (guard CALLER-SIDE).

    El poller `ob_depth` estuvo 100% roto durante ~28h en el VPS
    (consecutive_failures=3434, last_success_ts=null) porque
    `update_rest_depth` llamaba a `rest_client.get_order_book(...)` — un
    método que NUNCA existió en `BinanceRESTClient`. Los mocks de los otros
    tests usaban ese mismo nombre fantasma, así que el bug quedó MUDO:
    pasaban en verde mientras producción fallaba en cada poll.

    Este mock ESTRICTO expone SOLO `get_depth` (la interfaz real del
    cliente) y hace explotar cualquier otro acceso a atributo. Prueba QUÉ
    método invoca `update_rest_depth`, no qué expone la clase del cliente
    (eso sería una tautología: `get_depth` ya existía y `get_order_book`
    nunca existió — ambas afirmaciones eran ciertas ANTES del fix). Con el
    código viejo, `update_rest_depth` tocaría `get_order_book` → el
    `__getattr__` de abajo lanza AttributeError → el `except` lo captura →
    `refreshed` sería False y la aserción falla. Falla en CI, no tras horas
    de polls silenciosos en producción.
    """

    class _StrictRestClient:
        """Solo `get_depth` existe; cualquier método fantasma explota."""

        def __init__(self) -> None:
            self.called: list[str] = []

        async def get_depth(self, *args: object, **kwargs: object) -> dict:
            self.called.append("get_depth")
            return {"bids": [[100.0, 1.0]], "asks": [[101.0, 1.0]]}

        def __getattr__(self, name: str) -> object:
            raise AttributeError(
                f"BinanceRESTClient no tiene '{name}' — método fantasma "
                "(el bug original llamaba a get_order_book, inexistente)"
            )

    client = _StrictRestClient()
    refreshed = asyncio.run(OBDepthCalculator(rest_client=client).update_rest_depth(client))

    assert refreshed is True
    assert client.called == ["get_depth"], (
        "update_rest_depth debe invocar exactamente get_depth, no un método fantasma"
    )


def test_depth_module_periodic_refresh_only_touches_freshness_on_real_success() -> None:
    """Regresión: ANTES, el `except Exception: pass` interno de
    `update_rest_depth` nunca dejaba escapar la excepción, así que el
    `try/except` que envolvía la llamada en `_periodic_ob_depth_refresh`
    SIEMPRE caía en su rama de éxito y tocaba freshness — incluso cuando el
    REST fallaba. Ahora el touch depende del return value real."""
    from backend.indicators.base import IndicatorRegistry

    registry = IndicatorRegistry()
    module = DepthModule(registry=registry, rest_client=_FailingRestClient())

    touched: list[str] = []

    class _FakeSignalEngine:
        def touch_source(self, name: str, ts_ms: float) -> None:
            touched.append(name)

    module.set_signal_engine(_FakeSignalEngine())

    async def run_one_cycle() -> None:
        original_sleep = asyncio.sleep

        async def _fast_sleep(_seconds: float) -> None:
            # asyncio.sleep(0) real: cede el control al event loop una vez
            # (sin esto, el while True del refresh nunca suelta el loop —
            # ni `_fast_sleep` ni `_FailingRestClient` tienen un punto de
            # suspensión genuino, así que el test colgaría en un busy-loop).
            await original_sleep(0)

        asyncio.sleep = _fast_sleep  # type: ignore[assignment]
        try:
            task = asyncio.create_task(module._periodic_ob_depth_refresh())
            # Ceder control lo suficiente para que corra al menos un ciclo.
            for _ in range(5):
                await original_sleep(0)
        finally:
            asyncio.sleep = original_sleep  # type: ignore[assignment]
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    asyncio.run(run_one_cycle())

    assert touched == [], "freshness NO debe tocarse cuando el REST falló"
    assert module.ob_depth.health.snapshot()["consecutive_failures"] >= 1


def test_health_pollers_endpoint_aggregates_all_three(monkeypatch) -> None:
    from backend.indicators.base import IndicatorRegistry

    registry = IndicatorRegistry()

    class _FakeGeneralModule:
        def __init__(self) -> None:
            self.oi = OITracker(rest_client=None)
            self.oi.health.record_success()
            self.net_positions = NetPositionTracker(rest_client=None)
            self.net_positions.health.record_error(RuntimeError("net down"))

    depth_module = DepthModule(registry=registry, rest_client=None)
    depth_module.ob_depth.health.record_success()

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
    assert pollers["ob_depth"]["last_success_ts"] is not None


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
