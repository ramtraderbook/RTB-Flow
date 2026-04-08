"""WebSocket Manager para los 4 streams combinados de Binance Futures."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Coroutine
from typing import Any

import websockets
import websockets.exceptions

from backend.binance.stream_parser import (
    parse_agg_trade,
    parse_depth,
    parse_force_order,
    parse_mark_price,
)
from backend.config import WS_MAX_RECONNECT_DELAY, WS_RECONNECT_DELAY
from backend.utils.logger import get_logger

logger = get_logger(__name__)

TradeCallback = Callable[[dict], Coroutine[Any, Any, None]]
DepthCallback = Callable[[dict], Coroutine[Any, Any, None]]
MarkPriceCallback = Callable[[dict], Coroutine[Any, Any, None]]
LiquidationCallback = Callable[[dict], Coroutine[Any, Any, None]]


class BinanceWSManager:
    """Gestiona la conexión al combined stream de Binance Futures.

    Reconexión automática con backoff exponencial.
    Rutea cada mensaje al callback correspondiente según el nombre del stream.
    """

    def __init__(
        self,
        stream_url: str,
        on_trade: TradeCallback | None = None,
        on_depth: DepthCallback | None = None,
        on_mark_price: MarkPriceCallback | None = None,
        on_liquidation: LiquidationCallback | None = None,
    ) -> None:
        self._url = stream_url
        self._on_trade = on_trade
        self._on_depth = on_depth
        self._on_mark_price = on_mark_price
        self._on_liquidation = on_liquidation

        self._running = False
        self._connected = False
        self._task: asyncio.Task | None = None
        self._reconnect_delay = float(WS_RECONNECT_DELAY)

    @property
    def is_connected(self) -> bool:
        """Retorna True si el WebSocket está actualmente conectado."""
        return self._connected

    def start(self) -> asyncio.Task:
        """Inicia el bucle de conexión como asyncio Task.

        Returns:
            La Task creada.
        """
        self._running = True
        self._task = asyncio.create_task(self._run_loop(), name="binance-ws")
        return self._task

    async def stop(self) -> None:
        """Detiene el bucle de conexión de forma limpia."""
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._connected = False
        logger.info("BinanceWSManager detenido")

    async def _run_loop(self) -> None:
        """Bucle principal: conecta, recibe mensajes y reconecta si falla."""
        while self._running:
            try:
                await self._connect_and_listen()
                # Si llegamos aquí, la conexión cerró limpiamente
                if self._running:
                    logger.warning("WebSocket cerrado limpiamente. Reconectando...")
            except asyncio.CancelledError:
                break
            except Exception as exc:
                if not self._running:
                    break
                logger.error("Error en WebSocket: %s. Reconectando en %.0fs.", exc, self._reconnect_delay)

            if self._running:
                self._connected = False
                await asyncio.sleep(self._reconnect_delay)
                self._reconnect_delay = min(
                    self._reconnect_delay * 2, float(WS_MAX_RECONNECT_DELAY)
                )

        self._connected = False

    async def _connect_and_listen(self) -> None:
        """Establece la conexión WebSocket y procesa mensajes hasta desconexión."""
        logger.info("Conectando a: %s", self._url)

        async with websockets.connect(
            self._url,
            ping_interval=30,
            ping_timeout=60,
            close_timeout=10,
        ) as ws:
            self._connected = True
            self._reconnect_delay = float(WS_RECONNECT_DELAY)  # reset al conectar
            logger.info("WebSocket conectado a Binance Futures")

            async for raw_message in ws:
                if not self._running:
                    break
                await self._handle_message(raw_message)

    async def _handle_message(self, raw: str | bytes) -> None:
        """Parsea y rutea un mensaje del combined stream.

        Args:
            raw: Mensaje crudo del WebSocket (str o bytes).
        """
        try:
            message = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning("Mensaje no JSON recibido: %r", raw[:100])
            return

        stream_name: str = message.get("stream", "")
        data: dict = message.get("data", {})

        try:
            if "aggTrade" in stream_name:
                if self._on_trade:
                    parsed = parse_agg_trade(data)
                    await self._on_trade(parsed)

            elif "depth" in stream_name:
                if self._on_depth:
                    parsed = parse_depth(data)
                    await self._on_depth(parsed)

            elif "markPrice" in stream_name:
                if self._on_mark_price:
                    parsed = parse_mark_price(data)
                    await self._on_mark_price(parsed)

            elif "forceOrder" in stream_name:
                if self._on_liquidation:
                    parsed = parse_force_order(data)
                    await self._on_liquidation(parsed)

        except (KeyError, ValueError, TypeError) as exc:
            logger.warning("Error parseando stream '%s': %s", stream_name, exc)
        except Exception as exc:
            # CRÍTICO: capturar cualquier excepción inesperada del callback
            # para que NO propague y crashee el listener del WebSocket.
            # Un crash aquí significa 5-60s de reconexión → pérdida de señales.
            logger.error(
                "Error inesperado en handler '%s': %s — mensaje descartado, listener continúa",
                stream_name, exc, exc_info=True,
            )
