"""Registry bootstrap compartido del backtester legacy (extraído en LB-03).

Contiene la construcción del ``IndicatorRegistry`` de backtest que antes
vivía en ``BacktestReplay._setup_modules()`` (``backend/backtest/replay.py``).
El LLM Generator (``backend/generator/worker.py`` y
``scripts/llm_generator.py::cmd_auto_run``) lo consume directamente para
preparar su registry SIN importar el motor de replay en retiro.

Contrato preservado sin cambios:
  - módulos registrados en orden ``general`` → ``orderflow``;
  - ``general_mod._backtest_mode = True`` (suprime spam de logs por ciclo);
  - REST reemplazado por un stub sin red (``BacktestRESTStub``);
  - sin módulo depth (el modo 'full' está RETIRADO fail-loud — ver
    ``BacktestReplay._setup_modules_full``).
"""

from __future__ import annotations

from backend.indicators.base import IndicatorRegistry
from backend.indicators.general.module import GeneralModule
from backend.indicators.orderflow.module import OrderFlowModule


class BacktestRESTStub:
    """Stub mínimo de REST client para módulos que lo requieren en backtest."""
    async def get_klines(self, interval: str = "1d", limit: int = 365) -> list:
        """En backtest los klines no se necesitan vía REST."""
        return []


def build_backtest_registry():
    """Crea registry con módulos General y OrderFlow para backtest.

    Nota: _backtest_vectorized se aplica SOLO en modo fast.
    En precise/full se activa el replay trade-aware que llama process_trade()
    tick por tick, por lo que _backtest_vectorized queda False.
    """
    stub = BacktestRESTStub()
    registry = IndicatorRegistry()
    general_mod = GeneralModule(stub)
    general_mod._backtest_mode = True  # suprimir spam de logs por ciclo
    orderflow_mod = OrderFlowModule(registry=registry)
    registry.register_module(general_mod)
    registry.register_module(orderflow_mod)
    return registry, general_mod, orderflow_mod
