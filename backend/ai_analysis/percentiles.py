"""Percentiles de flujo (delta/CVD) — LOCAL al AI Analysis Engine.

Estos cálculos viven acá y NO en `backend/indicators/orderflow/` a propósito:
el AI Analysis Engine es una herramienta de lectura personal, solo-lectura, que
NUNCA alimenta al Motor de Señales. Si el percentil de delta se publicara como
una nueva registry key del motor Legacy (`backend/indicators/`), esa key NO
existiría en el actor equivalente del motor Nautilus (`backend_nautilus/`) —
una estrategia YAML que la referenciara funcionaría en Legacy-live y sería
`None` en backtest Nautilus, rompiendo la fidelidad backtest↔live. Por eso el
percentil de delta se deriva acá, a partir de `delta_history_{tf}` (ya
publicado por `DeltaCalculator.get_all_indicators`), sin tocar el motor.

El percentil de CVD (`cvd_percentile_{tf}`) SÍ es una registry key del motor
(`backend/indicators/orderflow/cvd.py::get_cvd_percentile`) — acá solo se
reutiliza su convención de cómputo (`percentile_rank`) para mantener delta y
CVD consistentes entre sí.
"""
from __future__ import annotations

import math

from backend.indicators.orderflow.cvd import CVD_PERCENTILE_MIN_PRIOR

# Importado (no duplicado) — mantiene la convención de warmup mínimo en sync
# con `get_cvd_percentile` (mismo guard que absorción/CVD).
MIN_PRIOR_BARS = CVD_PERCENTILE_MIN_PRIOR


def percentile_rank(value: float, history: list[float]) -> float:
    """Percentil rank (0-100) de `value` en `history`: % de valores por debajo.

    Misma convención EXACTA que `cvd._percentile_rank` (rank-based, no z-score):
    robusto a outliers, adaptativo a cualquier régimen, no asume normalidad.
    """
    if not history:
        return 0.0
    count_below = sum(1 for h in history if h < value)
    return count_below / len(history) * 100.0


def _clean_deltas(bars: list | None) -> list[float]:
    """Extrae deltas numéricos válidos de `delta_history_{tf}`, en orden.

    Tolera `None`, `[]`, entradas no-dict, valores de `"delta"` ausentes o
    no convertibles a float, e incluso un `bars` truthy pero no-iterable (ej:
    un `int` o `dict` malformado) — nunca lanza, siempre degrada a `[]`
    (de ahí `delta_percentile` cae a `None` y queda como `data_gaps`, en vez
    de tumbar el `collect()` entero — ver MarketDataCollector).
    """
    if not bars:
        return []
    try:
        iterator = iter(bars)
    except TypeError:
        return []
    cleaned: list[float] = []
    for bar in iterator:
        if not isinstance(bar, dict):
            continue
        raw = bar.get("delta")
        try:
            d = float(raw)
        except (TypeError, ValueError):
            continue
        if math.isnan(d) or math.isinf(d):
            continue
        cleaned.append(d)
    return cleaned


def delta_percentile(bars: list | None, window_bars: int, *, absolute: bool = False) -> float | None:
    """Percentil rank del delta de la última barra cerrada vs sus barras previas.

    `bars` es el `delta_history_{tf}` publicado por `DeltaCalculator` (lista de
    barras cerradas, sin look-ahead: la última barra NUNCA se incluye en su
    propia distribución previa). La ventana previa se trunca a `window_bars`
    (el mapa unificado de horizonte, `DELTA_ACCUM_BARS_BY_TF`) — misma regla de
    diseño que el resto de indicadores acumulativos por TF.

    `absolute=True` rankea la MAGNITUD (|delta|) contra las magnitudes previas:
    "qué tan extremo es el desequilibrio, sin importar dirección" — distingue
    evento de ruido independientemente del signo.

    Retorna `None` si hay menos de `MIN_PRIOR_BARS` barras previas utilizables
    (warmup insuficiente), nunca lanza excepción sobre input malformado.
    """
    cleaned = _clean_deltas(bars)
    if len(cleaned) < MIN_PRIOR_BARS + 1:
        return None

    last = cleaned[-1]
    prior = cleaned[:-1]
    if window_bars and window_bars > 0:
        prior = prior[-window_bars:]

    if len(prior) < MIN_PRIOR_BARS:
        return None

    if absolute:
        return round(percentile_rank(abs(last), [abs(p) for p in prior]), 1)
    return round(percentile_rank(last, prior), 1)
