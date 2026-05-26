"""Calculador de OHLCV por timeframe."""

from __future__ import annotations

from collections import deque

from backend_nautilus.indicators.base_accumulator_actor import TIMEFRAMES


class _Bar:
    """Barra OHLCV en curso."""

    __slots__ = ("open", "high", "low", "close", "volume", "trade_count", "period_start_ms")

    def __init__(self, price: float, qty: float, period_start_ms: int) -> None:
        self.open = price
        self.high = price
        self.low = price
        self.close = price
        self.volume = qty
        self.trade_count = 1
        self.period_start_ms = period_start_ms

    def update(self, price: float, qty: float) -> None:
        if price > self.high:
            self.high = price
        if price < self.low:
            self.low = price
        self.close = price
        self.volume += qty
        self.trade_count += 1

    def to_dict(self) -> dict:
        return {
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "close": self.close,
            "volume": self.volume,
            "trade_count": self.trade_count,
            "period_start_ms": self.period_start_ms,
        }


def _period_start_ms(ts_ms: int, duration_s: int) -> int:
    return (ts_ms // 1000 // duration_s) * duration_s * 1000


class OHLCVCalculator:
    """Calcula barras OHLCV para cada timeframe configurado."""

    def __init__(self) -> None:
        self._bars: dict[str, _Bar | None] = {tf: None for tf in TIMEFRAMES}
        self._history: dict[str, deque[dict]] = {tf: deque(maxlen=100) for tf in TIMEFRAMES}

    def update(self, trade: dict) -> dict[str, dict]:
        """Actualiza con un trade. Retorna dict {tf: indicadores_actualizados}."""
        ts_ms = trade["timestamp"]
        price = trade["price"]
        qty = trade["quantity"]
        result: dict[str, dict] = {}

        for tf, duration in TIMEFRAMES.items():
            ps = _period_start_ms(ts_ms, duration)
            bar = self._bars[tf]

            if bar is None:
                self._bars[tf] = _Bar(price, qty, ps)
            elif ps > bar.period_start_ms:
                # Cierre de barra
                self._history[tf].append(bar.to_dict())
                self._bars[tf] = _Bar(price, qty, ps)
            else:
                bar.update(price, qty)

            current = self._bars[tf]
            result[tf] = {
                f"ohlcv_{tf}_open": current.open,
                f"ohlcv_{tf}_high": current.high,
                f"ohlcv_{tf}_low": current.low,
                f"ohlcv_{tf}_close": current.close,
                f"ohlcv_{tf}_volume": round(current.volume, 4),
                f"ohlcv_{tf}_current": current.to_dict(),
            }

        return result

    def get_history(self, tf: str) -> list[dict]:
        """Retorna historial de barras cerradas para un timeframe."""
        return list(self._history.get(tf, []))

    def on_period_close(self, tf: str) -> dict | None:
        """Retorna la última barra cerrada para un timeframe."""
        hist = self._history.get(tf)
        return hist[-1] if hist else None
