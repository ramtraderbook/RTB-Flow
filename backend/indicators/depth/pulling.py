"""PullingDetector — detecta retiro de liquidez del orderbook."""
from __future__ import annotations
import math
from collections import deque
from typing import Optional

from backend.indicators.depth.book_tracker import BookChange

PULLING_SIGNIFICANT_BTC = 0.5
BIN_SIZE = 100      # $100 bins
WINDOW_SECONDS = 300  # 5 minutos
NEAR_PRICE_RANGE = 200  # $200


class PullingEvent:
    __slots__ = ("price", "side", "qty", "timestamp", "significant")

    def __init__(self, price: float, side: str, qty: float, timestamp: float, significant: bool):
        self.price = price
        self.side = side
        self.qty = qty
        self.timestamp = timestamp
        self.significant = significant


class PullingDetector:
    """Detecta y clasifica retiros de liquidez del orderbook."""

    def __init__(self) -> None:
        self._events: deque[PullingEvent] = deque(maxlen=2000)
        self._current_price: float = 0.0
        self._indicators: dict = {}
        # Reloj de eventos (sim-time, segundos época): avanza SOLO con el
        # timestamp del BookChange que dispara el cálculo — wall-clock en
        # live ≡ sim-clock en backtest (fidelidad CORE; nunca time.time()).
        self._last_event_ts_s: float = 0.0

    def set_price(self, price: float) -> None:
        self._current_price = price

    def on_book_changes(self, changes: list[BookChange], bids: dict, asks: dict) -> None:
        # Fuente de tiempo: BookChange.timestamp (ms época, evento de depth
        # T/E de Binance en live ≡ sim-clock del replay en backtest). Sin
        # cambios en el snapshot, el reloj de eventos no retrocede.
        if changes:
            self._last_event_ts_s = max(ch.timestamp for ch in changes) / 1000.0
        now = self._last_event_ts_s
        for ch in changes:
            if ch.change_type in ("PULLING", "REMOVED_LEVEL"):
                qty_removed = abs(ch.qty_delta)
                significant = qty_removed >= PULLING_SIGNIFICANT_BTC
                self._events.append(PullingEvent(
                    price=ch.price,
                    side=ch.side,
                    qty=qty_removed,
                    timestamp=now,
                    significant=significant,
                ))
        self._calculate_indicators(now)

    def _calculate_indicators(self, now: float) -> None:
        cutoff = now - WINDOW_SECONDS
        recent = [e for e in self._events if e.timestamp >= cutoff]

        pulling_bid_volume_5m = sum(e.qty for e in recent if e.side == "bid")
        pulling_ask_volume_5m = sum(e.qty for e in recent if e.side == "ask")
        pulling_bid_count_5m = sum(1 for e in recent if e.side == "bid")
        pulling_ask_count_5m = sum(1 for e in recent if e.side == "ask")

        if pulling_bid_volume_5m > pulling_ask_volume_5m:
            pulling_dominant = "BID"
        elif pulling_ask_volume_5m > pulling_bid_volume_5m:
            pulling_dominant = "ASK"
        else:
            pulling_dominant = "NEUTRAL"

        # Last significant event
        significant_list = [e for e in reversed(list(self._events)) if e.significant]
        pulling_significant_last: Optional[dict] = None
        if significant_list:
            e = significant_list[0]
            pulling_significant_last = {
                "price": e.price, "side": e.side, "qty": e.qty,
                "timestamp": e.timestamp, "significant": e.significant,
            }

        # Near price events
        pulling_near_price = False
        if self._current_price > 0:
            for e in recent:
                if abs(e.price - self._current_price) <= NEAR_PRICE_RANGE:
                    pulling_near_price = True
                    break

        # Zones: bins of $100
        zones: dict[float, dict] = {}
        for e in recent:
            bin_key = float(math.floor(e.price / BIN_SIZE) * BIN_SIZE)
            if bin_key not in zones:
                zones[bin_key] = {"price": bin_key, "bid_qty": 0.0, "ask_qty": 0.0}
            if e.side == "bid":
                zones[bin_key]["bid_qty"] += e.qty
            else:
                zones[bin_key]["ask_qty"] += e.qty

        pulling_zones = sorted(zones.values(), key=lambda x: x["price"], reverse=True)

        # Direction signal: BULLISH si se retiran asks (sube), BEARISH si bids (baja)
        if pulling_ask_volume_5m > pulling_bid_volume_5m * 1.5:
            pulling_direction_signal = "BULLISH"
        elif pulling_bid_volume_5m > pulling_ask_volume_5m * 1.5:
            pulling_direction_signal = "BEARISH"
        else:
            pulling_direction_signal = "NEUTRAL"

        self._indicators = {
            "pulling_bid_volume_5m": pulling_bid_volume_5m,
            "pulling_ask_volume_5m": pulling_ask_volume_5m,
            "pulling_bid_count_5m": pulling_bid_count_5m,
            "pulling_ask_count_5m": pulling_ask_count_5m,
            "pulling_dominant": pulling_dominant,
            "pulling_significant_last": pulling_significant_last,
            "pulling_near_price": pulling_near_price,
            "pulling_zones": pulling_zones,
            "pulling_direction_signal": pulling_direction_signal,
        }

    def get_indicators(self) -> dict:
        return dict(self._indicators)

    def get_recent_significant(self, window_seconds: float = 10.0) -> list[PullingEvent]:
        """Retorna eventos significativos recientes (ventana por sim-time)."""
        cutoff = self._last_event_ts_s - window_seconds
        return [e for e in self._events if e.significant and e.timestamp >= cutoff]
