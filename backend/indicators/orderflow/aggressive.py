"""AggressiveOrderTracker — Tracking mejorado de órdenes agresivas whale/large."""
from __future__ import annotations
import time
from collections import deque

WHALE_THRESHOLD = 0.1  # BTC
LARGE_THRESHOLD = 0.01  # BTC
BURST_WINDOW = 60.0  # segundos
BURST_MIN_COUNT = 5  # mínimo de whales para burst


class AggressiveOrderTracker:
    """Tracking de órdenes agresivas whale (≥0.1 BTC) y large (≥0.01 BTC)."""

    def __init__(self):
        self._orders: deque = deque(maxlen=500)
        self._recent: deque = deque(maxlen=100)
        self._burst_window: deque = deque()  # ventana deslizante 60s

    def add_trade(self, trade: dict) -> dict | None:
        qty = trade["quantity"]
        if qty < LARGE_THRESHOLD:
            return None

        category = "WHALE" if qty >= WHALE_THRESHOLD else "LARGE"
        side = "BUY" if not trade["is_buyer_maker"] else "SELL"

        order = {
            "timestamp": trade["timestamp"],
            "price": trade["price"],
            "quantity": qty,
            "side": side,
            "category": category,
            "value_usd": qty * trade["price"],
        }

        self._orders.append(order)
        self._recent.append(order)

        # Actualizar ventana deslizante para burst
        now_ts = trade["timestamp"] / 1000  # a segundos
        self._burst_window.append({"ts": now_ts, "side": side, "category": category})
        # Limpiar entradas viejas
        cutoff = now_ts - BURST_WINDOW
        while self._burst_window and self._burst_window[0]["ts"] < cutoff:
            self._burst_window.popleft()

        return order

    def detect_burst(self, now_ts_s: float | None = None) -> dict:
        """Detecta ≥5 whales en la misma dirección en <60s.

        Limpia entradas viejas antes de evaluar — evita que burst_detected quede
        activo hasta el próximo whale trade si el mercado se tranquiliza.

        Args:
            now_ts_s: timestamp actual en segundos (del exchange). Si None usa time.time().
        """
        now_ts = now_ts_s if now_ts_s is not None else time.time()
        cutoff = now_ts - BURST_WINDOW
        while self._burst_window and self._burst_window[0]["ts"] < cutoff:
            self._burst_window.popleft()

        window = list(self._burst_window)
        whales = [o for o in window if o["category"] == "WHALE"]
        buy_whales = [o for o in whales if o["side"] == "BUY"]
        sell_whales = [o for o in whales if o["side"] == "SELL"]

        if len(buy_whales) >= BURST_MIN_COUNT:
            return {"detected": True, "direction": "BUY"}
        if len(sell_whales) >= BURST_MIN_COUNT:
            return {"detected": True, "direction": "SELL"}
        return {"detected": False, "direction": None}

    def _get_rolling(self, seconds: int, now_ts_s: float | None = None) -> dict:
        """Stats de órdenes en la última ventana de N segundos.

        Args:
            seconds: tamaño de la ventana en segundos.
            now_ts_s: timestamp actual en segundos (del exchange). Si None usa time.time().
        """
        now_ts = now_ts_s if now_ts_s is not None else time.time()
        cutoff = (now_ts - seconds) * 1000  # a ms
        recent = [o for o in self._orders if o["timestamp"] >= cutoff]
        buy_orders = [o for o in recent if o["side"] == "BUY"]
        sell_orders = [o for o in recent if o["side"] == "SELL"]
        return {
            "buy_count": len(buy_orders),
            "sell_count": len(sell_orders),
            "buy_vol": sum(o["quantity"] for o in buy_orders),
            "sell_vol": sum(o["quantity"] for o in sell_orders),
        }

    def get_all_indicators(self, now_ts_s: float | None = None) -> dict:
        orders = list(self._orders)
        whales = [o for o in orders if o["category"] == "WHALE"]
        large = [o for o in orders if o["category"] == "LARGE"]

        whale_buy = [o for o in whales if o["side"] == "BUY"]
        whale_sell = [o for o in whales if o["side"] == "SELL"]
        large_buy = [o for o in large if o["side"] == "BUY"]
        large_sell = [o for o in large if o["side"] == "SELL"]

        whale_buy_vol = sum(o["quantity"] for o in whale_buy)
        whale_sell_vol = sum(o["quantity"] for o in whale_sell)
        whale_ratio = whale_buy_vol / whale_sell_vol if whale_sell_vol > 0 else 0.0

        if whale_buy_vol > whale_sell_vol * 1.2:
            whale_dominance = "BUY"
        elif whale_sell_vol > whale_buy_vol * 1.2:
            whale_dominance = "SELL"
        else:
            whale_dominance = "NEUTRAL"

        burst = self.detect_burst(now_ts_s=now_ts_s)

        return {
            "aggressive_whale_buy_count": len(whale_buy),
            "aggressive_whale_sell_count": len(whale_sell),
            "aggressive_whale_buy_volume": whale_buy_vol,
            "aggressive_whale_sell_volume": whale_sell_vol,
            "aggressive_large_buy_count": len(large_buy),
            "aggressive_large_sell_count": len(large_sell),
            "aggressive_whale_ratio": whale_ratio,
            "aggressive_whale_dominance": whale_dominance,
            "aggressive_burst_detected": burst["detected"],
            "aggressive_burst_direction": burst["direction"],
            "aggressive_recent_list": list(self._recent),
            "aggressive_rolling_5m": self._get_rolling(300, now_ts_s=now_ts_s),
            "aggressive_rolling_15m": self._get_rolling(900, now_ts_s=now_ts_s),
            "aggressive_rolling_1h": self._get_rolling(3600, now_ts_s=now_ts_s),
        }
