"""Cálculo de VWAP (Volume Weighted Average Price)."""

from __future__ import annotations


# OJO: sin llamadores en producción — se conserva a propósito como ORÁCULO de
# bit-exactitud para test_aggregator_incremental_fidelity.py. NO borrar.
def calculate_vwap(trades: list[dict]) -> float:
    """Calcula el VWAP de una lista de trades.

    Args:
        trades: Lista de trades con campos 'price' y 'quantity'.

    Returns:
        VWAP como float, o 0.0 si no hay volumen.
    """
    numerator = sum(t["price"] * t["quantity"] for t in trades)
    denominator = sum(t["quantity"] for t in trades)
    return numerator / denominator if denominator > 0 else 0.0


class VWAPCalculator:
    """Calcula VWAP de forma incremental para evitar iterar toda la lista.

    Acumula suma_precio_volumen y suma_volumen trade a trade.
    """

    def __init__(self) -> None:
        self._sum_pv: float = 0.0
        self._sum_v: float = 0.0

    def add_trade(self, price: float, quantity: float) -> None:
        """Incorpora un nuevo trade al cálculo incremental.

        Args:
            price: Precio del trade.
            quantity: Cantidad del trade en BTC.
        """
        self._sum_pv += price * quantity
        self._sum_v += quantity

    def get_vwap(self) -> float:
        """Retorna el VWAP actual.

        Returns:
            VWAP como float, o 0.0 si no hay trades.
        """
        if self._sum_v == 0:
            return 0.0
        return self._sum_pv / self._sum_v

    def reset(self) -> None:
        """Reinicia el cálculo (para inicio de nuevo periodo o día)."""
        self._sum_pv = 0.0
        self._sum_v = 0.0
