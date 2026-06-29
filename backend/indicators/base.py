"""Base abstracta para módulos de indicadores y registro central."""

from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from backend.utils.logger import get_logger

period_close_profiler = logging.getLogger("indicators.period_close_profile")


GENERAL_FRONTEND_EXCLUDE_PREFIXES = (
    "ohlcv_",
)

GENERAL_FRONTEND_EXCLUDE_KEYS = {
    "bar_stats_4h_history",
}

ORDERFLOW_FRONTEND_EXCLUDE_KEYS = {
    "liq_recent_list",
}

ORDERFLOW_FRONTEND_EXCLUDE_PREFIXES = ("footprint_live_profile_",)

DEPTH_FRONTEND_EXCLUDE_KEYS = {
    "bid_walls",
    "ask_walls",
    "dom_levels",
    "heatmap_data",
    "persistent_bid_walls",
    "persistent_ask_walls",
}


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

    def _now_ms(self) -> float:
        """Reloj de referencia para timestamps de indicadores.

        En LIVE: wall-clock UTC (datetime.now).
        En BACKTEST: sim-time del último trade procesado (_last_trade_ts_s).
        Esto garantiza que dos runs idénticos en backtest produzcan
        IndicatorValue.timestamp idénticos — pre-requisito para
        determinismo end-to-end del backtester. En live el comportamiento
        es idéntico al anterior porque wall ≡ sim.
        """
        if getattr(self, "_backtest_mode", False):
            ts_s = getattr(self, "_last_trade_ts_s", 0.0)
            # En backtest, antes del primer trade aún no hay sim-time. Devolver
            # 0.0 (sentinel determinístico) en vez de wall-clock para que los
            # _set() de initialize_for_backtest queden estampados igual entre
            # runs. El primer trade procesado actualiza _last_trade_ts_s y a
            # partir de ahí los timestamps son los del exchange.
            return ts_s * 1000.0
        return datetime.now(timezone.utc).timestamp() * 1000

    def _set(
        self,
        name: str,
        value: Any,
        timeframe: str | None = None,
        timestamp: float | None = None,
        metadata: dict | None = None,
    ) -> None:
        """Actualiza un indicador en el registro interno.

        Optimización: skip construcción de IndicatorValue si el value es
        idéntico al ya almacenado Y no hay metadata nueva ni timestamp
        explícito. Solo actualiza el timestamp del existente in-place.
        Resultado bit-idéntico — un consumer que lea via get_value verá
        el mismo value; lectores que comparen timestamps lo verán
        avanzar. cProfile reveló que _set tomaba 42s/51M calls = 80% de
        las cuales escriben el mismo valor que ya estaba (indicadores
        cuyo valor solo cambia en bar close).
        """
        existing = self._indicators.get(name)
        if (
            existing is not None
            and metadata is None
            and timestamp is None
            and existing.value == value
            and existing.timeframe == timeframe
        ):
            # No hay cambio observable — solo refrescamos timestamp
            existing.timestamp = self._now_ms()
            return
        self._indicators[name] = IndicatorValue(
            name=name,
            value=value,
            module=self.module_name,
            timestamp=timestamp if timestamp is not None else self._now_ms(),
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
        return dict(self._indicators)

    def get_all_values(self) -> dict[str, Any]:
        """Retorna dict {nombre: valor} de todos los indicadores."""
        items = list(self._indicators.items())
        return {k: v.value for k, v in items}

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
        self._telemetry: Any | None = None

    def set_telemetry(self, telemetry: Any) -> None:
        """Inyecta RuntimeTelemetry opcional para profiling fino."""
        self._telemetry = telemetry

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

    def get_frontend_snapshot(self) -> dict[str, dict[str, Any]]:
        """Snapshot filtrado para frontend, excluyendo payloads pesados no usados por UI."""
        snapshot = self.get_snapshot()

        general = snapshot.get("general")
        if general:
            snapshot["general"] = {
                key: value
                for key, value in general.items()
                if key not in GENERAL_FRONTEND_EXCLUDE_KEYS
                and not key.startswith(GENERAL_FRONTEND_EXCLUDE_PREFIXES)
            }

        orderflow = snapshot.get("orderflow")
        if orderflow:
            snapshot["orderflow"] = {
                key: value
                for key, value in orderflow.items()
                if key not in ORDERFLOW_FRONTEND_EXCLUDE_KEYS
                and not key.startswith(ORDERFLOW_FRONTEND_EXCLUDE_PREFIXES)
            }

        depth = snapshot.get("depth")
        if depth:
            snapshot["depth"] = {
                key: value
                for key, value in depth.items()
                if key not in DEPTH_FRONTEND_EXCLUDE_KEYS
            }

        return snapshot

    async def process_trade(self, trade: dict) -> None:
        for module in self._modules.values():
            if self._telemetry:
                await self._telemetry.measure_async(
                    f"runtime.indicators.{module.module_name}.process_trade",
                    module.process_trade(trade),
                    metadata={"module": module.module_name},
                )
            else:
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
        timings: dict[str, float] = {}
        for module in self._modules.values():
            _t0 = time.perf_counter()
            await module.on_period_close(timeframe, data, period_start)
            timings[module.module_name] = (time.perf_counter() - _t0) * 1000.0

        total_ms = sum(timings.values())
        if total_ms >= 10.0:
            details = ", ".join(f"{name}={ms:.2f}ms" for name, ms in sorted(timings.items(), key=lambda x: x[1], reverse=True))
            period_close_profiler.info(
                "[PERIOD-CLOSE-PROFILE] tf=%s start=%.0f total=%.2fms | %s",
                timeframe,
                period_start,
                total_ms,
                details,
            )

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
