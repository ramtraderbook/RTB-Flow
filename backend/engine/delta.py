"""Cálculo de Delta y Delta Acumulado por timeframe."""

from __future__ import annotations

from backend.config import TIMEFRAMES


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
