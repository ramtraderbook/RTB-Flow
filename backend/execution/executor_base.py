"""ExecutorBase — Interfaz abstracta para todos los executors de RTB-Flow.

Define el contrato que deben implementar:
  - BacktestExecutor (simulado, datos históricos)
  - PaperExecutor   (simulado, datos live — Paso 9, pendiente)
  - LiveExecutor    (Binance API real — Paso 8, pendiente)

El contrato es mínimo e intencional: los executors difieren mucho en
implementación, pero comparten la interfaz de abrir/cerrar posiciones.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from backend.signals.models import Signal
    from backend.signals.exit_manager import ExitSignal, OpenPosition
    from backend.execution.position_manager import PositionManager


class ExecutorBase(ABC):
    """Interfaz abstracta para executors de RTB-Flow.

    Un Executor recibe señales del SignalEngine y las convierte en acciones:
      - BacktestExecutor: registra trades en el TradeSimulator
      - LiveExecutor: envía órdenes a la Binance API (Paso 8)
      - PaperExecutor: simula órdenes en tiempo real (Paso 9)

    Todos los executors comparten el mismo PositionManager para que la
    lógica de sizing y riesgo sea idéntica independientemente del modo.
    """

    def __init__(self, position_manager: "PositionManager") -> None:
        self.position_manager = position_manager

    @abstractmethod
    async def open_position(
        self,
        signal: "Signal",
        price: float,
        timestamp_ms: float,
    ) -> Optional["OpenPosition"]:
        """Abre una posición según la señal recibida.

        Debe:
          1. Llamar position_manager.can_open_position(signal)
          2. Calcular el tamaño con position_manager.calculate_size(...)
          3. Ejecutar la apertura (simulada o real)
          4. Llamar position_manager.set_position(position)

        Returns:
            La OpenPosition creada, o None si no se pudo abrir.
        """
        ...

    @abstractmethod
    async def close_position(
        self,
        exit_signal: "ExitSignal",
        price: float,
        timestamp_ms: float,
    ) -> Optional[float]:
        """Cierra (total o parcialmente) la posición activa.

        Debe:
          1. Ejecutar el cierre (simulado o real)
          2. Llamar position_manager.clear_position(pnl_net) si es cierre total
          3. Actualizar position_manager.sync_equity(new_equity)

        Returns:
            PnL neto del cierre en USDT, o None si no había posición.
        """
        ...

    @property
    def has_position(self) -> bool:
        """Delegado al PositionManager."""
        return self.position_manager.has_position
