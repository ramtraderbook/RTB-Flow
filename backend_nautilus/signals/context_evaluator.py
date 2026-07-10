"""ContextEvaluator — Evalúa la capa de contexto (4H) y produce un ContextState.

Ported from backend/signals/context_evaluator.py — async→sync conversion (FR-SC-1):
  line 56: `async def evaluate` → `def evaluate`
  line 77: `self._cached_state = await self._calculate_context(...)` → sync call
  line 104: `async def _calculate_context` → `def _calculate_context`
  line 116: `market_mode_enum = await self.market_mode.classify(...)` → sync call
Import path: backend. → backend_nautilus.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from backend_nautilus.signals.context_state import ContextState
from backend_nautilus.utils.logger import get_logger

if TYPE_CHECKING:
    from backend_nautilus.registry.bridge import RegistryBridge
    from backend_nautilus.signals.market_mode import MarketModeClassifier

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


def current_4h_boundary_ms(now_ms: float) -> int:
    """Start-of-current-4h-period timestamp (ms), UTC-aligned to 00/04/08/12/16/20.

    Free function (not a ``ContextEvaluator`` method) so callers outside this
    class can detect a 4h-close boundary crossing without duplicating the
    arithmetic. Used by ``ContextEvaluator._current_4h_boundary_ms`` (below)
    AND by the Cribado cache lane's 4h boundary-crossing detector in
    ``nautilus_cache_evaluator._feed_snapshot`` (Round-2 Judgment-Day FIX 1) —
    the cache lane has no real 4h ``Bar`` events to key off of the way the
    fresh replay's ``on_bar(bar_type=4h)`` does, so it derives the same
    crossing from each 5m snapshot's own ``ts_event_ms`` instead.
    """
    period_s = 4 * 3600  # 14400 segundos
    now_s = now_ms / 1000
    current_period_start = (int(now_s) // period_s) * period_s
    return int(current_period_start * 1000)


class ContextEvaluator:
    """Evalúa la capa de contexto (4H): solo Market Mode.

    Produce un ContextState cacheado. El engine recalcula el contexto solo al
    cierre de vela 4H. El TriggerEvaluator consulta el estado cacheado en O(1).

    Protocolo de caché:
      - Contexto se recalcula ÚNICAMENTE al cierre de vela 4H.
      - Entre cierres de 4H, se retorna el ContextState cacheado.
      - No hay partial updates de 1H — se mantiene la versión cached.
    """

    def __init__(
        self,
        registry: "RegistryBridge",
        market_mode_classifier: "MarketModeClassifier",
    ) -> None:
        self.registry = registry
        self.market_mode = market_mode_classifier
        # Caché del ContextState y timestamp del último cálculo
        self._cached_state: ContextState | None = None
        self._cached_4h_boundary_ms: int | None = None
        # En modo backtest los logs de ciclo se bajan a DEBUG para evitar spam
        self._backtest_mode: bool = False

    def evaluate(
        self,
        now_ms: float,
        next_4h_close_ms: float,
    ) -> ContextState:
        """Evalúa el contexto con caché (sync) — se recalcula solo al cierre de vela 4H.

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
            self._cached_state = self._calculate_context(now_ms, next_4h_close_ms)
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
        return current_4h_boundary_ms(now_ms)

    def _calculate_context(
        self,
        now_ms: float,
        next_4h_close_ms: float,
    ) -> ContextState:
        """Calcula el ContextState completo (sin caché, sync)."""
        state = ContextState()
        state.evaluated_at = now_ms
        state.valid_until = next_4h_close_ms

        # Market Mode — classify() sync; extraer el string.
        # Pasar sim-time (now_ms) para que mode_since sea sim-time en backtest.
        market_mode_enum = self.market_mode.classify(now_ms=now_ms)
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
