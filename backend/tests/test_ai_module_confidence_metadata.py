"""Guard J6: los patrones de `_CONFIDENCE_DOMAIN_PATTERNS` deben ser TODOS
alcanzables por `data_gaps` reales.

Antes del fix, la lista incluía patrones que ninguna llamada de
`MarketDataCollector.collect()` puede disparar (`ohlcv_*` — el collector no
tiene bloque OHLCV — `absorption_consecutive_*`, `imbalance_stacked_*_4h`,
`imbalance_ratio_*`, `oi_squeeze_1h`, `oi_alignment_1h`, `liq_dominant_4h`,
y los recién agregados `absorption_buy_strength_1h`/
`absorption_sell_strength_1h` que solo se piden cuando el cluster
correspondiente es truthy). Este test corre `collect()` contra un registry
all-None (blackout total) para enumerar el universo REAL de `data_gaps` y
falla si algún patrón sobreviviente no matchea ninguno.
"""
from __future__ import annotations

from backend.ai_analysis.collector import MarketDataCollector
from backend.ai_analysis.module import _CONFIDENCE_DOMAIN_PATTERNS


class _AllNoneRegistry:
    """Registry que siempre responde None — simula un blackout total."""

    def get(self, module: str, indicator: str):
        return None


def test_domain_patterns_all_reachable():
    snap = MarketDataCollector(_AllNoneRegistry(), state=None).collect()
    gaps = snap["data_gaps"]
    assert gaps, "El blackout total debe producir al menos un gap"

    unreachable: list[str] = []
    for domain, patterns in _CONFIDENCE_DOMAIN_PATTERNS.items():
        for pattern in patterns:
            if not any(pattern in gap for gap in gaps):
                unreachable.append(f"{domain}::{pattern}")

    assert not unreachable, (
        "Patrones que no matchean ningún data_gap real (nunca pueden "
        f"disparar): {unreachable}"
    )


def test_domain_patterns_reachability_fails_before_prune_regression_guard():
    """Confirma que el guard de arriba SÍ es capaz de detectar un patrón
    muerto — si alguien reintroduce uno (ej: "ohlcv_1D_"), este test lo
    atrapa sin tener que romper el pruning real.
    """
    snap = MarketDataCollector(_AllNoneRegistry(), state=None).collect()
    gaps = snap["data_gaps"]
    dead_pattern = "ohlcv_1D_"
    assert not any(dead_pattern in gap for gap in gaps), (
        "'ohlcv_1D_' no debería matchear ningún gap real — si esto falla, "
        "el collector ganó un bloque OHLCV y el patrón dejó de estar muerto "
        "(revisar si corresponde re-agregarlo a _CONFIDENCE_DOMAIN_PATTERNS)."
    )
