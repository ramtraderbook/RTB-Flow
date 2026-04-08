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
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

from backend.utils.logger import get_logger

logger = get_logger(__name__)

# Timeout para envío a cliente individual (snapshot inicial puede ser grande)
SEND_TIMEOUT = 5.0
# Timeout reducido para broadcasts normales (datos de tick)
BROADCAST_TIMEOUT = 2.0
# Máximo de fallos consecutivos antes de desconectar un cliente zombi
MAX_CONSECUTIVE_FAILURES = 3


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
        # Referencia al estado global de la app (inyectado desde main)
        self._state_provider: Any | None = None
        self._indicator_registry: Any | None = None

    def set_state_provider(self, provider: Any) -> None:
        """Registra el proveedor de estado global para el snapshot inicial."""
        self._state_provider = provider

    def set_indicator_registry(self, registry: Any) -> None:
        """Registra el IndicatorRegistry para forzar indicator_update tras snapshot."""
        self._indicator_registry = registry

    @property
    def client_count(self) -> int:
        """Número de clientes WebSocket actualmente conectados."""
        return len(self._clients)

    async def connect(self, websocket: WebSocket) -> None:
        """Acepta una nueva conexión y envía snapshot inicial."""
        await websocket.accept()
        self._clients.add(websocket)
        self._client_failures[websocket] = 0
        logger.info("Cliente WS conectado. Total: %d", len(self._clients))

        # Enviar snapshot de forma asíncrona (no bloquea el accept)
        if self._state_provider:
            asyncio.create_task(
                self._send_initial_snapshot(websocket),
                name="ws-snapshot",
            )

    async def _send_initial_snapshot(self, websocket: WebSocket) -> None:
        """Envía el snapshot inicial a un nuevo cliente de forma asíncrona."""
        try:
            # Esperar hasta 10s a que los indicadores estén populados
            for _ in range(20):
                await asyncio.sleep(0.5)
                snapshot = self._state_provider.get_snapshot()
                general = snapshot.get("indicators", {}).get("general", {})
                if general.get("price_high_daily", 0) or general.get("vwap_session", 0):
                    break
            else:
                snapshot = self._state_provider.get_snapshot()

            # Serializar en executor para no bloquear el event loop
            loop = asyncio.get_event_loop()
            payload = {"type": "snapshot", "data": sanitize_json_payload(snapshot)}
            serialized = await loop.run_in_executor(
                None, lambda: json.dumps(payload, default=str)
            )
            await asyncio.wait_for(
                websocket.send_text(serialized),
                timeout=SEND_TIMEOUT,
            )
            logger.info("Snapshot inicial enviado (%d bytes)", len(serialized))

            # Forzar indicator_update inmediato con indicadores completos
            if self._indicator_registry:
                ind_snapshot = self._indicator_registry.get_snapshot()
                if ind_snapshot:
                    await asyncio.sleep(0.1)
                    await self._send_to_single(
                        websocket,
                        {"type": "indicator_update", "data": ind_snapshot},
                    )
        except Exception as exc:
            logger.warning("Error al enviar snapshot inicial: %s", exc)
            self._remove_client(websocket)

    def disconnect(self, websocket: WebSocket) -> None:
        """Elimina un cliente desconectado del conjunto."""
        self._remove_client(websocket)

    def _remove_client(self, websocket: WebSocket) -> None:
        """Limpia un cliente del set y del failure tracker."""
        removed = websocket in self._clients
        self._clients.discard(websocket)
        self._client_failures.pop(websocket, None)
        if removed:
            logger.info("Cliente WS desconectado. Total: %d", len(self._clients))

    async def _send_to_single(self, websocket: WebSocket, message: dict, timeout: float = BROADCAST_TIMEOUT) -> bool:
        """Envía un mensaje a un cliente específico con timeout.

        Returns:
            True si se envió correctamente, False si hubo error.
        """
        try:
            sanitized_message = sanitize_json_payload(message)
            await asyncio.wait_for(
                websocket.send_text(json.dumps(sanitized_message, default=str)),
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

        # Tomar snapshot del set de clientes (puede cambiar durante el gather)
        clients = set(self._clients)
        tasks = {ws: asyncio.create_task(self._send_to_single(ws, message)) for ws in clients}

        results = await asyncio.gather(*tasks.values(), return_exceptions=True)

        to_remove: list[WebSocket] = []
        for ws, result in zip(tasks.keys(), results):
            if result is False or isinstance(result, Exception):
                # Incrementar contador de fallos
                count = self._client_failures.get(ws, 0) + 1
                self._client_failures[ws] = count
                if count >= MAX_CONSECUTIVE_FAILURES:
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

    def broadcast_fire_and_forget(self, message: dict) -> None:
        """Lanza broadcast como task fire-and-forget. NUNCA bloquea al caller.

        Este es el método principal que usan todos los helpers (send_price,
        send_trade, etc.). No es async — retorna inmediatamente.
        """
        if not self._clients:
            return
        asyncio.create_task(
            self._broadcast_impl(message),
            name="ws-broadcast",
        )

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

    def send_backtest_progress(self, data: dict) -> None:
        """Envía progreso del backtester al frontend."""
        self.broadcast_fire_and_forget({"type": "backtest_progress", "data": data})

    async def handle_client(self, websocket: WebSocket) -> None:
        """Maneja el ciclo de vida completo de un cliente WebSocket."""
        await self.connect(websocket)
        try:
            while True:
                # Esperar mensajes del cliente (ping/pong o comandos futuros)
                await websocket.receive_text()
        except WebSocketDisconnect:
            pass
        except Exception as exc:
            logger.warning("Error en cliente WS: %s", exc)
        finally:
            self.disconnect(websocket)
