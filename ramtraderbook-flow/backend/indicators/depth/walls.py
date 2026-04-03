"""WallDetector — detecta walls en el orderbook."""
from __future__ import annotations
import time
import statistics
from dataclasses import dataclass, field
from typing import Optional

from backend.indicators.depth.book_tracker import BookChange

WALL_THRESHOLD_ABS = 5.0   # BTC
WALL_THRESHOLD_SIGMA = 2.0
WALL_REAPPEAR_WINDOW = 2.0  # segundos para considerar mismo wall


@dataclass
class WallInfo:
    price: float
    qty: float
    side: str
    first_seen: float
    last_seen: float
    peak_qty: float


class WallDetector:
    """Detecta y rastrea walls en el orderbook."""

    def __init__(self) -> None:
        self._bid_walls: dict[float, WallInfo] = {}
        self._ask_walls: dict[float, WallInfo] = {}
        self._recently_removed: dict[str, float] = {}  # "side:price" -> timestamp
        self._indicators: dict = {}

    def on_book_changes(self, changes: list[BookChange], bids: dict, asks: dict) -> None:
        """Listener del BookTracker."""
        now = time.time()
        self._update_walls(bids, asks, now)
        self._clean_stale_walls(now)
        self._calculate_indicators(bids, asks)

    def _update_walls(self, bids: dict, asks: dict, now: float) -> None:
        """Recalcula walls a partir del snapshot actual."""
        # Calcular avg y std para bids
        bid_qtys = list(bids.values())
        ask_qtys = list(asks.values())

        bid_avg = statistics.mean(bid_qtys) if bid_qtys else 0.0
        ask_avg = statistics.mean(ask_qtys) if ask_qtys else 0.0

        bid_std = statistics.stdev(bid_qtys) if len(bid_qtys) > 1 else 0.0
        ask_std = statistics.stdev(ask_qtys) if len(ask_qtys) > 1 else 0.0

        bid_threshold = max(WALL_THRESHOLD_ABS, bid_avg + WALL_THRESHOLD_SIGMA * bid_std)
        ask_threshold = max(WALL_THRESHOLD_ABS, ask_avg + WALL_THRESHOLD_SIGMA * ask_std)

        # Procesar bids
        current_bid_wall_prices = set()
        for price, qty in bids.items():
            if qty >= bid_threshold:
                current_bid_wall_prices.add(price)
                if price in self._bid_walls:
                    w = self._bid_walls[price]
                    w.qty = qty
                    w.last_seen = now
                    w.peak_qty = max(w.peak_qty, qty)
                else:
                    # Verificar si reaparece
                    key = f"bid:{price}"
                    if key in self._recently_removed and now - self._recently_removed[key] < WALL_REAPPEAR_WINDOW:
                        first_seen = self._recently_removed.pop(key, now)
                    else:
                        first_seen = now
                    self._bid_walls[price] = WallInfo(
                        price=price, qty=qty, side="bid",
                        first_seen=first_seen, last_seen=now, peak_qty=qty
                    )

        # Eliminar bids que ya no son wall
        for price in list(self._bid_walls.keys()):
            if price not in current_bid_wall_prices:
                self._recently_removed[f"bid:{price}"] = now
                del self._bid_walls[price]

        # Procesar asks
        current_ask_wall_prices = set()
        for price, qty in asks.items():
            if qty >= ask_threshold:
                current_ask_wall_prices.add(price)
                if price in self._ask_walls:
                    w = self._ask_walls[price]
                    w.qty = qty
                    w.last_seen = now
                    w.peak_qty = max(w.peak_qty, qty)
                else:
                    key = f"ask:{price}"
                    if key in self._recently_removed and now - self._recently_removed[key] < WALL_REAPPEAR_WINDOW:
                        first_seen = self._recently_removed.pop(key, now)
                    else:
                        first_seen = now
                    self._ask_walls[price] = WallInfo(
                        price=price, qty=qty, side="ask",
                        first_seen=first_seen, last_seen=now, peak_qty=qty
                    )

        # Eliminar asks que ya no son wall
        for price in list(self._ask_walls.keys()):
            if price not in current_ask_wall_prices:
                self._recently_removed[f"ask:{price}"] = now
                del self._ask_walls[price]

        # Limpiar recently_removed stale
        cutoff = now - 10.0
        self._recently_removed = {k: v for k, v in self._recently_removed.items() if v > cutoff}

    def _clean_stale_walls(self, now: float) -> None:
        """Elimina walls no actualizados hace más de 5 segundos."""
        for price in list(self._bid_walls.keys()):
            if now - self._bid_walls[price].last_seen > 5.0:
                del self._bid_walls[price]
        for price in list(self._ask_walls.keys()):
            if now - self._ask_walls[price].last_seen > 5.0:
                del self._ask_walls[price]

    def _calculate_indicators(self, bids: dict, asks: dict) -> None:
        bid_walls_list = [
            {"price": w.price, "qty": w.qty, "first_seen": w.first_seen,
             "last_seen": w.last_seen, "peak_qty": w.peak_qty}
            for w in sorted(self._bid_walls.values(), key=lambda x: x.price, reverse=True)
        ]
        ask_walls_list = [
            {"price": w.price, "qty": w.qty, "first_seen": w.first_seen,
             "last_seen": w.last_seen, "peak_qty": w.peak_qty}
            for w in sorted(self._ask_walls.values(), key=lambda x: x.price)
        ]

        # Nearest walls
        nearest_bid_wall = bid_walls_list[0] if bid_walls_list else None
        nearest_ask_wall = ask_walls_list[0] if ask_walls_list else None

        # Dominant
        total_bid_wall_qty = sum(w.qty for w in self._bid_walls.values())
        total_ask_wall_qty = sum(w.qty for w in self._ask_walls.values())
        if total_bid_wall_qty > total_ask_wall_qty:
            wall_dominant = "BID"
        elif total_ask_wall_qty > total_bid_wall_qty:
            wall_dominant = "ASK"
        else:
            wall_dominant = "NEUTRAL"

        # Thick wall detection
        thick_wall_bid = self._detect_thick_wall("bid", bids)
        thick_wall_ask = self._detect_thick_wall("ask", asks)

        self._indicators = {
            "bid_walls": bid_walls_list,
            "ask_walls": ask_walls_list,
            "bid_wall_count": len(bid_walls_list),
            "ask_wall_count": len(ask_walls_list),
            "bid_wall_near_price": nearest_bid_wall["price"] if nearest_bid_wall else None,
            "ask_wall_near_price": nearest_ask_wall["price"] if nearest_ask_wall else None,
            "nearest_bid_wall": nearest_bid_wall,
            "nearest_ask_wall": nearest_ask_wall,
            "wall_dominant": wall_dominant,
            "thick_wall_bid": thick_wall_bid,
            "thick_wall_ask": thick_wall_ask,
            "wall_total_bid_qty": total_bid_wall_qty,
            "wall_total_ask_qty": total_ask_wall_qty,
        }

    def _detect_thick_wall(self, side: str, book: dict) -> bool:
        """Detecta si hay 3+ niveles consecutivos con qty > avg + 1.5*std."""
        if len(book) < 3:
            return False
        qtys = list(book.values())
        avg = statistics.mean(qtys) if qtys else 0.0
        std = statistics.stdev(qtys) if len(qtys) > 1 else 0.0
        threshold = avg + 1.5 * std

        sorted_prices = sorted(book.keys(), reverse=(side == "bid"))
        consecutive = 0
        for price in sorted_prices:
            if book[price] >= threshold:
                consecutive += 1
                if consecutive >= 3:
                    return True
            else:
                consecutive = 0
        return False

    def get_current_walls(self) -> tuple[dict, dict]:
        """Retorna (bid_walls, ask_walls) como dicts price->WallInfo."""
        return dict(self._bid_walls), dict(self._ask_walls)

    def get_indicators(self) -> dict:
        return dict(self._indicators)
