"""ContextState — Estado cacheado de la capa de contexto (4H)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List


@dataclass
class ContextState:
    """Estado cacheado de la capa de contexto macro.
    
    Se recalcula al cierre de vela 4H. Contiene solo Market Mode y
    los permisos derivados — la lógica de decisión se basa en 
    convergencia directa de indicadores, no en Scorecard/CS.
    """

    # Timestamps
    evaluated_at: float = 0.0
    valid_until: float = 0.0

    # Market Mode
    market_mode: str = "UNKNOWN"

    # Permisos pre-calculados
    long_context_allowed: bool = True   # Default True — market mode is the only filter now
    short_context_allowed: bool = True

    def is_valid(self, now_ms: float) -> bool:
        return self.valid_until > 0 and now_ms < self.valid_until

    def is_stale(self, now_ms: float, max_staleness_ms: float = 4 * 3600 * 1000 + 300_000) -> bool:
        return (now_ms - self.evaluated_at) > max_staleness_ms

    def allows_direction(self, direction: str) -> bool:
        if direction == "LONG":
            return self.long_context_allowed
        if direction == "SHORT":
            return self.short_context_allowed
        return False

    def compute_permissions(
        self,
        allowed_modes_long: List[str],
        allowed_modes_short: List[str],
    ) -> None:
        """Pre-calcula permisos basados SOLO en market mode."""
        self.long_context_allowed = self.market_mode in allowed_modes_long
        self.short_context_allowed = self.market_mode in allowed_modes_short
