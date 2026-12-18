"""WebSocket Manager para streams de Binance Futures.

Binance separa USDⓈ-M Futures en endpoints /public y /market. El manager acepta
una URL o varias URLs y conserva una única capa de colas/callbacks para el resto
del backend.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import time
from dataclasses import dataclass
from collections.abc import Callable, Coroutine
from typing import Any

import websockets

from backend.binance.stream_parser import (
    parse_agg_trade,
    parse_depth,
    parse_force_order,
    parse_mark_price,
)
from backend.runtime_limits import (
    WS_CLOSE_TIMEOUT,
    WS_MAX_QUEUE,
    WS_MAX_RECONNECT_DELAY,
    WS_MAX_SIZE,
    WS_AGG_TRADE_QUEUE_MAXSIZE,
    WS_BACKLOG_WARN_THROTTLE_SECONDS,
    WS_DEPTH_QUEUE_MAXSIZE,
    WS_FORCE_ORDER_QUEUE_MAXSIZE,
    WS_MARK_PRICE_QUEUE_MAXSIZE,
    WS_PING_INTERVAL,
    WS_PING_TIMEOUT,
    WS_RECONNECT_DELAY,
    WS_SLOW_MESSAGE_WARN_SECONDS,
    WS_STREAM_QUEUE_MAXSIZE,
)
from backend.utils.logger import get_logger

logger = get_logger(__name__)

TradeCallback = Callable[[dict], Coroutine[Any, Any, None]]
DepthCallback = Callable[[dict], Coroutine[Any, Any, None]]
MarkPriceCallback = Callable[[dict], Coroutine[Any, Any, None]]
LiquidationCallback = Callable[[dict], Coroutine[Any, Any, None]]

# Generación monotónica por conexión/reader (fallback cuando el owner no
# inyecta un generador vía `next_generation`). Nunca se reinicia: un
# AppState/lifespan reutilizado no puede colisionar con una generación vieja
# ya encolada.
_GENERATION_SEQ = itertools.count(1)


@dataclass(slots=True)
class _QueuedMessage:
    """Mensaje ya identificado por stream, listo para procesamiento."""

    stream_name: str
    data: dict[str, Any]
    received_perf: float
    generation: int = 0


@dataclass(slots=True)
class _StreamPolicy:
    """Políticas de cola por stream para priorizar frescura."""

    queue_maxsize: int
    latest_only: bool = False
    backlog_soft_limit: int | None = None
    backlog_trim_to: int | None = None


_STREAM_HANDLERS: dict[str, tuple[Callable[[dict], dict], str]] = {
    "aggTrade": (parse_agg_trade, "_on_trade"),
    "depth": (parse_depth, "_on_depth"),
    "markPrice": (parse_mark_price, "_on_mark_price"),
    "forceOrder": (parse_force_order, "_on_liquidation"),
}


def _new_stream_stats() -> dict[str, float | int]:
    return {
        "enqueued": 0,
        "processed": 0,
        "dropped": 0,
        "overflowed": 0,
        "parse_errors": 0,
        "callback_errors": 0,
        "max_backlog": 0,
        "max_queue_delay_s": 0.0,
        "max_process_s": 0.0,
    }


class BinanceWSManager:
    """Gestiona la conexión al combined stream de Binance Futures.

    El loop de lectura solo identifica el stream y encola el mensaje.
    El parsing específico y los callbacks viven en workers separados y
    con colas acotadas para no bloquear el ping/pong del socket.
    """

    def __init__(
        self,
        stream_url: str | list[str] | tuple[str, ...],
        on_trade: TradeCallback | None = None,
        on_depth: DepthCallback | None = None,
        on_mark_price: MarkPriceCallback | None = None,
        on_liquidation: LiquidationCallback | None = None,
        queue_maxsize: int = WS_STREAM_QUEUE_MAXSIZE,
        on_disconnect: Callable[[int], None] | None = None,
        next_generation: Callable[[], int] | None = None,
        on_depth_lost: Callable[[int], None] | None = None,
        on_mark_invalid: Callable[[int, Any], None] | None = None,
    ) -> None:
        self._urls = [stream_url] if isinstance(stream_url, str) else list(stream_url)
        if not self._urls:
            raise ValueError("BinanceWSManager requiere al menos una URL de stream")
        self._on_trade = on_trade
        self._on_depth = on_depth
        self._on_depth_lost = on_depth_lost
        self._on_mark_price = on_mark_price
        self._on_liquidation = on_liquidation
        # Hook de ciclo de vida opcional (backward-compatible: default None).
        # `on_disconnect(generation)` invalida el export del mark-source;
        # `next_generation()` es la única fuente de la generación monotónica
        # por conexión cuando el owner la inyecta.
        self._on_disconnect = on_disconnect
        self._next_generation = next_generation
        self._active_generation = 0
        self._on_mark_invalid = on_mark_invalid
        self._mark_source_failed = False

        self._queue_maxsize = queue_maxsize
        self._stream_policies: dict[str, _StreamPolicy] = {
            "aggTrade": _StreamPolicy(
                queue_maxsize=max(queue_maxsize, WS_AGG_TRADE_QUEUE_MAXSIZE),
            ),
            "depth": _StreamPolicy(
                # `max`: WS_DEPTH_QUEUE_MAXSIZE actúa como PISO ahora que
                # mantenemos cadena de secuencia U/u/pu en DOMProcessor.
                queue_maxsize=max(queue_maxsize, WS_DEPTH_QUEUE_MAXSIZE),
                # latest_only=False: con latest_only=True, _drain_queue() en
                # _enqueue() VACIABA la cola previa por cada evento nuevo —
                # rompía la cadena pu↔last_u cuando el handler tardaba más de
                # 100ms (común con push_depth + snapshot del scheduler). Ahora
                # procesamos todos los diffs en orden. Si bajo carga extrema
                # la cola se llena, Data recibe un corte explícito por el hook
                # de pérdida antes de que otro diff llegue al owner.
                latest_only=False,
            ),
            "markPrice": _StreamPolicy(
                queue_maxsize=min(queue_maxsize, WS_MARK_PRICE_QUEUE_MAXSIZE),
                latest_only=True,
            ),
            "forceOrder": _StreamPolicy(
                queue_maxsize=min(queue_maxsize, WS_FORCE_ORDER_QUEUE_MAXSIZE),
            ),
        }
        self._queues: dict[str, asyncio.Queue[_QueuedMessage]] = {
            stream: asyncio.Queue(maxsize=self._stream_policies[stream].queue_maxsize)
            for stream in _STREAM_HANDLERS
        }
        self._stream_stats: dict[str, dict[str, float | int]] = {
            stream: _new_stream_stats() for stream in _STREAM_HANDLERS
        }
        self._last_pressure_log_at: dict[str, float] = {stream: 0.0 for stream in _STREAM_HANDLERS}

        self._running = False
        self._connected = False
        self._task: asyncio.Task | None = None
        self._worker_tasks: list[asyncio.Task] = []
        self._reconnect_delay = float(WS_RECONNECT_DELAY)

        # H9.1: contadores de reconexión/desconexión — antes solo se podían
        # derivar contando líneas de log ("cerrado limpiamente"/"Error en
        # WebSocket"/"conectado a Binance"). C1: `reconnect_count` cuenta
        # CICLOS LÓGICOS drop→reconexión (consistente con `disconnect_count`),
        # NO conexiones de socket — en producción hay DOS URLs (public+market)
        # y contar por socket duplicaba la tasa real. La conexión inicial no
        # cuenta (un arranque fresco no es una reconexión). Timestamps en
        # wall-clock (`time.time()`) — telemetría pura para observabilidad,
        # nunca alimentan el pipeline de indicadores/señales.
        self._disconnect_count = 0
        self._reconnect_count = 0
        self._last_disconnect_ts: float | None = None
        self._last_reconnect_ts: float | None = None
        # True tras una desconexión contada: el próximo socket que se
        # establezca consume el flag y cuenta UNA reconexión lógica.
        self._pending_reconnect = False

    @property
    def is_connected(self) -> bool:
        """Retorna True si el WebSocket está actualmente conectado."""
        return self._connected

    def start(self) -> asyncio.Task:
        """Inicia el bucle de conexión como asyncio Task.

        Returns:
            La Task creada.
        """
        if self._task and not self._task.done():
            return self._task

        self._running = True
        self._ensure_workers()
        self._task = asyncio.create_task(self._run_loop(), name="binance-ws")
        return self._task

    async def stop(self) -> None:
        """Detiene el bucle de conexión de forma limpia."""
        self._running = False
        self._notify_disconnect(self._active_generation)
        self._active_generation = 0
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

        await self._stop_workers()
        self._connected = False
        logger.info("BinanceWSManager detenido")

    def get_stats(self) -> dict[str, Any]:
        """Snapshot liviano de colas y consumos para observabilidad."""
        queues: dict[str, dict[str, Any]] = {}
        for stream_name, queue in self._queues.items():
            stats = self._stream_stats[stream_name]
            policy = self._stream_policies[stream_name]
            size = queue.qsize()
            queues[stream_name] = {
                "size": size,
                "maxsize": queue.maxsize,
                "backlog_pct": round((size / queue.maxsize) * 100, 1) if queue.maxsize else 0.0,
                "latest_only": policy.latest_only,
                **stats,
            }

        totals = {
            "enqueued": sum(int(stats["enqueued"]) for stats in self._stream_stats.values()),
            "processed": sum(int(stats["processed"]) for stats in self._stream_stats.values()),
            "dropped": sum(int(stats["dropped"]) for stats in self._stream_stats.values()),
            "overflowed": sum(int(stats["overflowed"]) for stats in self._stream_stats.values()),
            "parse_errors": sum(int(stats["parse_errors"]) for stats in self._stream_stats.values()),
            "callback_errors": sum(int(stats["callback_errors"]) for stats in self._stream_stats.values()),
        }

        return {
            "running": self._running,
            "connected": self._connected,
            "reconnect_delay_s": self._reconnect_delay,
            "queue_maxsize": self._queue_maxsize,
            "queues": queues,
            "totals": totals,
            "disconnect_count": self._disconnect_count,
            "reconnect_count": self._reconnect_count,
            "last_disconnect_ts": self._last_disconnect_ts,
            "last_reconnect_ts": self._last_reconnect_ts,
        }

    def _ensure_workers(self) -> None:
        """Arranca workers por stream si aún no existen."""
        alive_workers = [task for task in self._worker_tasks if not task.done()]
        if len(alive_workers) == len(self._worker_tasks) and alive_workers:
            self._worker_tasks = alive_workers
            return

        self._worker_tasks = alive_workers
        for stream_name in _STREAM_HANDLERS:
            self._worker_tasks.append(
                asyncio.create_task(self._stream_worker(stream_name), name=f"binance-ws-{stream_name}")
            )

    async def _stop_workers(self) -> None:
        """Cancela workers y espera su salida limpia."""
        if not self._worker_tasks:
            return

        for task in self._worker_tasks:
            if not task.done():
                task.cancel()

        for task in self._worker_tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception as exc:  # pragma: no cover - defensivo
                logger.debug("Worker WS terminó con error al detener: %s", exc)

        self._worker_tasks.clear()

    async def _run_loop(self) -> None:
        """Bucle principal: conecta, recibe mensajes y reconecta si falla."""
        while self._running:
            try:
                await self._connect_all_and_listen()
                if self._running:
                    logger.warning("WebSocket cerrado limpiamente. Reconectando...")
                    self._disconnect_count += 1
                    self._last_disconnect_ts = time.time()
                    self._pending_reconnect = True
            except asyncio.CancelledError:
                break
            except Exception as exc:
                if not self._running:
                    break
                logger.error("Error en WebSocket: %s. Reconectando en %.0fs.", exc, self._reconnect_delay)
                self._disconnect_count += 1
                self._last_disconnect_ts = time.time()
                self._pending_reconnect = True

            if self._running:
                self._connected = False
                await asyncio.sleep(self._reconnect_delay)
                self._reconnect_delay = min(
                    self._reconnect_delay * 2, float(WS_MAX_RECONNECT_DELAY)
                )

        self._connected = False

    async def _connect_all_and_listen(self) -> None:
        """Conecta una o varias URLs y reinicia el grupo si una falla/cierra."""
        if len(self._urls) == 1:
            await self._connect_and_listen(self._urls[0])
            return

        # Sibling sockets form one logical transport epoch, not competing
        # generations. Any sibling closure invalidates that entire group.
        generation = self._mint_generation()
        self._active_generation = generation
        tasks = [
            asyncio.create_task(self._connect_and_listen(url, generation), name=f"binance-ws-conn-{idx}")
            for idx, url in enumerate(self._urls, start=1)
        ]
        try:
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self._connected = False

    async def _connect_and_listen(
        self, url: str | None = None, generation: int | None = None,
    ) -> None:
        """Establece la conexión WebSocket y encola mensajes hasta desconexión."""
        stream_url = url or self._urls[0]
        if generation is None:
            generation = self._mint_generation()
            self._active_generation = generation
        logger.info("Conectando a: %s", stream_url)

        try:
            async with websockets.connect(
                stream_url,
                ping_interval=WS_PING_INTERVAL,
                ping_timeout=WS_PING_TIMEOUT,
                close_timeout=WS_CLOSE_TIMEOUT,
                max_queue=WS_MAX_QUEUE,
                max_size=WS_MAX_SIZE,
            ) as ws:
                self._connected = True
                self._reconnect_delay = float(WS_RECONNECT_DELAY)  # reset al conectar
                # C1: contar UNA reconexión lógica por ciclo drop→reconexión —
                # el primer socket del grupo que reconecta consume el flag; los
                # demás sockets del mismo ciclo (multi-URL) no vuelven a contar.
                if self._pending_reconnect:
                    self._pending_reconnect = False
                    self._reconnect_count += 1
                    self._last_reconnect_ts = time.time()
                logger.info("WebSocket conectado a Binance Futures: %s", stream_url)

                async for raw_message in ws:
                    if not self._running:
                        break
                    self._dispatch_raw_message(raw_message, generation)
        finally:
            if self._active_generation == generation:
                self._active_generation = 0
            self._notify_disconnect(generation)

    def _mint_generation(self) -> int:
        """Genera un entero monotónico para ESTA conexión/reader."""
        self._mark_source_failed = False
        if self._next_generation is not None:
            return int(self._next_generation())
        return next(_GENERATION_SEQ)

    @property
    def mark_source_generation(self) -> int:
        """Independent export eligibility, even when an owner hook fails."""
        if not self._running or self._mark_source_failed:
            return 0
        return self._active_generation

    def _notify_mark_invalid(self, item: _QueuedMessage) -> None:
        if self._on_mark_invalid is None:
            if item.generation == self._active_generation:
                self._mark_source_failed = True
            return
        try:
            event_time = item.data.get("E") if isinstance(item.data, dict) else None
            self._on_mark_invalid(item.generation, event_time)
        except Exception:
            if item.generation == self._active_generation:
                self._mark_source_failed = True

    def _notify_disconnect(self, generation: int) -> None:
        """Notifica la caída de UNA conexión sin romper el reconnect."""
        if self._on_disconnect is None:
            return
        try:
            self._on_disconnect(generation)
        except Exception as exc:  # pragma: no cover - defensivo
            logger.warning("Error en hook de desconexión WS: %s", exc)

    def _dispatch_raw_message(self, raw: str | bytes, generation: int = 0) -> None:
        """Identifica el stream y encola el payload sin bloquear el reader."""
        try:
            message = json.loads(raw)
        except json.JSONDecodeError:
            preview = raw[:100] if isinstance(raw, (bytes, bytearray)) else str(raw)[:100]
            logger.warning("Mensaje no JSON recibido: %r", preview)
            return

        stream_name: str = message.get("stream", "")
        data: dict[str, Any] = message.get("data", {})

        if "aggTrade" in stream_name:
            self._enqueue("aggTrade", data, generation)
        elif "depth" in stream_name:
            self._enqueue("depth", data, generation)
        elif "markPrice" in stream_name:
            self._enqueue("markPrice", data, generation)
        elif "forceOrder" in stream_name:
            self._enqueue("forceOrder", data, generation)

    def _enqueue(self, stream_name: str, data: dict[str, Any], generation: int = 0) -> None:
        """Encola un mensaje aplicando backpressure con drop-oldest controlado."""
        queue = self._queues[stream_name]
        stats = self._stream_stats[stream_name]
        policy = self._stream_policies[stream_name]
        item = _QueuedMessage(
            stream_name=stream_name,
            data=data,
            received_perf=time.perf_counter(),
            generation=generation,
        )

        dropped = 0

        if policy.latest_only:
            dropped += self._drain_queue(queue)

        while True:
            try:
                queue.put_nowait(item)
                break
            except asyncio.QueueFull:
                if stream_name == "aggTrade":
                    stats["overflowed"] = int(stats["overflowed"]) + 1
                    logger.error(
                        "Backlog WS '%s' agotado (%d/%d): se rechaza el nuevo trade para evitar "
                        "recorte silencioso de datos críticos. processed=%d",
                        stream_name,
                        queue.qsize(),
                        queue.maxsize,
                        int(stats["processed"]),
                    )
                    raise RuntimeError(f"aggTrade queue overflow at {queue.qsize()}/{queue.maxsize}")

                try:
                    queue.get_nowait()
                    queue.task_done()
                    dropped += 1
                except asyncio.QueueEmpty:
                    continue

        if dropped:
            if stream_name == "depth" and self._on_depth_lost is not None:
                self._on_depth_lost(generation)
            stats["dropped"] = int(stats["dropped"]) + dropped
            if self._should_log_pressure(stream_name, dropped=dropped):
                log_fn = logger.debug if stream_name == "depth" else logger.warning
                log_fn(
                    "Backpressure WS '%s': cola ajustada (%d/%d), se descartaron %d mensajes. "
                    "processed=%d latest_only=%s",
                    stream_name,
                    queue.qsize(),
                    queue.maxsize,
                    dropped,
                    int(stats["processed"]),
                    policy.latest_only,
                )

        stats["enqueued"] = int(stats["enqueued"]) + 1
        stats["max_backlog"] = max(int(stats["max_backlog"]), queue.qsize())

    def _drain_queue(self, queue: asyncio.Queue[_QueuedMessage], keep_last: int = 0) -> int:
        """Vacía una cola hasta dejar `keep_last` elementos pendientes."""
        dropped = 0
        while queue.qsize() > keep_last:
            try:
                queue.get_nowait()
                queue.task_done()
                dropped += 1
            except asyncio.QueueEmpty:
                break
        return dropped

    def _should_log_pressure(self, stream_name: str, *, dropped: int = 0) -> bool:
        """Evita spam de logs sin perder observabilidad."""
        now = time.perf_counter()
        last_logged = self._last_pressure_log_at[stream_name]
        if dropped > 5 or (now - last_logged) >= WS_BACKLOG_WARN_THROTTLE_SECONDS:
            self._last_pressure_log_at[stream_name] = now
            return True
        return False

    async def _stream_worker(self, stream_name: str) -> None:
        """Procesa una cola por stream sin bloquear el reader principal."""
        queue = self._queues[stream_name]
        parser, callback_attr = _STREAM_HANDLERS[stream_name]
        stats = self._stream_stats[stream_name]

        while self._running:
            try:
                item = await queue.get()
            except asyncio.CancelledError:
                break

            started_at = time.perf_counter()
            queue_delay_s = started_at - item.received_perf
            stats["max_queue_delay_s"] = max(float(stats["max_queue_delay_s"]), queue_delay_s)

            try:
                if queue_delay_s >= WS_SLOW_MESSAGE_WARN_SECONDS:
                    if self._should_log_pressure(stream_name):
                        logger.warning(
                            "Backlog WS '%s': espera %.3fs antes de procesar (cola=%d/%d, drops=%d)",
                            stream_name,
                            queue_delay_s,
                            queue.qsize(),
                            queue.maxsize,
                            int(stats["dropped"]),
                        )

                aligned_depth = stream_name == "depth" and self._on_depth_lost is not None
                if aligned_depth and item.generation != self._active_generation:
                    continue
                parsed = parser(item.data)
                if stream_name == "markPrice":
                    # Sello inmutable capturado por el reader al conectar: viaja
                    # por la cola -> callback de mark -> FIFO crítico sin que un
                    # reader viejo pueda re-sellarse con la generación global.
                    parsed["source_generation"] = item.generation
                elif aligned_depth:
                    parsed["source_generation"] = item.generation
                callback = getattr(self, callback_attr)
                if callback:
                    await callback(parsed)

                stats["processed"] = int(stats["processed"]) + 1
            except (KeyError, ValueError, TypeError, OverflowError) as exc:
                if stream_name == "markPrice":
                    self._notify_mark_invalid(item)
                elif stream_name == "depth" and self._on_depth_lost is not None:
                    self._on_depth_lost(item.generation)
                stats["parse_errors"] = int(stats["parse_errors"]) + 1
                logger.warning("Error parseando stream '%s': %s", stream_name, exc)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if stream_name == "markPrice":
                    self._notify_mark_invalid(item)
                elif stream_name == "depth" and self._on_depth_lost is not None:
                    self._on_depth_lost(item.generation)
                stats["callback_errors"] = int(stats["callback_errors"]) + 1
                logger.error(
                    "Error inesperado en handler '%s': %s — mensaje descartado, worker continúa",
                    stream_name,
                    exc,
                    exc_info=True,
                )
            finally:
                queue.task_done()
                elapsed_s = time.perf_counter() - started_at
                stats["max_process_s"] = max(float(stats["max_process_s"]), elapsed_s)
                if elapsed_s >= WS_SLOW_MESSAGE_WARN_SECONDS:
                    if self._should_log_pressure(stream_name):
                        logger.warning(
                            "Consumer WS lento para '%s': %.3fs (umbral=%.3fs, cola=%d/%d)",
                            stream_name,
                            elapsed_s,
                            WS_SLOW_MESSAGE_WARN_SECONDS,
                            queue.qsize(),
                            queue.maxsize,
                        )
