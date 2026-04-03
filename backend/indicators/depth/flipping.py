"""FlippingDetector — detecta cuando un nivel cambia de soporte a resistencia o viceversa."""
from __future__ import annotations
import time
from collections import deque
from typing import Optional

FLIP_PRICE_TOLERANCE = 50.0    # $50
FLIP_MIN_QTY = 1.0             # BTC mínimo
FLIP_HISTORY_WINDOW = 1800.0   # 30 minutos
FLIP_RECENT_WINDOW = 300.0     # 5 minutos para flipping_detected
FLIP_DETECTED_WINDOW = 300.0   # 5 minutos


class FlipEvent:
    __slots__ = ("price", "old_side", "new_side", "old_qty", "new_qty", "flip_type", "timestamp")

    def __init__(self, price, old_side, new_side, old_qty, new_qty, flip_type, timestamp):
        self.price = price
        self.old_side = old_side
        self.new_side = new_side
        self.old_qty = old_qty
        self.new_qty = new_qty
        self.flip_type = flip_type  # "FLIP_TO_RESISTANCE" o "FLIP_TO_SUPPORT"
        self.timestamp = timestamp


class FlippingDetector:
    """Detecta niveles que cambian de bids a asks (soporte → resistencia) y viceversa."""

    def __init__(self) -> None:
        # Historial de walls por precio: {price: [{"side", "qty", "timestamp"}]}
        self._wall_history: dict[float, list] = {}
        self._history: deque[FlipEvent] = deque(maxlen=200)
        self._indicators: dict = {}

    def update(self, wall_bids: dict, wall_asks: dict, mid_price: float) -> None:
        now = time.time()
        cutoff = now - FLIP_HISTORY_WINDOW

        # Registrar walls actuales en historial
        for price, wall in wall_bids.items():
            key = self._round_price(price)
            if key not in self._wall_history:
                self._wall_history[key] = []
            entry = {"side": "bid", "qty": wall.qty, "timestamp": now}
            # Solo agregar si cambió de lado desde la última entrada
            if not self._wall_history[key] or self._wall_history[key][-1]["side"] != "bid":
                self._wall_history[key].append(entry)

        for price, wall in wall_asks.items():
            key = self._round_price(price)
            if key not in self._wall_history:
                self._wall_history[key] = []
            entry = {"side": "ask", "qty": wall.qty, "timestamp": now}
            if not self._wall_history[key] or self._wall_history[key][-1]["side"] != "ask":
                self._wall_history[key].append(entry)

        # Detectar flips
        self._detect_flips(wall_bids, wall_asks, now, cutoff)

        # Limpiar historial viejo
        for key in list(self._wall_history.keys()):
            self._wall_history[key] = [e for e in self._wall_history[key] if e["timestamp"] >= cutoff]
            if not self._wall_history[key]:
                del self._wall_history[key]

        self._calculate_indicators(now)

    def _round_price(self, price: float) -> float:
        """Redondea precio al $50 más cercano."""
        return round(price / FLIP_PRICE_TOLERANCE) * FLIP_PRICE_TOLERANCE

    def _detect_flips(self, wall_bids: dict, wall_asks: dict, now: float, cutoff: float) -> None:
        """Verifica si algún precio bid ahora es ask o viceversa."""
        bid_prices = {self._round_price(p): (p, w) for p, w in wall_bids.items() if w.qty >= FLIP_MIN_QTY}
        ask_prices = {self._round_price(p): (p, w) for p, w in wall_asks.items() if w.qty >= FLIP_MIN_QTY}

        # Buscar en historial: precios que tenían bid y ahora tienen ask
        for rounded_price, hist in self._wall_history.items():
            if len(hist) < 2:
                continue

            # Filtrar recientes
            recent_hist = [e for e in hist if e["timestamp"] >= cutoff]
            if len(recent_hist) < 2:
                continue

            sides_sequence = [e["side"] for e in recent_hist]

            # Detectar transición bid → ask
            for i in range(len(sides_sequence) - 1):
                if sides_sequence[i] == "bid" and sides_sequence[i + 1] == "ask":
                    old_entry = recent_hist[i]
                    new_entry = recent_hist[i + 1]
                    if (old_entry["qty"] >= FLIP_MIN_QTY and
                            new_entry["qty"] >= FLIP_MIN_QTY and
                            now - new_entry["timestamp"] < 30.0):  # flip reciente
                        # Verificar no duplicado
                        if not self._is_duplicate(rounded_price, "FLIP_TO_RESISTANCE", now):
                            self._history.append(FlipEvent(
                                price=rounded_price,
                                old_side="bid", new_side="ask",
                                old_qty=old_entry["qty"],
                                new_qty=new_entry["qty"],
                                flip_type="FLIP_TO_RESISTANCE",
                                timestamp=now,
                            ))

                # Detectar transición ask → bid
                elif sides_sequence[i] == "ask" and sides_sequence[i + 1] == "bid":
                    old_entry = recent_hist[i]
                    new_entry = recent_hist[i + 1]
                    if (old_entry["qty"] >= FLIP_MIN_QTY and
                            new_entry["qty"] >= FLIP_MIN_QTY and
                            now - new_entry["timestamp"] < 30.0):
                        if not self._is_duplicate(rounded_price, "FLIP_TO_SUPPORT", now):
                            self._history.append(FlipEvent(
                                price=rounded_price,
                                old_side="ask", new_side="bid",
                                old_qty=old_entry["qty"],
                                new_qty=new_entry["qty"],
                                flip_type="FLIP_TO_SUPPORT",
                                timestamp=now,
                            ))

    def _is_duplicate(self, price: float, flip_type: str, now: float) -> bool:
        """Evita duplicados en la misma zona en corto tiempo."""
        for e in reversed(list(self._history)):
            if abs(e.price - price) <= FLIP_PRICE_TOLERANCE and e.flip_type == flip_type:
                if now - e.timestamp < 60.0:
                    return True
        return False

    def _calculate_indicators(self, now: float) -> None:
        recent_detected = [e for e in self._history if now - e.timestamp <= FLIP_DETECTED_WINDOW]
        recent_30m = [e for e in self._history if now - e.timestamp <= FLIP_HISTORY_WINDOW]

        flipping_detected = len(recent_detected) > 0
        flipping_last: Optional[dict] = None
        if self._history:
            e = self._history[-1]
            flipping_last = {
                "price": e.price, "old_side": e.old_side, "new_side": e.new_side,
                "old_qty": e.old_qty, "new_qty": e.new_qty,
                "flip_type": e.flip_type, "timestamp": e.timestamp,
            }

        to_support = sum(1 for e in recent_30m if e.flip_type == "FLIP_TO_SUPPORT")
        to_resistance = sum(1 for e in recent_30m if e.flip_type == "FLIP_TO_RESISTANCE")

        if to_support > to_resistance:
            flipping_direction = "BULLISH"
        elif to_resistance > to_support:
            flipping_direction = "BEARISH"
        else:
            flipping_direction = "NEUTRAL"

        flipping_zones = [
            {"price": e.price, "flip_type": e.flip_type, "timestamp": e.timestamp}
            for e in recent_30m
        ]

        self._indicators = {
            "flipping_detected": flipping_detected,
            "flipping_last": flipping_last,
            "flipping_count_30m": len(recent_30m),
            "flipping_to_support_count": to_support,
            "flipping_to_resistance_count": to_resistance,
            "flipping_direction": flipping_direction,
            "flipping_zones": flipping_zones,
        }

    def get_indicators(self) -> dict:
        return dict(self._indicators)
