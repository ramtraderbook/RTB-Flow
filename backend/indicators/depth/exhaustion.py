"""ExhaustionDetector — detecta zonas de agotamiento de liquidez en el orderbook."""
from __future__ import annotations
import statistics
from typing import Optional


CONSECUTIVE_LEVELS = 3
EXHAUSTION_RATIO = 0.2  # qty < avg * 0.2


class ExhaustionDetector:
    """Detecta zonas con muy poca liquidez (posibles fast moves)."""

    def __init__(self) -> None:
        self._indicators: dict = {}

    def update(self, bids: dict[float, float], asks: dict[float, float], mid_price: float) -> None:
        """Detecta zonas de agotamiento arriba y abajo del precio."""
        if not mid_price or not bids or not asks:
            self._set_empty()
            return

        # Analizar asks (arriba del precio)
        ask_sorted = sorted((p, q) for p, q in asks.items() if p >= mid_price)
        exhaustion_above, exhaustion_above_zones, exhaustion_nearest_above = self._find_exhaustion(ask_sorted)

        # Analizar bids (abajo del precio)
        bid_sorted = sorted(((p, q) for p, q in bids.items() if p <= mid_price), reverse=True)
        exhaustion_below, exhaustion_below_zones, exhaustion_nearest_below = self._find_exhaustion(bid_sorted)

        # Signal
        if exhaustion_above and exhaustion_below:
            signal = "BOTH"
        elif exhaustion_above:
            signal = "FAST_MOVE_UP_POSSIBLE"
        elif exhaustion_below:
            signal = "FAST_MOVE_DOWN_POSSIBLE"
        else:
            signal = "NONE"

        self._indicators = {
            "exhaustion_above": exhaustion_above,
            "exhaustion_below": exhaustion_below,
            "exhaustion_above_zones": exhaustion_above_zones,
            "exhaustion_below_zones": exhaustion_below_zones,
            "exhaustion_nearest_above": exhaustion_nearest_above,
            "exhaustion_nearest_below": exhaustion_nearest_below,
            "exhaustion_signal": signal,
        }

    def _find_exhaustion(self, sorted_levels: list[tuple]) -> tuple[bool, list, Optional[float]]:
        """Encuentra zonas de agotamiento en niveles ordenados."""
        if len(sorted_levels) < CONSECUTIVE_LEVELS:
            return False, [], None

        qtys = [q for _, q in sorted_levels if q > 0]
        if not qtys:
            return False, [], None

        avg_qty = statistics.mean(qtys)
        threshold = avg_qty * EXHAUSTION_RATIO

        zones = []
        nearest: Optional[float] = None
        consecutive = 0
        zone_start: Optional[float] = None

        for price, qty in sorted_levels:
            if qty < threshold:
                consecutive += 1
                if zone_start is None:
                    zone_start = price
                if consecutive >= CONSECUTIVE_LEVELS:
                    if nearest is None:
                        nearest = zone_start
                    # Add or extend zone
                    if zones and abs(zones[-1]["end"] - price) <= 200:
                        zones[-1]["end"] = price
                        zones[-1]["count"] += 1
                    else:
                        zones.append({
                            "start": zone_start,
                            "end": price,
                            "count": consecutive,
                            "avg_qty": avg_qty,
                        })
            else:
                consecutive = 0
                zone_start = None

        return len(zones) > 0, zones, nearest

    def _set_empty(self) -> None:
        self._indicators = {
            "exhaustion_above": False,
            "exhaustion_below": False,
            "exhaustion_above_zones": [],
            "exhaustion_below_zones": [],
            "exhaustion_nearest_above": None,
            "exhaustion_nearest_below": None,
            "exhaustion_signal": "NONE",
        }

    def get_indicators(self) -> dict:
        return dict(self._indicators)
