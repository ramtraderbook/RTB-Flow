"""Agregador de trades por timeframes con cierre de periodos basado en UTC."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from typing import Any

from backend.config import TIMEFRAMES
from backend.engine.delta import DeltaAccumulator, calculate_delta
from backend.engine.vwap import VWAPCalculator, calculate_vwap
from backend.utils.logger import get_logger

logger = get_logger(__name__)

PeriodCloseCallback = Callable[[str, dict], Coroutine[Any, Any, None]]
PeriodOpenCallback = Callable[[str, int], Coroutine[Any, Any, None]]


def _period_start(timestamp_ms: int, duration_seconds: int) -> int:
    """Calcula el timestamp de inicio del periodo que contiene al timestamp dado.

    Args:
        timestamp_ms: Timestamp en milisegundos UTC.
        duration_seconds: Duración del periodo en segundos.

    Returns:
        Timestamp de inicio del periodo en milisegundos UTC.
    """
    ts_sec = timestamp_ms // 1000
    return (ts_sec // duration_seconds) * duration_seconds * 1000


class _TimeframeBuffer:
    """Buffer interno para un timeframe específico."""

    def __init__(self, timeframe: str, duration: int) -> None:
        self.timeframe = timeframe
        self.duration = duration
        self.trades: list[dict] = []
        self.period_start_ms: int = 0
        self.buy_volume: float = 0.0
        self.sell_volume: float = 0.0
        self.vwap_calc: VWAPCalculator = VWAPCalculator()

    def reset(self, period_start_ms: int) -> None:
        """Reinicia el buffer para un nuevo periodo."""
        self.trades = []
        self.period_start_ms = period_start_ms
        self.buy_volume = 0.0
        self.sell_volume = 0.0
        self.vwap_calc.reset()

    def add_trade(self, trade: dict) -> None:
        """Agrega un trade al buffer actual."""
        self.trades.append(trade)
        qty = trade["quantity"]
        if trade["is_buyer_maker"]:
            self.sell_volume += qty
        else:
            self.buy_volume += qty
        self.vwap_calc.add_trade(trade["price"], qty)


class TimeframeAggregator:
    """Agrega trades en periodos temporales y cierra periodos al detectar un nuevo intervalo.

    Usa los timestamps de los propios trades (UTC) para determinar cuándo
    cerrar un periodo y abrir el siguiente.
    """

    def __init__(
        self,
        delta_accumulator: DeltaAccumulator,
        on_period_open: PeriodOpenCallback | None = None,
        on_period_close: PeriodCloseCallback | None = None,
    ) -> None:
        self._delta_acc = delta_accumulator
        self._on_period_open = on_period_open
        self._on_period_close = on_period_close

        # Un buffer por timeframe
        self._buffers: dict[str, _TimeframeBuffer] = {
            tf: _TimeframeBuffer(tf, dur) for tf, dur in TIMEFRAMES.items()
        }

    def set_period_close_callback(self, callback: PeriodCloseCallback) -> None:
        """Registra el callback que se llama al cerrar un periodo.

        Args:
            callback: Coroutine function(timeframe, data) llamada al cerrar.
        """
        self._on_period_close = callback

    def set_period_open_callback(self, callback: PeriodOpenCallback) -> None:
        """Registra el callback que se llama al abrir un periodo."""
        self._on_period_open = callback

    async def process_trade(self, trade: dict) -> None:
        """Procesa un trade y lo agrega a los buffers de cada timeframe.

        Si el trade pertenece a un nuevo periodo, cierra el anterior primero.

        Args:
            trade: Dict parseado por parse_agg_trade.
        """
        ts_ms = trade["timestamp"]

        for tf, buf in self._buffers.items():
            period_start = _period_start(ts_ms, TIMEFRAMES[tf])

            if buf.period_start_ms == 0:
                # Primera inicialización
                buf.reset(period_start)
                if self._on_period_open:
                    await self._on_period_open(tf, period_start)

            if period_start > buf.period_start_ms:
                # Cambio de periodo: cerrar el actual
                if buf.trades:
                    await self._close_period(buf)
                buf.reset(period_start)
                if self._on_period_open:
                    await self._on_period_open(tf, period_start)

            buf.add_trade(trade)

    async def _close_period(self, buf: _TimeframeBuffer) -> None:
        """Cierra un periodo, calcula métricas y notifica via callback.

        Args:
            buf: Buffer del timeframe con los trades del periodo.
        """
        delta = calculate_delta(buf.trades)
        vwap = calculate_vwap(buf.trades)
        self._delta_acc.add_delta(buf.timeframe, delta)

        data = {
            "timeframe": buf.timeframe,
            "period_start": buf.period_start_ms,
            "delta": delta,
            "delta_cumulative": self._delta_acc.get_cumulative(buf.timeframe),
            "vwap": vwap,
            "buy_volume": buf.buy_volume,
            "sell_volume": buf.sell_volume,
            "trade_count": len(buf.trades),
            "is_current": False,
        }

        logger.info(
            "Periodo cerrado [%s] start=%d | delta=%.4f | vwap=%.2f | trades=%d",
            buf.timeframe, buf.period_start_ms, delta, vwap, len(buf.trades),
        )

        if self._on_period_close:
            try:
                await self._on_period_close(buf.timeframe, data)
            except Exception as exc:
                logger.error("Error en on_period_close [%s]: %s", buf.timeframe, exc)

    def get_current_state(self, timeframe: str | None = None) -> dict:
        """Retorna el estado parcial del periodo en curso para uno o todos los timeframes.

        Args:
            timeframe: Si se especifica, retorna solo ese timeframe.
                       Si es None, retorna todos.

        Returns:
            Dict de métricas parciales del periodo actual.
        """
        def _buf_state(buf: _TimeframeBuffer) -> dict:
            delta = calculate_delta(buf.trades) if buf.trades else 0.0
            vwap = buf.vwap_calc.get_vwap()
            return {
                "timeframe": buf.timeframe,
                "period_start": buf.period_start_ms,
                "delta": delta,
                "delta_cumulative": self._delta_acc.get_cumulative(buf.timeframe),
                "vwap": vwap,
                "buy_volume": buf.buy_volume,
                "sell_volume": buf.sell_volume,
                "trade_count": len(buf.trades),
                "is_current": True,
            }

        if timeframe:
            buf = self._buffers.get(timeframe)
            return _buf_state(buf) if buf else {}

        return {tf: _buf_state(buf) for tf, buf in self._buffers.items()}
