"""PassiveAbsorptionDetector — detecta absorción pasiva en el orderbook."""
from __future__ import annotations
import time
from collections import deque
from typing import Optional

from backend.indicators.depth.book_tracker import BookChange

ABSORPTION_QTY_TOLERANCE = 0.10    # ±10% de qty para considerar nivel "constante"
ABSORPTION_MIN_TRADE_VOL = 0.5     # BTC mínimo de trades en el nivel
ABSORPTION_WINDOW = 30.0           # segundos para rastrear un nivel
ABSORPTION_NEAR_RANGE = 100.0      # $100 para "cerca del precio"


class AbsorbedLevel:
    """Nivel del book que está siendo absorbido pasivamente."""

    def __init__(self, price: float, side: str, initial_qty: float, timestamp: float):
        self.price = price
        self.side = side
        self.initial_qty = initial_qty
        self.current_qty = initial_qty
        self.trade_volume = 0.0
        self.first_seen = timestamp
        self.last_updated = timestamp

    def is_absorbing(self) -> bool:
        """Retorna True si qty se mantiene constante a pesar de los trades."""
        if self.trade_volume < ABSORPTION_MIN_TRADE_VOL:
            return False
        qty_change_ratio = abs(self.current_qty - self.initial_qty) / max(self.initial_qty, 0.001)
        return qty_change_ratio <= ABSORPTION_QTY_TOLERANCE


class PassiveAbsorptionDetector:
    """Detecta cuando un nivel mantiene su qty constante mientras se ejecutan trades en él."""

    def __init__(self) -> None:
        self._tracked_levels: dict[str, AbsorbedLevel] = {}  # "side:price" -> AbsorbedLevel
        self._trade_buffer: list[dict] = []
        self._indicators: dict = {}

    def add_trade(self, trade: dict) -> None:
        """Acumula trade para correlación."""
        self._trade_buffer.append(trade)

    def on_book_changes(self, changes: list[BookChange], bids: dict, asks: dict) -> None:
        now = time.time()

        # Asociar trades a niveles
        trades_by_price: dict[float, float] = {}
        for t in self._trade_buffer:
            price = round(float(t.get("price", 0)), 1)
            trades_by_price[price] = trades_by_price.get(price, 0.0) + float(t.get("quantity", 0))
        self._trade_buffer.clear()

        # Actualizar niveles rastreados
        all_book = {("bid", p): q for p, q in bids.items()}
        all_book.update({("ask", p): q for p, q in asks.items()})

        for ch in changes:
            key = f"{ch.side}:{ch.price}"
            trade_vol = trades_by_price.get(round(ch.price, 1), 0.0)

            if ch.qty_after > 0 and trade_vol >= ABSORPTION_MIN_TRADE_VOL:
                if key not in self._tracked_levels:
                    self._tracked_levels[key] = AbsorbedLevel(
                        price=ch.price, side=ch.side,
                        initial_qty=ch.qty_before or ch.qty_after,
                        timestamp=now,
                    )
                level = self._tracked_levels[key]
                level.current_qty = ch.qty_after
                level.trade_volume += trade_vol
                level.last_updated = now

        # Limpiar niveles viejos
        for key in list(self._tracked_levels.keys()):
            lvl = self._tracked_levels[key]
            if now - lvl.last_updated > ABSORPTION_WINDOW:
                del self._tracked_levels[key]

        self._calculate_indicators(bids, asks, now)

    def _calculate_indicators(self, bids: dict, asks: dict, now: float) -> None:
        active_levels = [lvl for lvl in self._tracked_levels.values() if lvl.is_absorbing()]

        # SAT_ON_BID: absorción pasiva en bids
        sat_bid_levels = [lvl for lvl in active_levels if lvl.side == "bid"]
        # SAT_ON_OFFER: absorción pasiva en asks
        sat_ask_levels = [lvl for lvl in active_levels if lvl.side == "ask"]

        sat_on_bid = len(sat_bid_levels) > 0
        sat_on_offer = len(sat_ask_levels) > 0

        sat_on_bid_price: Optional[float] = None
        sat_on_offer_price: Optional[float] = None

        if sat_bid_levels:
            # El nivel más cercano al precio actual
            sat_on_bid_price = max(lvl.price for lvl in sat_bid_levels)
        if sat_ask_levels:
            sat_on_offer_price = min(lvl.price for lvl in sat_ask_levels)

        passive_absorption_volume_bid = sum(lvl.trade_volume for lvl in sat_bid_levels)
        passive_absorption_volume_ask = sum(lvl.trade_volume for lvl in sat_ask_levels)

        all_active_list = [
            {
                "price": lvl.price,
                "side": lvl.side,
                "initial_qty": lvl.initial_qty,
                "current_qty": lvl.current_qty,
                "trade_volume": lvl.trade_volume,
                "first_seen": lvl.first_seen,
            }
            for lvl in active_levels
        ]

        if sat_on_bid and not sat_on_offer:
            direction = "BULLISH"
        elif sat_on_offer and not sat_on_bid:
            direction = "BEARISH"
        elif sat_on_bid and sat_on_offer:
            if passive_absorption_volume_bid >= passive_absorption_volume_ask:
                direction = "BULLISH"
            else:
                direction = "BEARISH"
        else:
            direction = "NONE"

        self._indicators = {
            "passive_absorption_active": sat_on_bid or sat_on_offer,
            "passive_absorption_levels": all_active_list,
            "sat_on_bid": sat_on_bid,
            "sat_on_offer": sat_on_offer,
            "sat_on_bid_price": sat_on_bid_price,
            "sat_on_offer_price": sat_on_offer_price,
            "passive_absorption_volume_bid": passive_absorption_volume_bid,
            "passive_absorption_volume_ask": passive_absorption_volume_ask,
            "passive_absorption_direction": direction,
        }

    def get_indicators(self) -> dict:
        return dict(self._indicators)
