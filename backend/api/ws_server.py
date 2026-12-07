"""WebSocket server para enviar datos en tiempo real al frontend.

Principio arquitectónico: El frontend es un ESPECTADOR DESCARTABLE.
Los broadcasts NUNCA bloquean el pipeline de datos de Binance ni el Motor de Señales.
Todos los envíos al frontend son fire-and-forget via asyncio.create_task().
"""

from __future__ import annotations

import asyncio
import json
import time
import math
from contextlib import contextmanager
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from backend.utils.logger import get_logger

logger = get_logger(__name__)

# Timeout para envío a cliente individual (snapshot inicial puede ser grande)
SEND_TIMEOUT = 8.0
# Timeout reducido para broadcasts normales (datos de tick)
BROADCAST_TIMEOUT = 3.5
# Máximo de fallos consecutivos antes de desconectar un cliente zombi.
# Se mantiene más alto para tolerar glitches transitorios de red o del navegador.
MAX_CONSECUTIVE_FAILURES = 6


class BroadcastQueue:
    """Buffer que desacopla la encolación de mensajes del envío a los clientes."""

    def __init__(self, maxsize: int = 256) -> None:
        self._queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=maxsize)
        self._total_dropped: int = 0
        self._interval_dropped: int = 0
        self._interval_enqueued: int = 0

    def enqueue(self, message: dict[str, Any]) -> None:
        """Inserta sin bloquear; si está llena, elimina el mensaje más antiguo."""
        self._interval_enqueued += 1
        while True:
            try:
                self._queue.put_nowait(message)
                break
            except asyncio.QueueFull:
                self._drop_oldest()

    def _drop_oldest(self) -> None:
        try:
            self._queue.get_nowait()
        except asyncio.QueueEmpty:
            return
        self._total_dropped += 1
        self._interval_dropped += 1

    def stats(self, *, reset: bool = True) -> tuple[int, int, float]:
        """Retorna stats actuales (queue_size, dropped, drop_rate_pct)."""
        queue_size = self._queue.qsize()
        dropped = self._interval_dropped
        enqueued = self._interval_enqueued
        drop_rate_pct = (dropped / enqueued * 100.0) if enqueued else 0.0
        if reset:
            self._interval_dropped = 0
            self._interval_enqueued = 0
        return queue_size, dropped, drop_rate_pct

    async def worker(self, manager: "ConnectionManager") -> None:
        """Task que consume mensajes y los envía al ConnectionManager."""
        try:
            while True:
                message = await self._queue.get()
                try:
                    await manager._broadcast_impl(message)
                except Exception as exc:  # pragma: no cover - telemetry guard
                    logger.warning("Error entregando mensaje de broadcast: %s", exc)
        except asyncio.CancelledError:
            raise

    async def stats_loop(self) -> None:
        """Loggea estado de la cola cada ~60 segundos (queue_size, dropped, drop_rate)."""
        try:
            while True:
                await asyncio.sleep(60)
                queue_size, dropped, drop_rate = self.stats()
                logger.info(
                    "BroadcastQueue stats: queue_size=%d, dropped=%d, drop_rate=%.2f%%",
                    queue_size,
                    dropped,
                    drop_rate,
                )
        except asyncio.CancelledError:
            return


def sanitize_json_payload(obj: Any) -> Any:
    """Reemplaza NaN e Infinity por None para evitar errores en JSON.parse del frontend."""
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return None
        return obj
    elif isinstance(obj, dict):
        return {k: sanitize_json_payload(v) for k, v in obj.items()}
    elif isinstance(obj, (list, tuple)):
        return [sanitize_json_payload(v) for v in obj]
    return obj


def is_websocket_disconnected(websocket: WebSocket) -> bool:
    """Indica si el websocket ya fue desconectado por el cliente o el servidor."""
    client_state = getattr(websocket, "client_state", None)
    application_state = getattr(websocket, "application_state", None)
    return client_state == WebSocketState.DISCONNECTED or application_state == WebSocketState.DISCONNECTED


class ConnectionManager:
    """Gestiona conexiones WebSocket de múltiples clientes simultáneos.

    GARANTÍA: Ningún método de envío bloquea al caller. Los broadcasts
    se ejecutan como tasks independientes (fire-and-forget). Si un cliente
    está muerto o lento, se desconecta automáticamente sin afectar al
    pipeline de datos de Binance ni al Motor de Señales.
    """

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        # Contador de fallos consecutivos por cliente para detectar zombies
        self._client_failures: dict[WebSocket, int] = {}
        # Clientes que ya fallaron y están pendientes de limpieza
        self._pending_disconnects: set[WebSocket] = set()
        # Switch de aislamiento runtime: cuando está apagado se suprime la presión
        # de broadcasts hacia el frontend sin afectar la ingestión interna.
        self._broadcast_pressure_enabled: bool = True
        self._suppressed_broadcasts: int = 0
        # Referencia al estado global de la app (inyectado desde main)
        self._state_provider: Any | None = None
        self._indicator_registry: Any | None = None
        self._telemetry: Any | None = None
        self._broadcast_queue: BroadcastQueue | None = None
        # Mensajes de alta frecuencia que se coalescen al último valor
        self._coalesced_message_types: set[str] = {
            "price",
            "delta_update",
            "vwap_update",
            "oi_update",
            "dom_update",
            "indicator_update",
            "orderflow_absorption",
            "orderflow_squeeze",
            "orderflow_cascade",
            "orderflow_sweep",
            "depth_alert",
            "signal_engine_status",
            "context_update",
            "data_health_alert",
            "generator_progress",
            "backtest_progress",
            "passive_levels_update",  # throttle 1Hz, coalescing = último snapshot
        }
        self._pending_coalesced: dict[str, dict] = {}
        self._coalesced_tasks: dict[str, asyncio.Task] = {}

    def set_state_provider(self, provider: Any) -> None:
        """Registra el proveedor de estado global para el snapshot inicial."""
        self._state_provider = provider

    def set_indicator_registry(self, registry: Any) -> None:
        """Registra el IndicatorRegistry para forzar indicator_update tras snapshot."""
        self._indicator_registry = registry

    def set_indicator_snapshot_provider(self, provider: Any) -> None:
        self._indicator_snapshot_provider = provider

    def set_telemetry(self, telemetry: Any) -> None:
        """Registra la telemetría runtime para medir broadcasts y snapshots."""
        self._telemetry = telemetry

    def set_broadcast_queue(self, queue: BroadcastQueue) -> None:
        """Enlaza la cola de broadcast que alimenta el worker."""
        self._broadcast_queue = queue

    def set_broadcast_pressure_enabled(self, enabled: bool) -> None:
        """Activa o suprime la presión de broadcasts hacia el frontend.

        Cuando se desactiva, se limpian los mensajes coalescidos pendientes para
        que el cambio sea efectivo casi de inmediato y sirva para test de
        aislamiento runtime.
        """
        self._broadcast_pressure_enabled = enabled
        if enabled:
            return

        self._pending_coalesced.clear()
        for task in self._coalesced_tasks.values():
            task.cancel()
        self._coalesced_tasks.clear()

    @property
    def broadcast_pressure_enabled(self) -> bool:
        """Indica si los broadcasts al frontend están habilitados."""
        return self._broadcast_pressure_enabled

    def get_runtime_state(self) -> dict[str, Any]:
        """Estado resumido del runtime del servidor WS frontend."""
        return {
            "broadcast_pressure_enabled": self._broadcast_pressure_enabled,
            "suppressed_broadcasts": self._suppressed_broadcasts,
            "clients": len(self._clients),
            "pending_coalesced_types": len(self._pending_coalesced),
        }

    def _record_telemetry(self, stage: str, duration_ms: float, metadata: dict[str, Any] | None = None) -> None:
        if self._telemetry:
            self._telemetry.record_stage(stage, duration_ms, metadata=metadata)

    @contextmanager
    def _telemetry_span(self, stage: str, metadata: dict[str, Any] | None = None):
        start = time.perf_counter()
        try:
            yield
        finally:
            self._record_telemetry(stage, (time.perf_counter() - start) * 1000.0, metadata=metadata)

    @property
    def client_count(self) -> int:
        """Número de clientes WebSocket actualmente conectados."""
        return len(self._clients)

    async def connect(self, websocket: WebSocket) -> None:
        """Acepta una nueva conexión y envía snapshot inicial."""
        await websocket.accept()
        self._clients.add(websocket)
        self._client_failures[websocket] = 0
        self._pending_disconnects.discard(websocket)
        logger.info("Cliente WS conectado. Total: %d", len(self._clients))

        # Enviar snapshot de forma asíncrona (no bloquea el accept)
        if self._state_provider:
            asyncio.create_task(
                self._send_initial_snapshot(websocket),
                name="ws-snapshot",
            )

    async def _send_initial_snapshot(self, websocket: WebSocket) -> None:
        """Envía el snapshot inicial a un nuevo cliente de forma asíncrona."""
        if not self._broadcast_pressure_enabled:
            self._suppressed_broadcasts += 1
            self._record_telemetry(
                "ws.snapshot.suppressed",
                0.0,
                {"clients": len(self._clients)},
            )
            return

        try:
            if not self._state_provider:
                return

            snapshot: dict[str, Any] = {}
            # Esperar hasta 10s a que los indicadores estén populados
            for _ in range(20):
                await asyncio.sleep(0.5)
                if is_websocket_disconnected(websocket):
                    return
                snapshot = await self._gather_state_snapshot()
                general = snapshot.get("indicators", {}).get("general", {})
                if general.get("price_high_daily", 0) or general.get("vwap_session", 0):
                    break
            else:
                snapshot = await self._gather_state_snapshot()

            if is_websocket_disconnected(websocket):
                return

            # En modo node, no enviar indicadores legacy en el snapshot inicial.
            provider = getattr(self, '_indicator_snapshot_provider', None)
            if provider:
                snapshot = dict(snapshot)
                snapshot['indicators'] = provider(snapshot.get('indicators', {}))

            # Serializar en executor para no bloquear el event loop
            loop = asyncio.get_event_loop()
            payload = {"type": "snapshot", "data": sanitize_json_payload(snapshot)}
            with self._telemetry_span("ws.snapshot.serialize", {"clients": len(self._clients)}):
                serialized = await loop.run_in_executor(
                    None, lambda: json.dumps(payload, default=str)
                )
            if is_websocket_disconnected(websocket):
                return
            with self._telemetry_span("ws.snapshot.send", {"clients": len(self._clients), "bytes": len(serialized)}):
                await asyncio.wait_for(
                    websocket.send_text(serialized),
                    timeout=SEND_TIMEOUT,
                )
            logger.info("Snapshot inicial enviado (%d bytes)", len(serialized))

            # Forzar indicator_update inmediato con indicadores completos
            if self._indicator_registry:
                provider = getattr(self, '_indicator_snapshot_provider', None)
                ind_snapshot = (provider() if provider else
                                self._indicator_registry.get_frontend_snapshot())
                if ind_snapshot:
                    await asyncio.sleep(0.1)
                    await self._send_to_single(
                        websocket,
                        {"type": "indicator_update", "data": ind_snapshot},
                    )
        except (WebSocketDisconnect, RuntimeError):
            logger.debug("Cliente WS se desconectó antes de completar el snapshot inicial")
            self._remove_client(websocket)
        except Exception as exc:
            if is_websocket_disconnected(websocket):
                logger.debug("Cliente WS desconectado durante el snapshot inicial: %s", exc)
            else:
                logger.warning("Error al enviar snapshot inicial: %s", exc)
            self._remove_client(websocket)

    async def _gather_state_snapshot(self) -> dict[str, Any]:
        """Obtiene el snapshot global sin bloquear el loop principal."""
        if not self._state_provider:
            return {}
        with self._telemetry_span("ws.snapshot.gather", {"clients": len(self._clients)}):
            return await asyncio.to_thread(self._state_provider.get_snapshot)

    def disconnect(self, websocket: WebSocket) -> None:
        """Elimina un cliente desconectado del conjunto."""
        self._remove_client(websocket)

    def _remove_client(self, websocket: WebSocket, *, log: bool = True) -> None:
        """Limpia un cliente del set y del failure tracker."""
        removed = websocket in self._clients
        self._clients.discard(websocket)
        self._client_failures.pop(websocket, None)
        self._pending_disconnects.discard(websocket)
        if removed and log:
            logger.info("Cliente WS desconectado. Total: %d", len(self._clients))

    def _prune_disconnected_clients(self) -> int:
        """Elimina clientes ya caídos antes de intentar nuevos broadcasts."""
        stale = [
            websocket
            for websocket in self._clients
            if websocket in self._pending_disconnects or is_websocket_disconnected(websocket)
        ]
        for websocket in stale:
            self._remove_client(websocket, log=False)
        return len(stale)

    async def _send_to_single(self, websocket: WebSocket, message: dict, timeout: float = BROADCAST_TIMEOUT) -> bool:
        """Envía un mensaje a un cliente específico con timeout.

        Returns:
            True si se envió correctamente, False si hubo error.
        """
        try:
            if websocket in self._pending_disconnects or is_websocket_disconnected(websocket):
                return False
            sanitized_message = sanitize_json_payload(message)
            with self._telemetry_span(
                "ws.broadcast.serialize",
                {
                    "message_type": message.get("type"),
                    "clients": len(self._clients),
                },
            ):
                serialized = json.dumps(sanitized_message, default=str)
            with self._telemetry_span(
                "ws.broadcast.send",
                {
                    "message_type": message.get("type"),
                    "clients": len(self._clients),
                    "bytes": len(serialized),
                },
            ):
                await asyncio.wait_for(
                    websocket.send_text(serialized),
                    timeout=timeout,
                )
            # Reset failure counter on success
            self._client_failures[websocket] = 0
            return True
        except (asyncio.TimeoutError, WebSocketDisconnect, RuntimeError):
            return False
        except Exception:
            return False

    async def _broadcast_impl(self, message: dict) -> None:
        """Implementación interna del broadcast. Se ejecuta como task independiente.

        Envía a todos los clientes en paralelo. Los que fallan se rastrean
        y se desconectan si superan MAX_CONSECUTIVE_FAILURES.
        """
        if not self._clients:
            return

        if not self._broadcast_pressure_enabled:
            self._suppressed_broadcasts += 1
            self._record_telemetry(
                "ws.broadcast.suppressed",
                0.0,
                {
                    "message_type": message.get("type"),
                    "clients": len(self._clients),
                },
            )
            return

        message_type = message.get("type")
        start = time.perf_counter()

        self._prune_disconnected_clients()
        if not self._clients:
            return

        # Tomar snapshot del set de clientes (puede cambiar durante el gather)
        clients = {
            websocket
            for websocket in self._clients
            if websocket not in self._pending_disconnects and not is_websocket_disconnected(websocket)
        }
        if not clients:
            return

        tasks = {ws: asyncio.create_task(self._send_to_single(ws, message)) for ws in clients}

        results = await asyncio.gather(*tasks.values(), return_exceptions=True)

        to_remove: list[WebSocket] = []
        for ws, result in zip(tasks.keys(), results):
            if result is False or isinstance(result, Exception):
                if ws in self._pending_disconnects:
                    continue
                # Incrementar contador de fallos
                count = self._client_failures.get(ws, 0) + 1
                self._client_failures[ws] = count
                if count >= MAX_CONSECUTIVE_FAILURES:
                    self._pending_disconnects.add(ws)
                    to_remove.append(ws)
            # Si result es True, _send_to_single ya reseteó el counter

        if to_remove:
            # Un solo log con el conteo total en vez de N líneas individuales.
            # Evita spam cuando múltiples clientes zombi se detectan en el mismo ciclo
            # (ej: el frontend se recargó con varias conexiones abiertas).
            logger.warning(
                "%d cliente(s) WS zombi desconectado(s) (%d fallos consecutivos)",
                len(to_remove), MAX_CONSECUTIVE_FAILURES,
            )
            for ws in to_remove:
                self._remove_client(ws)

        self._record_telemetry(
            "ws.broadcast.total",
            (time.perf_counter() - start) * 1000.0,
            {
                "message_type": message_type,
                "clients": len(clients),
                "removed": len(to_remove),
            },
        )

        self._record_telemetry(
            f"ws.broadcast.{message_type or 'unknown'}",
            (time.perf_counter() - start) * 1000.0,
            {
                "clients": len(clients),
                "removed": len(to_remove),
            },
        )

    async def _drain_coalesced_type(self, message_type: str) -> None:
        """Bombea solo el último mensaje pendiente de un tipo de alto volumen."""
        try:
            while True:
                message = self._pending_coalesced.pop(message_type, None)
                if message is None:
                    break
                if self._broadcast_queue:
                    self._broadcast_queue.enqueue(message)
                await asyncio.sleep(0)
        finally:
            self._coalesced_tasks.pop(message_type, None)

    def broadcast_fire_and_forget(self, message: dict) -> None:
        """Lanza broadcast como task fire-and-forget. NUNCA bloquea al caller.

        Este es el método principal que usan todos los helpers (send_price,
        send_trade, etc.). No es async — retorna inmediatamente.
        """
        if not self._clients or not self._broadcast_queue:
            return

        if not self._broadcast_pressure_enabled:
            self._suppressed_broadcasts += 1
            self._record_telemetry(
                "ws.broadcast.suppressed",
                0.0,
                {
                    "message_type": message.get("type"),
                    "clients": len(self._clients),
                },
            )
            return

        message_type = message.get("type")
        if message_type in self._coalesced_message_types:
            self._pending_coalesced[message_type] = message
            task = self._coalesced_tasks.get(message_type)
            if task and not task.done():
                return
            self._coalesced_tasks[message_type] = asyncio.create_task(
                self._drain_coalesced_type(message_type),
                name=f"ws-coalesce-{message_type}",
            )
            return

        self._broadcast_queue.enqueue(message)

    # ── Helpers de broadcast por tipo (NINGUNO es async, todos fire-and-forget) ──

    def send_price(self, data: dict) -> None:
        """Envía actualización de precio (markPrice stream, cada ~1s)."""
        self.broadcast_fire_and_forget({"type": "price", "data": data})

    def send_trade(self, data: dict) -> None:
        """Envía un trade agresivo significativo (>= 0.01 BTC)."""
        self.broadcast_fire_and_forget({"type": "trade", "data": data})

    def send_delta_update(self, data: dict) -> None:
        """Envía actualización de delta/vwap (parcial o cierre de periodo)."""
        self.broadcast_fire_and_forget({"type": "delta_update", "data": data})

    def send_vwap_update(self, data: dict) -> None:
        """Envía actualización de VWAP."""
        self.broadcast_fire_and_forget({"type": "vwap_update", "data": data})

    def send_oi_update(self, data: dict) -> None:
        """Envía actualización de Open Interest (cada ~60s)."""
        self.broadcast_fire_and_forget({"type": "oi_update", "data": data})

    def send_dom_update(self, data: dict) -> None:
        """Envía snapshot del DOM agrupado (throttled a ~500ms)."""
        self.broadcast_fire_and_forget({"type": "dom_update", "data": data})

    def send_liquidation(self, data: dict) -> None:
        """Envía evento de liquidación forzada (esporádico)."""
        self.broadcast_fire_and_forget({"type": "liquidation", "data": data})

    def send_indicator_update(self, data: dict) -> None:
        """Envía actualización de indicadores del módulo general."""
        self.broadcast_fire_and_forget({"type": "indicator_update", "data": data})

    def send_orderflow_alert(self, data: dict) -> None:
        """Envía alerta P1 de order flow inmediatamente."""
        self.broadcast_fire_and_forget({"type": data["type"], "data": data["data"]})

    def send_depth_alert(self, data: dict) -> None:
        """Envía alerta del módulo depth inmediatamente."""
        self.broadcast_fire_and_forget({"type": "depth_alert", "data": data.get("data", data)})

    def send_signal(self, data: dict) -> None:
        """Envía señal de trading al frontend."""
        self.broadcast_fire_and_forget({"type": "signal", "data": data})

    def send_signal_engine_status(self, data: dict) -> None:
        """Envía estado del motor de señales al frontend."""
        self.broadcast_fire_and_forget({"type": "signal_engine_status", "data": data})

    def send_context_update(self, data: dict) -> None:
        """Envía resumen del ContextState al frontend cuando se recalcula el contexto 4H."""
        self.broadcast_fire_and_forget({"type": "context_update", "data": data})

    def send_data_health_alert(self, data: dict) -> None:
        """Envía alerta de cambio de estado de frescura (fresh→stale o stale→fresh)."""
        self.broadcast_fire_and_forget({"type": "data_health_alert", "data": data})

    def send_generator_progress(self, data: dict) -> None:
        """Envía progreso del generador de estrategias al frontend."""
        self.broadcast_fire_and_forget({"type": "generator_progress", "data": data})

    def send_llm_activity(self, data: dict) -> None:
        """Envía actividad granular del loop LLM al frontend (step-level)."""
        self.broadcast_fire_and_forget({"type": "llm_activity", "data": data})

    def send_backtest_progress(self, data: dict) -> None:
        """Envía progreso del backtester al frontend."""
        self.broadcast_fire_and_forget({"type": "backtest_progress", "data": data})

    def send_passive_levels_update(self, data: dict) -> None:
        """Envía snapshot de niveles pasivos al frontend (throttled 1Hz via coalescing).

        Schema del payload `data`:
            ts (float): timestamp servidor epoch s
            current_price (float): precio mid actual
            preset (str): TIGHT | MEDIUM | WIDE
            bucket_size (float): tamaño de bucket en USD
            window_pct (float): % de ventana por lado
            min_persistence_seconds (int): filtro anti-spoofing
            bids (list): top-10 BID walls ordenados por z-score desc
            asks (list): top-10 ASK walls ordenados por z-score desc
        """
        self.broadcast_fire_and_forget({"type": "passive_levels_update", "data": data})

    async def handle_client(self, websocket: WebSocket) -> None:
        """Maneja el ciclo de vida completo de un cliente WebSocket."""
        await self.connect(websocket)
        try:
            while True:
                # Esperar mensajes del cliente (heartbeat o comandos futuros)
                raw_message = await websocket.receive_text()
                try:
                    message = json.loads(raw_message)
                except Exception:
                    continue

                if not isinstance(message, dict):
                    continue

                if message.get("type") == "ping":
                    await websocket.send_text(
                        json.dumps({
                            "type": "pong",
                            "data": {
                                "timestamp": int(time.time() * 1000),
                                "echo": message.get("timestamp"),
                            },
                        })
                    )
        except WebSocketDisconnect:
            pass
        except Exception as exc:
            logger.warning("Error en cliente WS: %s", exc)
        finally:
            self.disconnect(websocket)
