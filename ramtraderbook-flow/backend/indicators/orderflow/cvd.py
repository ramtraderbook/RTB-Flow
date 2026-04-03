"""CVD Calculator — Cumulative Volume Delta + divergencia vs precio."""
from __future__ import annotations
from collections import deque
from backend.config import TIMEFRAMES


class CVDCalculator:
    """CVD por timeframe + detección de divergencia CVD vs Precio."""

    def __init__(self):
        # CVD running por timeframe (acumula continuamente)
        self._cvd: dict[str, float] = {tf: 0.0 for tf in TIMEFRAMES}
        # CVD al cierre de cada barra: {tf: deque de {timestamp, cvd_value, price}}
        self._history: dict[str, deque] = {tf: deque(maxlen=50) for tf in TIMEFRAMES}
        self._current_price: float = 0.0

    def add_trade(self, trade: dict) -> None:
        qty = trade["quantity"]
        delta = qty if not trade["is_buyer_maker"] else -qty
        self._current_price = trade["price"]
        for tf in TIMEFRAMES:
            self._cvd[tf] += delta

    def close_period(self, timeframe: str, period_start: float) -> None:
        self._history[timeframe].append({
            "timestamp": period_start,
            "cvd_value": self._cvd[timeframe],
            "price": self._current_price,
        })

    def check_divergence(self, timeframe: str) -> dict:
        """Detecta divergencia CVD vs precio en las últimas 10 barras.

        Requiere al menos 10 barras para evitar señales falsas durante el
        warmup post-reinicio o post-reset diario.
        """
        bars = list(self._history[timeframe])
        if len(bars) < 10:
            return {"divergence": None, "bars_ago": 0, "strength": None}

        last_10 = bars[-10:]
        prices = [b["price"] for b in last_10]
        cvds = [b["cvd_value"] for b in last_10]

        # Buscar 2 mínimos locales
        min_indices = [i for i in range(1, len(prices)-1)
                       if prices[i] < prices[i-1] and prices[i] < prices[i+1]]
        # Buscar 2 máximos locales
        max_indices = [i for i in range(1, len(prices)-1)
                       if prices[i] > prices[i-1] and prices[i] > prices[i+1]]

        divergence = None
        bars_ago = 0

        # Divergencia alcista: precio LL pero CVD HL
        if len(min_indices) >= 2:
            i1, i2 = min_indices[-2], min_indices[-1]
            if prices[i2] < prices[i1] and cvds[i2] > cvds[i1]:
                divergence = "BULLISH"
                bars_ago = len(last_10) - 1 - i2

        # Divergencia bajista: precio HH pero CVD LH
        if len(max_indices) >= 2 and divergence is None:
            i1, i2 = max_indices[-2], max_indices[-1]
            if prices[i2] > prices[i1] and cvds[i2] < cvds[i1]:
                divergence = "BEARISH"
                bars_ago = len(last_10) - 1 - i2

        strength = None
        if divergence:
            strength = "STRONG" if bars_ago <= 2 else "WEAK"

        return {"divergence": divergence, "bars_ago": bars_ago, "strength": strength}

    def get_direction(self, timeframe: str) -> str:
        bars = list(self._history[timeframe])[-3:]
        if len(bars) < 2:
            return "FLAT"
        if bars[-1]["cvd_value"] > bars[0]["cvd_value"] * 1.001:
            return "RISING"
        elif bars[-1]["cvd_value"] < bars[0]["cvd_value"] * 0.999:
            return "FALLING"
        return "FLAT"

    def reset_daily(self) -> None:
        for tf in TIMEFRAMES:
            self._cvd[tf] = 0.0

    def get_all_indicators(self, timeframe: str) -> dict:
        hist = list(self._history[timeframe])
        div = self.check_divergence(timeframe)
        change = 0.0
        if len(hist) >= 2:
            change = hist[-1]["cvd_value"] - hist[-2]["cvd_value"]
        return {
            f"cvd_{timeframe}": self._cvd[timeframe],
            f"cvd_change_{timeframe}": change,
            f"cvd_direction_{timeframe}": self.get_direction(timeframe),
            f"cvd_divergence_{timeframe}": div["divergence"],
            f"cvd_divergence_{timeframe}_bars_ago": div["bars_ago"],
            f"cvd_divergence_{timeframe}_strength": div["strength"],
            f"cvd_history_{timeframe}": hist[-50:],
        }
