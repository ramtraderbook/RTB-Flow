"""SpoofingDetector — detecta posible spoofing en el orderbook."""
from __future__ import annotations
import time
from collections import deque
from typing import Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from backend.indicators.depth.walls import WallDetector, WallInfo
    from backend.indicators.depth.book_tracker import BookChange

SPOOFING_QTY_MIN = 2.0          # BTC mínimo
SPOOFING_MAX_DURATION = 600.0   # 10 minutos máximo
SPOOFING_NEAR_DISTANCE = 200.0  # $200 del wall
SPOOFING_DISAPPEAR_RATIO = 0.80  # qty debe caer >80%
SPOOFING_RECENT_WINDOW = 120.0   # 2 minutos para spoofing_detected
WINDOW_5M = 300.0


class SpoofingEvent:
    __slots__ = (
        "price", "side", "qty", "existed_seconds",
        "distance_when_pulled", "implied_direction", "timestamp"
    )

    def __init__(self, price, side, qty, existed_seconds, distance_when_pulled, implied_direction, timestamp):
        self.price = price
        self.side = side
        self.qty = qty
        self.existed_seconds = existed_seconds
        self.distance_when_pulled = distance_when_pulled
        self.implied_direction = implied_direction
        self.timestamp = timestamp


class SpoofingDetector:
    """Detecta cuando un wall significativo desaparece sin ser ejecutado."""

    def __init__(self, wall_detector: "WallDetector") -> None:
        self.wall_detector = wall_detector
        self._history: deque[SpoofingEvent] = deque(maxlen=50)
        # Rastrear candidatos: "side:price" -> {qty, first_seen, min_distance}
        self._candidates: dict[str, dict] = {}
        self._prev_wall_bids: dict = {}
        self._prev_wall_asks: dict = {}
        self._indicators: dict = {}

    def update(
        self,
        wall_bids: dict,
        wall_asks: dict,
        mid_price: float,
        changes: list,
    ) -> None:
        """Detecta spoofing comparando walls previos con actuales."""
        now = time.time()

        # Actualizar distancias mínimas para candidatos actuales
        for key, info in list(self._candidates.items()):
            if mid_price > 0 and info.get("price"):
                dist = abs(info["price"] - mid_price)
                if dist < info.get("min_distance", float("inf")):
                    info["min_distance"] = dist

        # Verificar si walls previos desaparecieron
        self._check_disappeared(self._prev_wall_bids, wall_bids, "bid", mid_price, now)
        self._check_disappeared(self._prev_wall_asks, wall_asks, "ask", mid_price, now)

        # Registrar candidatos para walls actuales
        for price, wall in wall_bids.items():
            key = f"bid:{price}"
            if key not in self._candidates and wall.qty >= SPOOFING_QTY_MIN:
                self._candidates[key] = {
                    "price": price,
                    "side": "bid",
                    "qty": wall.qty,
                    "first_seen": wall.first_seen,
                    "min_distance": abs(price - mid_price) if mid_price else float("inf"),
                }
        for price, wall in wall_asks.items():
            key = f"ask:{price}"
            if key not in self._candidates and wall.qty >= SPOOFING_QTY_MIN:
                self._candidates[key] = {
                    "price": price,
                    "side": "ask",
                    "qty": wall.qty,
                    "first_seen": wall.first_seen,
                    "min_distance": abs(price - mid_price) if mid_price else float("inf"),
                }

        # Limpiar candidatos expirados
        for key in list(self._candidates.keys()):
            info = self._candidates[key]
            if now - info["first_seen"] > SPOOFING_MAX_DURATION * 2:
                del self._candidates[key]

        self._prev_wall_bids = dict(wall_bids)
        self._prev_wall_asks = dict(wall_asks)
        self._calculate_indicators(now)

    def _check_disappeared(
        self,
        prev_walls: dict,
        curr_walls: dict,
        side: str,
        mid_price: float,
        now: float,
    ) -> None:
        """Verifica si un wall desapareció sin ejecución."""
        for price, wall in prev_walls.items():
            if price not in curr_walls:
                # Wall desapareció
                key = f"{side}:{price}"
                candidate = self._candidates.get(key)
                if not candidate:
                    continue

                qty = candidate["qty"]
                if qty < SPOOFING_QTY_MIN:
                    del self._candidates[key]
                    continue

                existed_seconds = now - candidate["first_seen"]
                if existed_seconds > SPOOFING_MAX_DURATION:
                    del self._candidates[key]
                    continue

                min_distance = candidate.get("min_distance", float("inf"))
                if min_distance > SPOOFING_NEAR_DISTANCE:
                    del self._candidates[key]
                    continue

                # Condiciones cumplidas → spoofing detectado
                implied_direction = "BULLISH" if side == "ask" else "BEARISH"
                event = SpoofingEvent(
                    price=price,
                    side=side,
                    qty=qty,
                    existed_seconds=existed_seconds,
                    distance_when_pulled=min_distance,
                    implied_direction=implied_direction,
                    timestamp=now,
                )
                self._history.append(event)
                del self._candidates[key]

    def _calculate_indicators(self, now: float) -> None:
        recent_2m = [e for e in self._history if now - e.timestamp <= SPOOFING_RECENT_WINDOW]
        recent_5m = [e for e in self._history if now - e.timestamp <= WINDOW_5M]
        recent_20 = list(self._history)[-20:]

        spoofing_detected = len(recent_2m) > 0
        spoofing_last: Optional[dict] = None
        if self._history:
            e = self._history[-1]
            spoofing_last = {
                "price": e.price, "side": e.side, "qty": e.qty,
                "existed_seconds": e.existed_seconds,
                "distance_when_pulled": e.distance_when_pulled,
                "implied_direction": e.implied_direction,
                "timestamp": e.timestamp,
            }

        spoofing_bid_5m = sum(1 for e in recent_5m if e.side == "bid")
        spoofing_ask_5m = sum(1 for e in recent_5m if e.side == "ask")

        if spoofing_bid_5m > spoofing_ask_5m:
            spoofing_direction = "BEARISH"
        elif spoofing_ask_5m > spoofing_bid_5m:
            spoofing_direction = "BULLISH"
        else:
            spoofing_direction = "NEUTRAL"

        spoofing_zones = list({e.price for e in recent_5m})

        spoofing_recent = [
            {
                "price": e.price, "side": e.side, "qty": e.qty,
                "existed_seconds": e.existed_seconds,
                "distance_when_pulled": e.distance_when_pulled,
                "implied_direction": e.implied_direction,
                "timestamp": e.timestamp,
            }
            for e in recent_20
        ]

        self._indicators = {
            "spoofing_detected": spoofing_detected,
            "spoofing_last": spoofing_last,
            "spoofing_count_5m": len(recent_5m),
            "spoofing_bid_count_5m": spoofing_bid_5m,
            "spoofing_ask_count_5m": spoofing_ask_5m,
            "spoofing_direction": spoofing_direction,
            "spoofing_zones": spoofing_zones,
            "spoofing_recent": spoofing_recent,
        }

    def get_indicators(self) -> dict:
        return dict(self._indicators)
