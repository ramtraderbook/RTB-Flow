"""DOMProcessor — Procesa y calcula métricas del DOM para Módulo 3.2."""
from __future__ import annotations
import math


GROUP_SIZE = 100  # Agrupación por $100


class DOMProcessor:
    """Calcula métricas del DOM a partir de snapshots del orderbook."""

    def __init__(self, group_size: int = GROUP_SIZE) -> None:
        self._group_size = group_size
        self._last_bids: dict[float, float] = {}
        self._last_asks: dict[float, float] = {}
        self._mid_price: float = 0.0
        self._indicators: dict = {}

    def update(self, bids: dict[float, float], asks: dict[float, float]) -> float:
        """Procesa snapshot del DOM y retorna mid_price."""
        self._last_bids = bids
        self._last_asks = asks

        # Best bid/ask
        dom_best_bid_price = max(bids.keys(), default=0.0)
        dom_best_ask_price = min(asks.keys(), default=0.0)
        dom_best_bid_qty = bids.get(dom_best_bid_price, 0.0)
        dom_best_ask_qty = asks.get(dom_best_ask_price, 0.0)

        # Mid price
        if dom_best_bid_price > 0 and dom_best_ask_price > 0:
            mid_price = (dom_best_bid_price + dom_best_ask_price) / 2.0
        elif dom_best_bid_price > 0:
            mid_price = dom_best_bid_price
        elif dom_best_ask_price > 0:
            mid_price = dom_best_ask_price
        else:
            mid_price = self._mid_price
        self._mid_price = mid_price

        # Spread
        dom_spread = dom_best_ask_price - dom_best_bid_price if (dom_best_bid_price > 0 and dom_best_ask_price > 0) else 0.0
        dom_spread_ticks = int(round(dom_spread / 0.1)) if dom_spread > 0 else 0

        # Grouped levels
        levels = self._build_levels(bids, asks, mid_price)

        # Totals
        dom_bid_total = sum(lvl["bid_qty"] for lvl in levels)
        dom_ask_total = sum(lvl["ask_qty"] for lvl in levels)

        dom_ratio = dom_bid_total / dom_ask_total if dom_ask_total > 0 else 0.0

        total = dom_bid_total + dom_ask_total
        if total > 0:
            dom_imbalance_pct = (dom_bid_total - dom_ask_total) / total * 100.0
        else:
            dom_imbalance_pct = 0.0

        # Pressure
        if dom_imbalance_pct > 30:
            dom_pressure = "STRONG_BID"
        elif dom_imbalance_pct > 10:
            dom_pressure = "BID"
        elif dom_imbalance_pct < -30:
            dom_pressure = "STRONG_ASK"
        elif dom_imbalance_pct < -10:
            dom_pressure = "ASK"
        else:
            dom_pressure = "NEUTRAL"

        self._indicators = {
            "dom_levels": levels,
            "dom_bid_total": dom_bid_total,
            "dom_ask_total": dom_ask_total,
            "dom_ratio": dom_ratio,
            "dom_imbalance_pct": dom_imbalance_pct,
            "dom_pressure": dom_pressure,
            "dom_best_bid": {"price": dom_best_bid_price, "qty": dom_best_bid_qty},
            "dom_best_ask": {"price": dom_best_ask_price, "qty": dom_best_ask_qty},
            "dom_spread": dom_spread,
            "dom_spread_ticks": dom_spread_ticks,
            "dom_mid_price": mid_price,
        }

        return mid_price

    def get_indicators(self) -> dict:
        return dict(self._indicators)

    def _build_levels(
        self,
        bids: dict[float, float],
        asks: dict[float, float],
        mid_price: float,
    ) -> list[dict]:
        if not mid_price:
            return []

        grouped: dict[float, dict[str, float]] = {}

        def bucket(price: float) -> float:
            return math.floor(price / self._group_size) * self._group_size

        for price, qty in bids.items():
            key = bucket(price)
            if key not in grouped:
                grouped[key] = {"bid_qty": 0.0, "ask_qty": 0.0}
            grouped[key]["bid_qty"] += qty

        for price, qty in asks.items():
            key = bucket(price)
            if key not in grouped:
                grouped[key] = {"bid_qty": 0.0, "ask_qty": 0.0}
            grouped[key]["ask_qty"] += qty

        levels = [
            {"price": k, "bid_qty": v["bid_qty"], "ask_qty": v["ask_qty"]}
            for k, v in sorted(grouped.items(), reverse=True)
        ]

        return levels
