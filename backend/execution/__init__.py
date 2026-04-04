"""Capa de ejecución de RTB-Flow v1.0.

Contiene:
  - PositionManager: gestión de sizing, riesgo y estado de cuenta (compartido
    por backtesting, paper trading y ejecución real).
  - ExecutorBase: interfaz abstracta para todos los executors.
  - BacktestExecutor: wrapper que integra BacktestReplay + PositionManager.

Paso 8 (pendiente):
  - LiveExecutor: ejecución real vía Binance API.
  - PaperExecutor: simulación en vivo sin capital real.
"""

from backend.execution.position_manager import (
    AccountState,
    PositionConfig,
    PositionManager,
)

__all__ = [
    "AccountState",
    "PositionConfig",
    "PositionManager",
]
