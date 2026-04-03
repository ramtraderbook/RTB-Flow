"""Tracker de órdenes agresivas grandes (WHALE y LARGE)."""

from __future__ import annotations

from collections import deque

from backend.config import (
    AGGRESSIVE_THRESHOLD_LARGE,
    AGGRESSIVE_THRESHOLD_WHALE,
    MAX_AGGRESSIVE_ORDERS,
)


class AggressiveOrderTracker:
    """Registra y clasifica órdenes grandes del aggTrade stream.

    WHALE: quantity >= 0.1 BTC
    LARGE: 0.01 BTC <= quantity < 0.1 BTC
    Ignora trades < 0.01 BTC.
    """

    def __init__(self) -> None:
        self._orders: deque[dict] = deque(maxlen=MAX_AGGRESSIVE_ORDERS)
        self._pending_flush: list[dict] = []  # buffer para flush a SQLite

        self._summary: dict[str, dict] = {
            "WHALE": {"buy_count": 0, "sell_count": 0, "buy_volume": 0.0, "sell_volume": 0.0},
            "LARGE": {"buy_count": 0, "sell_count": 0, "buy_volume": 0.0, "sell_volume": 0.0},
        }

    def add(self, trade: dict) -> dict | None:
        """Evalúa un trade y lo registra si supera el umbral mínimo.

        Args:
            trade: Dict parseado por parse_agg_trade con quantity e is_buyer_maker.

        Returns:
            Dict de la orden categorizada si supera el umbral, o None si se ignora.
        """
        qty = trade["quantity"]

        if qty >= AGGRESSIVE_THRESHOLD_WHALE:
            category = "WHALE"
        elif qty >= AGGRESSIVE_THRESHOLD_LARGE:
            category = "LARGE"
        else:
            return None

        side = "SELL" if trade["is_buyer_maker"] else "BUY"

        order = {
            "timestamp": trade["timestamp"],
            "price": trade["price"],
            "quantity": qty,
            "side": side,
            "category": category,
        }

        self._orders.append(order)
        self._pending_flush.append(order)

        # Actualizar resumen rolling
        cat_summary = self._summary[category]
        if side == "BUY":
            cat_summary["buy_count"] += 1
            cat_summary["buy_volume"] += qty
        else:
            cat_summary["sell_count"] += 1
            cat_summary["sell_volume"] += qty

        return order

    def get_recent(self, min_size: float = 0.0, limit: int = 100) -> list[dict]:
        """Retorna las órdenes más recientes filtradas por tamaño mínimo.

        Args:
            min_size: Tamaño mínimo en BTC para filtrar.
            limit: Número máximo de órdenes a retornar.

        Returns:
            Lista de órdenes, de más reciente a más antigua.
        """
        items = list(self._orders)
        if min_size > 0:
            items = [o for o in items if o["quantity"] >= min_size]
        return list(reversed(items))[:limit]

    def get_summary(self) -> dict:
        """Retorna el resumen rolling de órdenes agresivas por categoría.

        Returns:
            Dict con conteos y volúmenes por categoría y lado.
        """
        return {
            "whale_buy_count": self._summary["WHALE"]["buy_count"],
            "whale_sell_count": self._summary["WHALE"]["sell_count"],
            "whale_buy_volume": self._summary["WHALE"]["buy_volume"],
            "whale_sell_volume": self._summary["WHALE"]["sell_volume"],
            "large_buy_count": self._summary["LARGE"]["buy_count"],
            "large_sell_count": self._summary["LARGE"]["sell_count"],
            "large_buy_volume": self._summary["LARGE"]["buy_volume"],
            "large_sell_volume": self._summary["LARGE"]["sell_volume"],
        }

    def flush_pending(self) -> list[dict]:
        """Retorna y limpia el buffer de órdenes pendientes de guardar en SQLite.

        Returns:
            Lista de órdenes pendientes desde el último flush.
        """
        pending = self._pending_flush.copy()
        self._pending_flush.clear()
        return pending
