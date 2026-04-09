"""Base abstracta para módulos de indicadores y registro central."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from backend.utils.logger import get_logger


@dataclass
class IndicatorValue:
    """Wrapper para un valor de indicador con metadata."""

    name: str
    value: Any
    module: str
    timestamp: float  # epoch ms
    timeframe: str | None = None
    metadata: dict = field(default_factory=dict)


class BaseIndicatorModule(ABC):
    """Interfaz base que todos los módulos de indicadores implementan."""

    def __init__(self, module_name: str) -> None:
        self.module_name = module_name
        self._indicators: dict[str, IndicatorValue] = {}
        self.logger = get_logger(f"indicators.{module_name}")

    def _set(
        self,
        name: str,
        value: Any,
        timeframe: str | None = None,
        timestamp: float | None = None,
        metadata: dict | None = None,
    ) -> None:
        """Actualiza un indicador en el registro interno."""
        self._indicators[name] = IndicatorValue(
            name=name,
            value=value,
            module=self.module_name,
            timestamp=timestamp or datetime.utcnow().timestamp() * 1000,
            timeframe=timeframe,
            metadata=metadata or {},
        )

    def get_indicator(self, name: str) -> IndicatorValue | None:
        """Retorna un indicador por nombre."""
        return self._indicators.get(name)

    def get_value(self, name: str) -> Any:
        """Retorna solo el valor de un indicador."""
        ind = self._indicators.get(name)
        return ind.value if ind else None

    def get_all_indicators(self) -> dict[str, IndicatorValue]:
        """Retorna todos los indicadores del módulo."""
        return self._indicators.copy()

    def get_all_values(self) -> dict[str, Any]:
        """Retorna dict {nombre: valor} de todos los indicadores."""
        return {k: v.value for k, v in self._indicators.items()}

    @abstractmethod
    def get_metadata(self) -> dict[str, dict]:
        """Lista de indicadores disponibles con tipo y descripción."""

    @abstractmethod
    async def initialize(self) -> None:
        """Inicialización async del módulo."""

    async def process_trade(self, trade: dict) -> None:
        """Recibe trade parseado de aggTrade."""

    async def process_depth(self, depth: dict) -> None:
        """Recibe snapshot de depth."""

    async def process_mark_price(self, data: dict) -> None:
        """Recibe mark price update."""

    async def process_liquidation(self, data: dict) -> None:
        """Recibe liquidación forzada."""

    async def on_period_close(
        self, timeframe: str, data: dict, period_start: float
    ) -> None:
        """Cuando se cierra un periodo de un timeframe."""

    async def reset_daily(self) -> None:
        """Reinicio diario 00:00 UTC."""


class IndicatorRegistry:
    """Registro central de todos los módulos de indicadores."""

    def __init__(self) -> None:
        self._modules: dict[str, BaseIndicatorModule] = {}
        self.logger = get_logger("indicators.registry")

    def register_module(self, module: BaseIndicatorModule) -> None:
        """Registra un módulo de indicadores."""
        self._modules[module.module_name] = module
        self.logger.info("Módulo registrado: %s", module.module_name)

    def get(self, module: str, indicator: str) -> Any:
        """Obtiene el valor de un indicador: registry.get('general', 'vwap_session')"""
        mod = self._modules.get(module)
        return mod.get_value(indicator) if mod else None

    def get_indicator(self, module: str, indicator: str) -> IndicatorValue | None:
        """Obtiene el IndicatorValue completo."""
        mod = self._modules.get(module)
        return mod.get_indicator(indicator) if mod else None

    def get_module(self, name: str) -> BaseIndicatorModule | None:
        """Obtiene un módulo completo."""
        return self._modules.get(name)

    def get_all_modules(self) -> dict[str, BaseIndicatorModule]:
        return self._modules.copy()

    def get_snapshot(self) -> dict[str, dict[str, Any]]:
        """Estado completo de todos los indicadores de todos los módulos."""
        return {name: mod.get_all_values() for name, mod in self._modules.items()}

    async def process_trade(self, trade: dict) -> None:
        for module in self._modules.values():
            await module.process_trade(trade)

    async def process_depth(self, depth: dict) -> None:
        for module in self._modules.values():
            await module.process_depth(depth)

    async def process_mark_price(self, data: dict) -> None:
        for module in self._modules.values():
            await module.process_mark_price(data)

    async def process_liquidation(self, data: dict) -> None:
        for module in self._modules.values():
            await module.process_liquidation(data)

    async def on_period_close(
        self, timeframe: str, data: dict, period_start: float
    ) -> None:
        for module in self._modules.values():
            await module.on_period_close(timeframe, data, period_start)

    async def reset_daily(self) -> None:
        for module in self._modules.values():
            await module.reset_daily()

    async def reset_weekly(self) -> None:
        """Propaga reset semanal a todos los módulos."""
        for module in self._modules.values():
            if hasattr(module, 'reset_weekly'):
                await module.reset_weekly()

    async def reset_quarterly(self) -> None:
        """Propaga reset trimestral a todos los módulos."""
        for module in self._modules.values():
            if hasattr(module, 'reset_quarterly'):
                await module.reset_quarterly()

    async def initialize_all(self) -> None:
        """Inicializa todos los módulos registrados."""
        for name, module in self._modules.items():
            self.logger.info("Inicializando módulo: %s", name)
            await module.initialize()
