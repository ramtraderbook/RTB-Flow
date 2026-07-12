"""F4 — the [LOOP-LAG] warning must attribute blame, not censor alive tasks.

The old `Counter(names).most_common(5)` was a census of alive task names: with
every count at 1, ties resolved by insertion order and long-lived singletons
appeared in EVERY lag warning purely because they exist — which misdirected a
whole investigation at innocent components.
"""
from __future__ import annotations

import asyncio
import logging
import sys
import threading
import time

from backend.main import _loop_lag_monitor, state

# NOTA sobre flakiness: estos tests dependen de sleeps de wall-clock reales
# (el monitor ES un watchdog de wall-clock; no hay forma de fakear el tiempo
# sin vaciar de sentido lo que se prueba). El bloqueo es de 1.5s: el sampler
# solo puede muestrear mientras el stall YA supera el umbral de 0.5s y el
# bloqueo sigue vivo — con 1.5s esa ventana es de ~1.0s (~4 wakes del sampler
# a 250ms). Con 0.9s la ventana era de ~0.4s (~1-2 wakes) y el jitter del
# timer de Windows (~15.6ms de granularidad) la perdía de forma
# intermitente. Aun así, en un runner MUY cargado pueden flakear — riesgo
# aceptado y documentado. Si uno flakea aislado, re-correrlo antes de
# sospechar regresion.
_BLOCK_S = 1.5


def _blocking_marker_sleep() -> None:
    """Named marker so the sampled stack is recognizable."""
    time.sleep(_BLOCK_S)


def test_lag_warning_samples_blocking_callback_and_drops_tie_ranking():
    async def scenario() -> None:
        monitor = asyncio.create_task(_loop_lag_monitor(), name="loop-lag-monitor")
        # Innocent long-lived singletons that the old census always blamed.
        innocents = [
            asyncio.create_task(asyncio.sleep(30), name=f"innocent-singleton-{i}")
            for i in range(5)
        ]
        try:
            await asyncio.sleep(0.5)  # let the monitor + sampler thread spin up
            _blocking_marker_sleep()  # block the loop >500ms
            await asyncio.sleep(0.3)  # let the monitor wake and log
        finally:
            monitor.cancel()
            for t in innocents:
                t.cancel()

    # The project logger does not propagate to root, so attach a handler
    # directly instead of relying on caplog.
    records: list[logging.LogRecord] = []

    class _Collector(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    target_logger = logging.getLogger("backend.main")
    handler = _Collector(level=logging.WARNING)
    target_logger.addHandler(handler)
    try:
        asyncio.run(scenario())
    finally:
        target_logger.removeHandler(handler)

    lag_records = [r.getMessage() for r in records if "[LOOP-LAG]" in r.getMessage()]
    assert lag_records, "a >500ms block must produce a [LOOP-LAG] warning"
    msg = " ".join(lag_records)

    # Real attribution: the sampled stack names the blocking callback.
    assert "_blocking_marker_sleep" in msg

    # No tie-broken census presented as a culprit ranking.
    assert "top5=" not in msg
    assert "NO es un ranking" in msg
    # Singletons (count == 1) must not be listed as accumulating.
    assert "innocent-singleton" not in msg


def test_stall_feeds_health_endpoint_lag_via_eventloop_monitor():
    """H6: el stall que ve [LOOP-LAG] debe reflejarse en el mismo medidor que
    consume `/api/health/hot-path` (`state.eventloop_monitor`), no solo en el
    log del watchdog fino. Antes del fix, `EventLoopMonitor` (interval_s=2.0)
    podía terminar su propia ventana de sleep ANTES del deadline y nunca
    registrar el stall como lag excedente — el health endpoint quedaba ciego
    a un stall real de >1s que sí aparecía en `[LOOP-LAG]`.
    """
    state.eventloop_monitor.reset_max()

    async def scenario() -> None:
        monitor = asyncio.create_task(_loop_lag_monitor(), name="loop-lag-monitor")
        try:
            await asyncio.sleep(0.5)  # dejar arrancar el sampler
            _blocking_marker_sleep()  # stall >500ms del loop
            await asyncio.sleep(0.3)  # dejar que el sampler de 100ms registre
        finally:
            monitor.cancel()
            try:
                await monitor
            except asyncio.CancelledError:
                pass

    asyncio.run(scenario())

    stats = state.eventloop_monitor.stats()
    assert stats["max_lag_ms"] >= 500.0, (
        f"el health endpoint debería ver el stall de {_BLOCK_S}s, vio "
        f"max_lag_ms={stats['max_lag_ms']}"
    )


def _sampler_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == "loop-lag-stall-sampler"]


def test_stall_sampler_thread_stops_when_monitor_cancelled():
    """W1: cancelar el monitor NO debe dejar vivo el thread sampler.

    Sin stop-event, cada invocacion del monitor filtraba un thread daemon
    while-True que sobrevive al asyncio.run y samplea basura (el thread id
    capturado pasa a ser el main thread).
    """
    async def scenario() -> None:
        monitor = asyncio.create_task(_loop_lag_monitor(), name="loop-lag-monitor")
        await asyncio.sleep(0.5)  # dejar que el sampler arranque
        assert _sampler_threads(), "el sampler debe estar corriendo con el monitor vivo"
        monitor.cancel()
        try:
            await monitor
        except asyncio.CancelledError:
            pass

    asyncio.run(scenario())

    # El finally del monitor debe haber joineado el sampler antes de retornar;
    # margen chico por si el join expiro justo en el timeout.
    deadline = time.monotonic() + 2.0
    while _sampler_threads() and time.monotonic() < deadline:
        time.sleep(0.05)
    leaked = _sampler_threads()
    assert not leaked, f"sampler thread(s) leaked tras cancelar el monitor: {leaked}"


def test_stall_sampler_releases_frame_references_after_sample():
    """F1 (JD r2): tras completar la muestra, el sampler NO debe seguir
    reteniendo `all_frames`/`frame` en sus locals — pinnean el grafo de frames
    de TODOS los threads al instante del stall (con sus f_locals: DataFrames
    pandas/pyarrow bajo el mismo modo de falla que se diagnostica) hasta el
    PRÓXIMO stall, que puede tardar horas o días."""
    records: list[logging.LogRecord] = []

    class _Collector(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    leak_observed: dict = {"value": None}

    async def scenario() -> None:
        monitor = asyncio.create_task(_loop_lag_monitor(), name="loop-lag-monitor")
        try:
            await asyncio.sleep(0.5)  # dejar arrancar monitor + sampler
            _blocking_marker_sleep()  # stall >500ms → el sampler toma la muestra
            await asyncio.sleep(0.3)  # el monitor loguea (prueba de que hubo muestra)

            samplers = _sampler_threads()
            assert samplers, "el sampler debe estar vivo durante la inspección"
            # Inspeccionar los locals VIVOS del frame _stall_sampler: si
            # all_frames/frame siguen ligados después del sample, el frame
            # graph completo quedó pinneado.
            found = False
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and not found:
                frames = sys._current_frames()
                fr = frames.get(samplers[0].ident)
                del frames  # no reproducir el bug dentro del test
                while fr is not None and fr.f_code.co_name != "_stall_sampler":
                    fr = fr.f_back
                if fr is not None:
                    loc = fr.f_locals
                    leak_observed["value"] = (
                        loc.get("all_frames") is not None
                        or loc.get("frame") is not None
                    )
                    found = True
                del fr
                await asyncio.sleep(0.05)
            assert found, "no se encontró el frame del sampler para inspeccionar"
        finally:
            monitor.cancel()
            try:
                await monitor
            except asyncio.CancelledError:
                pass

    target_logger = logging.getLogger("backend.main")
    handler = _Collector(level=logging.WARNING)
    target_logger.addHandler(handler)
    try:
        asyncio.run(scenario())
    finally:
        target_logger.removeHandler(handler)

    msg = " ".join(r.getMessage() for r in records if "[LOOP-LAG]" in r.getMessage())
    assert "_blocking_marker_sleep" in msg, "precondición: el sampler tomó una muestra"
    assert leak_observed["value"] is False, (
        "el sampler retiene all_frames/frame tras completar la muestra"
    )


def _busy_executor_marker(stop: dict) -> None:
    """Puro-Python busy loop: top frame reconocible y NO estacionado en wait."""
    x = 0.0
    while not stop["done"]:
        x = x + 1.0  # trabajo real, nunca dentro de una primitiva de espera


def test_stall_sample_reports_busy_non_loop_thread():
    """W2: durante un stall, el log debe atribuir tambien el thread ocupado.

    El driver dominante perfilado es trabajo pandas/pyarrow reteniendo el GIL
    dentro de run_in_executor: ahi el stack del loop muestra scheduler
    internals ("esperando") y el culpable real es un thread no-loop. El
    sampler debe identificarlo y loguearlo como busy_thread=.
    """
    stop = {"done": False}
    busy = threading.Thread(
        target=_busy_executor_marker, args=(stop,), name="busy-marker", daemon=True
    )

    async def scenario() -> None:
        monitor = asyncio.create_task(_loop_lag_monitor(), name="loop-lag-monitor")
        try:
            await asyncio.sleep(0.5)
            busy.start()
            _blocking_marker_sleep()  # stall del loop con el busy thread girando
            await asyncio.sleep(0.3)
        finally:
            stop["done"] = True
            monitor.cancel()
            try:
                await monitor
            except asyncio.CancelledError:
                pass

    records: list[logging.LogRecord] = []

    class _Collector(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    target_logger = logging.getLogger("backend.main")
    handler = _Collector(level=logging.WARNING)
    target_logger.addHandler(handler)
    try:
        asyncio.run(scenario())
    finally:
        target_logger.removeHandler(handler)
        busy.join(timeout=2.0)

    lag_records = [r.getMessage() for r in records if "[LOOP-LAG]" in r.getMessage()]
    assert lag_records, "a >500ms block must produce a [LOOP-LAG] warning"
    msg = " ".join(lag_records)
    assert "busy_thread=" in msg
    assert "_busy_executor_marker" in msg or "busy-marker" in msg
