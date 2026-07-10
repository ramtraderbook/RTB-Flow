"""Tracker de Open Interest con polling periódico vía REST."""

from __future__ import annotations

import asyncio
from collections import deque
from typing import TYPE_CHECKING, Any

from backend.config import OI_POLL_INTERVAL, TIMEFRAMES
from backend.utils.logger import get_logger

if TYPE_CHECKING:
    from backend.binance.rest_client import BinanceRESTClient

logger = get_logger(__name__)


class OpenInterestTracker:
    """Mantiene y actualiza el Open Interest de BTCUSDT mediante polling REST.

    Sondea la API cada OI_POLL_INTERVAL segundos y calcula cambios absolutos
    y porcentuales respecto al valor anterior.

    DUPLICACIÓN CONOCIDA (documentada, NO mergear a ciegas): este tracker
    legacy (task ``oi-poll``) y el ``OITracker`` del Módulo General
    (``backend/indicators/general/open_interest.py``, task
    ``oi-tracker-general``) POLLEAN el mismo endpoint de Binance cada 60s en
    el mismo proceso. Se mantienen separados porque alimentan consumidores
    distintos: este tracker alimenta ``_on_period_close`` (columna ``oi`` de
    las métricas en SQLite), las rutas ``/metrics*`` y el fallback del
    snapshot cuando el Módulo General no está; el ``OITracker`` publica las
    ~13 keys ``oi_*`` del Indicator Registry que consume el Signal Engine.
    El costo real es bajo: ambos comparten la MISMA instancia de
    ``BinanceRESTClient`` (httpx con connection pooling), así que no hay
    churn de conexiones TCP — son 2 GETs livianos por minuto en total,
    dentro del rate limit (la regla "no bajar de 60s" es por poller).
    Unificarlos requeriría rutear estos consumidores al ``OITracker``
    (cambio de datos live) — deuda consciente, no un descuido.
    """

    def __init__(self, rest_client: BinanceRESTClient) -> None:
        self._client = rest_client
        self._last_oi: float = 0.0
        self._timestamp: int = 0

        # Historial por timeframe: últimos 50 valores
        self._history: dict[str, deque] = {
            tf: deque(maxlen=50) for tf in TIMEFRAMES
        }

        self._task: asyncio.Task | None = None
        self._on_update: Any | None = None  # callback async opcional

    def set_update_callback(self, callback: Any) -> None:
        """Registra un callback async que se llama cuando se actualiza el OI.

        Args:
            callback: Coroutine function que recibe un dict con los datos actuales.
        """
        self._on_update = callback

    @property
    def current(self) -> dict:
        """Retorna el estado actual del Open Interest."""
        return {
            "oi": self._last_oi,
            "timestamp": self._timestamp,
        }

    def get_history(self, timeframe: str) -> list[dict]:
        """Retorna el historial de OI para un timeframe.

        Args:
            timeframe: Clave del timeframe.

        Returns:
            Lista de snapshots OI ordenados de más antiguo a más reciente.
        """
        return list(self._history.get(timeframe, []))

    async def poll(self) -> None:
        """Realiza una consulta REST y actualiza los valores de OI."""
        try:
            data = await self._client.get_open_interest()
            new_oi = data["oi"]
            self._timestamp = data["timestamp"]

            self._last_oi = new_oi

            # Guardar en historial de todos los timeframes
            snapshot = {"oi": new_oi, "timestamp": self._timestamp}
            for tf_deque in self._history.values():
                tf_deque.append(snapshot)

            if self._on_update:
                await self._on_update(self.current)

        except Exception as exc:
            logger.error("Error al obtener Open Interest: %s", exc)

    async def _poll_loop(self) -> None:
        """Bucle de polling que ejecuta poll() cada OI_POLL_INTERVAL segundos."""
        logger.info("Iniciando polling de Open Interest cada %ds", OI_POLL_INTERVAL)
        while True:
            await self.poll()
            await asyncio.sleep(OI_POLL_INTERVAL)

    def start_polling(self) -> asyncio.Task:
        """Inicia el bucle de polling como asyncio Task.

        Returns:
            La Task creada.
        """
        self._task = asyncio.create_task(self._poll_loop(), name="oi-poll")
        return self._task

    async def stop(self) -> None:
        """Detiene el bucle de polling."""
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
