"""PayMovementDetector — detecta Pay Up y Pay Down en el orderbook."""
from __future__ import annotations
import time
from collections import deque
from typing import Optional

from backend.indicators.depth.book_tracker import BookChange

PAY_MIN_BTC = 1.0       # BTC mínimo
PAY_PRICE_RANGE_LOW = 10.0    # $10 mínimo arriba/abajo
PAY_PRICE_RANGE_HIGH = 200.0  # $200 máximo arriba/abajo
PAY_QTY_TOLERANCE = 0.30      # ±30% de qty
PAY_SNAPSHOT_WINDOW = 2       # 2 snapshots (200ms)
WINDOW_5M = 300.0
DETECTED_WINDOW = 60.0        # 1 minuto para pay_*_detected


class PayEvent:
    __slots__ = ("direction", "pull_price", "stack_price", "qty", "timestamp")

    def __init__(self, direction: str, pull_price: float, stack_price: float, qty: float, timestamp: float):
        self.direction = direction  # "BULLISH" (pay up) o "BEARISH" (pay down)
        self.pull_price = pull_price
        self.stack_price = stack_price
        self.qty = qty
        self.timestamp = timestamp


class PayMovementDetector:
    """Detecta Pay Up/Down: retiro de bid/ask seguido de stacking en nivel cercano."""

    def __init__(self) -> None:
        # Buffer rolling de cambios recientes
        self._recent_pulls: deque[dict] = deque(maxlen=100)
        self._recent_stacks: deque[dict] = deque(maxlen=100)
        self._events: deque[PayEvent] = deque(maxlen=500)
        self._indicators: dict = {}

    def on_book_changes(self, changes: list[BookChange], bids: dict, asks: dict) -> None:
        now = time.time()

        for ch in changes:
            if ch.change_type in ("PULLING", "REMOVED_LEVEL") and abs(ch.qty_delta) >= PAY_MIN_BTC:
                self._recent_pulls.append({
                    "price": ch.price,
                    "side": ch.side,
                    "qty": abs(ch.qty_delta),
                    "timestamp": now,
                })
            elif ch.change_type in ("STACKING", "NEW_LEVEL") and abs(ch.qty_delta) >= PAY_MIN_BTC:
                self._recent_stacks.append({
                    "price": ch.price,
                    "side": ch.side,
                    "qty": abs(ch.qty_delta),
                    "timestamp": now,
                })

        # Detectar patrones Pay Up/Down
        self._detect_pay_patterns(now)
        self._calculate_indicators(now)

    def _detect_pay_patterns(self, now: float) -> None:
        """Busca patrones de pull + stack en niveles cercanos dentro de 200ms."""
        cutoff = now - 0.2  # 200ms window

        recent_p = [p for p in self._recent_pulls if p["timestamp"] >= cutoff]
        recent_s = [s for s in self._recent_stacks if s["timestamp"] >= cutoff]

        for pull in recent_p:
            for stack in recent_s:
                if stack["timestamp"] < pull["timestamp"]:
                    continue  # stack debe ser después del pull

                pull_price = pull["price"]
                stack_price = stack["price"]
                price_diff = stack_price - pull_price

                # Pay Up: pull en bid, stack en bid $10-$200 arriba
                if (pull["side"] == "bid" and stack["side"] == "bid"
                        and PAY_PRICE_RANGE_LOW <= price_diff <= PAY_PRICE_RANGE_HIGH):
                    qty_ratio = abs(stack["qty"] - pull["qty"]) / max(pull["qty"], 0.001)
                    if qty_ratio <= PAY_QTY_TOLERANCE:
                        if not self._is_duplicate("BULLISH", stack_price, now):
                            self._events.append(PayEvent(
                                direction="BULLISH",
                                pull_price=pull_price,
                                stack_price=stack_price,
                                qty=pull["qty"],
                                timestamp=now,
                            ))

                # Pay Down: pull en ask, stack en ask $10-$200 abajo
                elif (pull["side"] == "ask" and stack["side"] == "ask"
                        and PAY_PRICE_RANGE_LOW <= -price_diff <= PAY_PRICE_RANGE_HIGH):
                    qty_ratio = abs(stack["qty"] - pull["qty"]) / max(pull["qty"], 0.001)
                    if qty_ratio <= PAY_QTY_TOLERANCE:
                        if not self._is_duplicate("BEARISH", stack_price, now):
                            self._events.append(PayEvent(
                                direction="BEARISH",
                                pull_price=pull_price,
                                stack_price=stack_price,
                                qty=pull["qty"],
                                timestamp=now,
                            ))

    def _is_duplicate(self, direction: str, price: float, now: float) -> bool:
        for e in reversed(list(self._events)):
            if e.direction == direction and abs(e.stack_price - price) < 100:
                if now - e.timestamp < 5.0:
                    return True
        return False

    def _calculate_indicators(self, now: float) -> None:
        recent_1m = [e for e in self._events if now - e.timestamp <= DETECTED_WINDOW]
        recent_5m = [e for e in self._events if now - e.timestamp <= WINDOW_5M]

        pay_up_events_1m = [e for e in recent_1m if e.direction == "BULLISH"]
        pay_down_events_1m = [e for e in recent_1m if e.direction == "BEARISH"]
        pay_up_5m = [e for e in recent_5m if e.direction == "BULLISH"]
        pay_down_5m = [e for e in recent_5m if e.direction == "BEARISH"]

        pay_up_detected = len(pay_up_events_1m) > 0
        pay_down_detected = len(pay_down_events_1m) > 0

        pay_up_last: Optional[dict] = None
        pay_down_last: Optional[dict] = None

        if pay_up_events_1m:
            e = pay_up_events_1m[-1]
            pay_up_last = {
                "pull_price": e.pull_price, "stack_price": e.stack_price,
                "qty": e.qty, "timestamp": e.timestamp,
            }
        if pay_down_events_1m:
            e = pay_down_events_1m[-1]
            pay_down_last = {
                "pull_price": e.pull_price, "stack_price": e.stack_price,
                "qty": e.qty, "timestamp": e.timestamp,
            }

        if pay_up_detected and not pay_down_detected:
            direction = "BULLISH"
        elif pay_down_detected and not pay_up_detected:
            direction = "BEARISH"
        elif pay_up_detected and pay_down_detected:
            direction = "BULLISH" if len(pay_up_events_1m) >= len(pay_down_events_1m) else "BEARISH"
        else:
            direction = "NEUTRAL"

        self._indicators = {
            "pay_up_detected": pay_up_detected,
            "pay_up_last": pay_up_last,
            "pay_up_count_5m": len(pay_up_5m),
            "pay_down_detected": pay_down_detected,
            "pay_down_last": pay_down_last,
            "pay_down_count_5m": len(pay_down_5m),
            "pay_movement_direction": direction,
        }

    def get_indicators(self) -> dict:
        return dict(self._indicators)
