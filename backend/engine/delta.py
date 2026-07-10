"""Delta y delta acumulado por timeframe, más suma incremental de floats."""

from __future__ import annotations

import math
import sys

from backend.config import TIMEFRAMES

# ¿El ``sum()`` builtin de ESTE intérprete usa suma compensada?
# CPython >= 3.12 compensa el fast path de floats con Neumaier (gh-100425);
# 3.11 y anteriores acumulan naive (``acc + x``). La invariante de fidelidad
# es que el refactor incremental no cambie NI UN BIT respecto del código
# retirado (que llamaba ``sum()``) EN EL INTÉRPRETE QUE CORRE — la
# bit-exactitud ENTRE versiones nunca existió (el código viejo también
# divergía entre 3.11 y 3.12 por el propio ``sum()``). Por eso la estrategia
# se elige en runtime según ``sys.version_info``.
_BUILTIN_SUM_COMPENSATED: bool = sys.version_info >= (3, 12)


class NeumaierSum:
    """Suma incremental de floats bit-idéntica al ``sum()`` builtin.

    Replica elemento a elemento el ``sum()`` del intérprete en ejecución:
    compensada (Neumaier, gh-100425) en CPython >= 3.12, acumulación naive
    en < 3.12. Alimentar valores en orden de llegada y leer ``value`` produce
    exactamente los mismos bits que ``sum()`` sobre el mismo prefijo — incluso
    el caso vacío (``sum([])`` retorna ``int 0``, no ``0.0``). Esto permite
    que el agregador retire sus rescans de lista completa sin cambiar un solo
    bit del output publicado (invariante de fidelidad/determinismo).
    """

    __slots__ = ("_f", "_c", "_n", "_compensated")

    def __init__(self, compensated: bool | None = None) -> None:
        """Crea el acumulador.

        Args:
            compensated: ``None`` (default) autodetecta el intérprete.
                Forzar ``True``/``False`` es SOLO para tests, que deben
                ejercitar ambas ramas sin depender del intérprete local.
        """
        self._compensated: bool = (
            _BUILTIN_SUM_COMPENSATED if compensated is None else compensated
        )
        self._f: float = 0.0
        self._c: float = 0.0
        self._n: int = 0

    def add(self, x: float) -> None:
        """Agrega un valor, espejando el update de ``sum()`` del intérprete."""
        self._n += 1
        f = self._f
        t = f + x
        if self._compensated:
            if abs(f) >= abs(x):
                self._c += (f - t) + x
            else:
                self._c += (x - t) + f
        self._f = t

    @property
    def value(self) -> float:
        """Suma actual, bit-idéntica a ``sum()`` de los valores agregados.

        Sin valores retorna ``int 0`` (como ``sum([])``). En la rama
        compensada espeja la terminación de ``sum()``: la compensación se
        pliega solo cuando es no-cero y finita (evita convertir una suma
        infinita en NaN y preserva ceros con signo).
        """
        if self._n == 0:
            return 0  # sum([]) retorna int 0, no 0.0
        if not self._compensated:
            return self._f
        c = self._c
        if c and math.isfinite(c):
            return self._f + c
        return self._f

    def reset(self) -> None:
        """Reinicia el acumulador a cero (conserva la estrategia elegida)."""
        self._f = 0.0
        self._c = 0.0
        self._n = 0


# OJO: sin llamadores en producción — se conserva a propósito como ORÁCULO de
# bit-exactitud para test_aggregator_incremental_fidelity.py y el profiling
# offline (scripts/profile_aggregator_stacking.py). NO borrar.
def calculate_delta(trades: list[dict]) -> float:
    """Calcula el delta (compras agresivas - ventas agresivas) de una lista de trades.

    Args:
        trades: Lista de trades parseados con campo 'quantity' e 'is_buyer_maker'.

    Returns:
        Delta como float. Positivo = presión compradora, negativo = presión vendedora.
    """
    buy_vol = sum(t["quantity"] for t in trades if not t["is_buyer_maker"])
    sell_vol = sum(t["quantity"] for t in trades if t["is_buyer_maker"])
    return buy_vol - sell_vol


class DeltaAccumulator:
    """Mantiene el delta acumulado por timeframe a través de múltiples periodos."""

    def __init__(self) -> None:
        self._cumulative: dict[str, float] = {tf: 0.0 for tf in TIMEFRAMES}

    def add_delta(self, timeframe: str, delta_value: float) -> None:
        """Acumula el delta de un periodo cerrado.

        Args:
            timeframe: Clave del timeframe (ej. '5m').
            delta_value: Delta del periodo recién cerrado.
        """
        if timeframe in self._cumulative:
            self._cumulative[timeframe] += delta_value

    def get_cumulative(self, timeframe: str) -> float:
        """Retorna el delta acumulado para un timeframe.

        Args:
            timeframe: Clave del timeframe.

        Returns:
            Delta acumulado como float.
        """
        return self._cumulative.get(timeframe, 0.0)

    def reset(self, timeframe: str) -> None:
        """Reinicia el delta acumulado de un timeframe a cero.

        Args:
            timeframe: Clave del timeframe a reiniciar.
        """
        if timeframe in self._cumulative:
            self._cumulative[timeframe] = 0.0

    def reset_all(self) -> None:
        """Reinicia el delta acumulado de todos los timeframes a cero."""
        for tf in self._cumulative:
            self._cumulative[tf] = 0.0
