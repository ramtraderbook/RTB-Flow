"""Delta and cumulative delta per timeframe, plus incremental summation."""

from __future__ import annotations

import math

from backend.config import TIMEFRAMES


class NeumaierSum:
    """Incremental float summation bit-identical to built-in ``sum()``.

    CPython >= 3.12 computes ``sum()`` over floats with Neumaier compensated
    summation (gh-100425), so a plain ``acc += x`` loop is NOT bit-identical
    to ``sum(list)``. This class replicates the interpreter's float fast path
    element by element: feeding values in arrival order and reading ``value``
    yields the exact same bits as ``sum()`` over the same prefix. It lets the
    aggregator retire its full-list rescans without changing a single bit of
    published output (fidelity/determinism invariant).
    """

    __slots__ = ("_f", "_c")

    def __init__(self) -> None:
        self._f: float = 0.0
        self._c: float = 0.0

    def add(self, x: float) -> None:
        """Add one value, mirroring CPython's compensated update."""
        f = self._f
        t = f + x
        if abs(f) >= abs(x):
            self._c += (f - t) + x
        else:
            self._c += (x - t) + f
        self._f = t

    @property
    def value(self) -> float:
        """Current sum, bit-identical to ``sum()`` of the values added so far.

        Mirrors ``sum()``'s termination: the compensation is folded in only
        when nonzero and finite (avoids turning an infinite sum into NaN and
        preserves signed zeros).
        """
        c = self._c
        if c and math.isfinite(c):
            return self._f + c
        return self._f

    def reset(self) -> None:
        """Reset the accumulator to zero."""
        self._f = 0.0
        self._c = 0.0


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
