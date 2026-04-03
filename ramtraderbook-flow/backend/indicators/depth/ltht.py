"""LTHTClassifier — clasifica walls por persistencia temporal."""
from __future__ import annotations
import time
from typing import Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from backend.indicators.depth.walls import WallDetector, WallInfo
    from backend.indicators.depth.book_tracker import BookChange

# Umbrales de persistencia en segundos
VERY_SHORT_MAX = 120      # <2min
STHT_MIN = 120            # 2min
STHT_MAX = 600            # 10min
LTHT_MIN = 600            # 10min
LTHT_MAX = 1800           # 30min
STRONG_LTHT_MIN = 1800    # >30min


def _classify_persistence(duration_seconds: float) -> str:
    if duration_seconds < VERY_SHORT_MAX:
        return "VERY_SHORT"
    elif duration_seconds < STHT_MAX:
        return "STHT"
    elif duration_seconds < LTHT_MAX:
        return "LTHT"
    else:
        return "STRONG_LTHT"


class LTHTClassifier:
    """Clasifica walls por persistencia temporal (STHT/LTHT/STRONG_LTHT)."""

    def __init__(self, wall_detector: "WallDetector") -> None:
        self.wall_detector = wall_detector
        self._indicators: dict = {}

    def update(self, wall_bids: dict, wall_asks: dict, changes: list) -> None:
        """Recalcula clasificaciones basado en walls actuales."""
        now = time.time()

        ltht_bid_levels = []
        ltht_ask_levels = []
        stht_bid_levels = []
        stht_ask_levels = []

        ltht_nearest_bid: Optional[dict] = None
        ltht_nearest_ask: Optional[dict] = None

        # Clasificar bids
        for price, wall in sorted(wall_bids.items(), reverse=True):
            duration = now - wall.first_seen
            classification = _classify_persistence(duration)
            entry = {
                "price": price,
                "qty": wall.qty,
                "duration_s": duration,
                "classification": classification,
                "first_seen": wall.first_seen,
                "peak_qty": wall.peak_qty,
            }
            if classification in ("LTHT", "STRONG_LTHT"):
                ltht_bid_levels.append(entry)
                if ltht_nearest_bid is None:
                    ltht_nearest_bid = entry
            elif classification == "STHT":
                stht_bid_levels.append(entry)

        # Clasificar asks
        for price, wall in sorted(wall_asks.items()):
            duration = now - wall.first_seen
            classification = _classify_persistence(duration)
            entry = {
                "price": price,
                "qty": wall.qty,
                "duration_s": duration,
                "classification": classification,
                "first_seen": wall.first_seen,
                "peak_qty": wall.peak_qty,
            }
            if classification in ("LTHT", "STRONG_LTHT"):
                ltht_ask_levels.append(entry)
                if ltht_nearest_ask is None:
                    ltht_nearest_ask = entry
            elif classification == "STHT":
                stht_ask_levels.append(entry)

        # Channeling: si hay LTHT en bid Y LTHT en ask
        channeling_active = len(ltht_bid_levels) > 0 and len(ltht_ask_levels) > 0
        channeling_high: Optional[float] = None
        channeling_low: Optional[float] = None
        channeling_range: Optional[float] = None

        if channeling_active:
            channeling_high = ltht_ask_levels[0]["price"]  # nearest ask LTHT
            channeling_low = ltht_bid_levels[0]["price"]   # nearest bid LTHT
            if channeling_high is not None and channeling_low is not None:
                channeling_range = channeling_high - channeling_low

        self._indicators = {
            "ltht_bid_levels": ltht_bid_levels,
            "ltht_ask_levels": ltht_ask_levels,
            "stht_bid_levels": stht_bid_levels,
            "stht_ask_levels": stht_ask_levels,
            "ltht_count_bid": len(ltht_bid_levels),
            "ltht_count_ask": len(ltht_ask_levels),
            "ltht_nearest_bid": ltht_nearest_bid,
            "ltht_nearest_ask": ltht_nearest_ask,
            "channeling_active": channeling_active,
            "channeling_high": channeling_high,
            "channeling_low": channeling_low,
            "channeling_range": channeling_range,
        }

    def get_indicators(self) -> dict:
        return dict(self._indicators)
