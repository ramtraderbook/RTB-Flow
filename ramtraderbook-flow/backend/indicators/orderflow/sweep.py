"""SweepDetector — Detecta sweeps (barridas agresivas del orderbook)."""
from __future__ import annotations
from collections import deque
import time

SWEEP_WINDOW_MS = 100  # ms
SWEEP_MIN_LEVELS = 3
SWEEP_MIN_VOLUME = 0.05  # BTC


class SweepDetector:
    """Detecta sweeps agrupando trades agresivos en ventana <100ms
    que avanzan progresivamente en precio."""

    def __init__(self):
        self._buffer: deque = deque()  # últimos 500ms de trades
        self._recent_sweeps: deque = deque(maxlen=20)
        self._sweep_window_5m: deque = deque()  # últimos 5min para conteo
        self._last_sweep: dict | None = None
        self._last_sweep_ts: float = 0.0

    def add_trade(self, trade: dict) -> dict | None:
        """Detecta sweep en tiempo real."""
        ts_ms = trade["timestamp"]
        self._buffer.append({
            "ts": ts_ms,
            "price": trade["price"],
            "qty": trade["quantity"],
            "side": "BUY" if not trade["is_buyer_maker"] else "SELL",
        })

        # Limpiar trades > 500ms
        cutoff = ts_ms - 500
        while self._buffer and self._buffer[0]["ts"] < cutoff:
            self._buffer.popleft()

        # Limpiar sweep_window_5m
        cutoff_5m = ts_ms - 300_000  # 5 minutos en ms
        while self._sweep_window_5m and self._sweep_window_5m[0]["ts"] < cutoff_5m:
            self._sweep_window_5m.popleft()

        # Intentar detectar sweep en ventana de 100ms
        window_cutoff = ts_ms - SWEEP_WINDOW_MS
        window = [t for t in self._buffer if t["ts"] >= window_cutoff]

        sweep = self._analyze_window(window, ts_ms)
        if sweep:
            # Evitar registrar el mismo sweep múltiples veces (debounce 1s)
            if ts_ms - self._last_sweep_ts > 1000:
                self._recent_sweeps.append(sweep)
                self._sweep_window_5m.append({"ts": ts_ms, "direction": sweep["direction"]})
                self._last_sweep = sweep
                self._last_sweep_ts = ts_ms
            return sweep
        return None

    def _analyze_window(self, window: list, ts_ms: float) -> dict | None:
        if not window:
            return None

        # Separar por side
        buy_trades = [t for t in window if t["side"] == "BUY"]
        sell_trades = [t for t in window if t["side"] == "SELL"]

        for trades, direction in [(buy_trades, "BUY"), (sell_trades, "SELL")]:
            if not trades:
                continue
            total_vol = sum(t["qty"] for t in trades)
            if total_vol < SWEEP_MIN_VOLUME:
                continue
            prices = [t["price"] for t in trades]
            unique_prices = sorted(set(prices))
            if len(unique_prices) < SWEEP_MIN_LEVELS:
                continue

            # Verificar progresión: para BUY, precios deben estar subiendo
            if direction == "BUY" and not all(unique_prices[i] <= unique_prices[i+1] for i in range(len(unique_prices)-1)):
                continue
            if direction == "SELL" and not all(unique_prices[i] >= unique_prices[i+1] for i in range(len(unique_prices)-1)):
                continue

            price_range = max(prices) - min(prices)
            return {
                "timestamp": ts_ms,
                "direction": direction,
                "volume_total": total_vol,
                "price_range": price_range,
                "levels": len(unique_prices),
            }

        return None

    def get_dominant_5m(self) -> str:
        window = list(self._sweep_window_5m)
        buy_count = sum(1 for s in window if s["direction"] == "BUY")
        sell_count = sum(1 for s in window if s["direction"] == "SELL")
        if buy_count > sell_count * 1.5:
            return "BUY"
        elif sell_count > buy_count * 1.5:
            return "SELL"
        return "BALANCED"

    def get_all_indicators(self, now_ts_ms: float | None = None) -> dict:
        now_ms = now_ts_ms if now_ts_ms is not None else time.time() * 1000
        last_sweep = self._last_sweep
        sweep_active = last_sweep is not None and (now_ms - self._last_sweep_ts) < 30_000

        return {
            "sweep_detected": sweep_active,
            "sweep_direction": last_sweep["direction"] if sweep_active else None,
            "sweep_volume": last_sweep["volume_total"] if sweep_active else 0.0,
            "sweep_price_range": last_sweep["price_range"] if sweep_active else 0.0,
            "sweep_levels": last_sweep["levels"] if sweep_active else 0,
            "sweep_recent_list": list(self._recent_sweeps),
            "sweep_count_5m": len(self._sweep_window_5m),
            "sweep_dominant_5m": self.get_dominant_5m(),
        }
