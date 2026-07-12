"""BookTracker — compara snapshots del orderbook y clasifica cambios."""
from __future__ import annotations
import time
from dataclasses import dataclass, field
from typing import Callable


@dataclass
class BookChange:
    price: float
    side: str              # "bid" o "ask"
    qty_before: float
    qty_after: float
    qty_delta: float
    change_type: str       # "PULLING", "STACKING", "EXECUTION", "NEW_LEVEL", "REMOVED_LEVEL"
    trade_volume: float    # volumen de trades en este precio en el intervalo
    timestamp: float


class BookTracker:
    """Rastrea cambios entre snapshots del orderbook correlacionando con trades."""

    def __init__(self):
        self.prev_bids: dict[float, float] = {}
        self.prev_asks: dict[float, float] = {}
        self.trade_buffer: list = []
        self._listeners: list[Callable] = []
        self.last_snapshot_time: float = 0.0
        self._initialized: bool = False

    def add_trade(self, trade: dict) -> None:
        self.trade_buffer.append(trade)

    def process_depth(self, depth: dict) -> list[BookChange]:
        new_bids = {float(b[0]): float(b[1]) for b in depth.get("bids", [])}
        new_asks = {float(a[0]): float(a[1]) for a in depth.get("asks", [])}

        if not self._initialized:
            self.prev_bids = new_bids
            self.prev_asks = new_asks
            self._initialized = True
            self.trade_buffer.clear()
            # Sellar el ts del snapshot semilla: sin esto, los BookChange del
            # SEGUNDO snapshot caerían al fallback wall-clock de _compare_side
            # (last_snapshot_time == 0) y ese time.time() terminaría publicado
            # en pulling/stacking_significant_last (violación de fidelidad).
            self.last_snapshot_time = depth.get("timestamp", time.time())
            return []

        trades_by_price = self._aggregate_trades_by_price()
        changes: list[BookChange] = []
        changes.extend(self._compare_side("bid", self.prev_bids, new_bids, trades_by_price))
        changes.extend(self._compare_side("ask", self.prev_asks, new_asks, trades_by_price))

        self.prev_bids = new_bids
        self.prev_asks = new_asks
        self.trade_buffer.clear()
        self.last_snapshot_time = depth.get("timestamp", time.time())

        for cb in self._listeners:
            try:
                cb(changes, new_bids, new_asks)
            except Exception:
                pass

        return changes

    def register_listener(self, callback: Callable) -> None:
        self._listeners.append(callback)

    def _aggregate_trades_by_price(self) -> dict[float, float]:
        result: dict[float, float] = {}
        for trade in self.trade_buffer:
            price = round(float(trade.get("price", 0)), 1)
            result[price] = result.get(price, 0.0) + float(trade.get("quantity", 0))
        return result

    def _compare_side(self, side: str, old: dict, new: dict, trades: dict) -> list[BookChange]:
        changes = []
        all_prices = set(old.keys()) | set(new.keys())
        ts = self.last_snapshot_time or time.time()

        for price in all_prices:
            qty_before = old.get(price, 0.0)
            qty_after = new.get(price, 0.0)
            qty_delta = qty_after - qty_before
            trade_vol = trades.get(round(price, 1), 0.0)

            if abs(qty_delta) < 0.0001:
                continue

            change_type = self._classify(qty_before, qty_after, qty_delta, trade_vol)
            changes.append(BookChange(
                price=price, side=side,
                qty_before=qty_before, qty_after=qty_after,
                qty_delta=qty_delta, change_type=change_type,
                trade_volume=trade_vol, timestamp=ts,
            ))

        return changes

    def _classify(self, before: float, after: float, delta: float, trade_vol: float) -> str:
        if before == 0.0 and after > 0.0:
            return "NEW_LEVEL"
        if before > 0.0 and after == 0.0:
            if trade_vol >= before * 0.8:
                return "EXECUTION"
            return "REMOVED_LEVEL"
        if delta < 0.0:
            if trade_vol >= abs(delta) * 0.8:
                return "EXECUTION"
            return "PULLING"
        if delta > 0.0:
            return "STACKING"
        return "UNKNOWN"
