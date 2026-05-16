"""ContextEvaluator — Evalúa la capa de contexto (4H) y produce un ContextState."""
from __future__ import annotations

from typing import TYPE_CHECKING

from backend.signals.context_state import ContextState
from backend.utils.logger import get_logger

if TYPE_CHECKING:
    from backend.indicators.base import IndicatorRegistry
    from backend.signals.market_mode import MarketModeClassifier

logger = get_logger("signals.context_evaluator")

# Timeframe de referencia del contexto macro — fijo por protocolo.
_CONTEXT_TF = "4h"

# Modos de mercado permitidos por defecto (todos menos UNKNOWN).
# El engine puede sobrescribirlos si una estrategia los restringe.
_DEFAULT_ALLOWED_MODES = [
    "TRENDING_BULLISH",
    "TRENDING_BEARISH",
    "RANGE",
    "TRANSITION",
]


class ContextEvaluator:
    """Evalúa la capa de contexto (4H): solo Market Mode.

    Produce un ContextState cacheado. El engine recalcula el contexto solo al
    cierre de vela 4H. El TriggerEvaluator consulta el estado cacheado en O(1).

    Protocolo de caché:
      - Contexto se recalcula ÚNICAMENTE al cierre de vela 4H.
      - Entre cierres de 4H, se retorna el ContextState cacheado.
      - No hay partial updates de 1H — se mantiene la versión cached.

    Interfaces reales de los colaboradores:
      - market_mode.classify() → coroutine que retorna MarketMode (Enum)
    """

    def __init__(
        self,
        registry: "IndicatorRegistry",
        market_mode_classifier: "MarketModeClassifier",
    ) -> None:
        self.registry = registry
        self.market_mode = market_mode_classifier
        # Caché del ContextState y timestamp del último cálculo
        self._cached_state: ContextState | None = None
        self._cached_4h_boundary_ms: int | None = None
        # En modo backtest los logs de ciclo se bajan a DEBUG para evitar spam
        self._backtest_mode: bool = False

    async def evaluate(
        self,
        now_ms: float,
        next_4h_close_ms: float,
    ) -> ContextState:
        """Evalúa el contexto con caché — se recalcula solo al cierre de vela 4H.

        Args:
            now_ms: Timestamp actual del replay (NO usar time.time()).
            next_4h_close_ms: Timestamp del próximo cierre 4H.

        Returns:
            ContextState cacheado (válido hasta el próximo cierre de vela 4H).
        """
        # Calcular el inicio del período 4H actual (boundary)
        # Binance alinea a UTC: 00:00, 04:00, 08:00, 12:00, 16:00, 20:00
        current_4h_boundary_ms = self._current_4h_boundary_ms(now_ms)

        # ¿Necesitamos recalcular?
        if self._cached_state is None or current_4h_boundary_ms > self._cached_4h_boundary_ms:
            # Primer cálculo o cruzamos cierre de vela 4H → recalcular
            self._cached_state = await self._calculate_context(now_ms, next_4h_close_ms)
            self._cached_4h_boundary_ms = current_4h_boundary_ms
            logger.debug(
                "Context recalculado: boundary_4h=%d (now_ms=%d)",
                current_4h_boundary_ms,
                now_ms,
            )
        else:
            # Mismo período 4H → retornar caché sin cálculos pesados
            logger.debug(
                "Context cacheado: boundary_4h=%d (now_ms=%d)",
                self._cached_4h_boundary_ms,
                now_ms,
            )

        return self._cached_state

    def _current_4h_boundary_ms(self, now_ms: float) -> int:
        """Calcula el inicio del período 4H actual (en ms).

        Binance alinea las velas 4H a UTC: 00:00, 04:00, 08:00, 12:00, 16:00, 20:00.
        """
        period_s = 4 * 3600  # 14400 segundos
        now_s = now_ms / 1000
        current_period_start = (int(now_s) // period_s) * period_s
        return int(current_period_start * 1000)

    async def _calculate_context(
        self,
        now_ms: float,
        next_4h_close_ms: float,
    ) -> ContextState:
        """Calcula el ContextState completo (sin caché)."""
        state = ContextState()
        state.evaluated_at = now_ms
        state.valid_until = next_4h_close_ms

        # Market Mode — classify() retorna MarketMode enum; extraer el string.
        # Pasar sim-time (now_ms) para que mode_since sea sim-time en backtest.
        market_mode_enum = await self.market_mode.classify(now_ms=now_ms)
        state.market_mode = market_mode_enum.value

        # Pre-calcular flags de permiso para ambas direcciones.
        state.compute_permissions(_DEFAULT_ALLOWED_MODES, _DEFAULT_ALLOWED_MODES)

        _ctx_log = logger.debug if self._backtest_mode else logger.info
        _ctx_log(
            "Context evaluado: Mode=%s",
            state.market_mode,
        )

        return state

    @staticmethod
    def next_4h_close_ms(now_ms: float) -> float:
        """Calcula el timestamp del próximo cierre de vela 4H de Binance.

        Binance alinea las velas 4H a UTC: 00:00, 04:00, 08:00, 12:00, 16:00, 20:00.
        """
        period_s = 4 * 3600
        now_s = now_ms / 1000
        current_period_start = (int(now_s) // period_s) * period_s
        next_close = current_period_start + period_s
        return next_close * 1000
