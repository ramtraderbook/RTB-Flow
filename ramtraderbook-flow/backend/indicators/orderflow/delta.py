"""Delta Calculator — Buy Volume - Sell Volume por timeframe."""
from __future__ import annotations
from collections import deque
from backend.config import TIMEFRAMES


class DeltaCalculator:
    """Calcula Delta, Delta Acumulado y Delta Acumulado 24 barras."""

    def __init__(self):
        # Buffer del periodo actual: {tf: {buy_vol, sell_vol}}
        self._current: dict[str, dict] = {tf: {"buy_vol": 0.0, "sell_vol": 0.0} for tf in TIMEFRAMES}
        # Historial de barras cerradas: {tf: deque de dicts}
        self._history: dict[str, deque] = {tf: deque(maxlen=50) for tf in TIMEFRAMES}
        # Delta acumulado de sesión
        self._session_delta: float = 0.0

    def add_trade(self, trade: dict) -> None:
        """Acumula trade en el buffer de todos los timeframes."""
        qty = trade["quantity"]
        # is_buyer_maker=True → venta agresiva (maker es comprador, agressor es vendedor)
        # is_buyer_maker=False → compra agresiva
        if not trade["is_buyer_maker"]:
            for tf in TIMEFRAMES:
                self._current[tf]["buy_vol"] += qty
        else:
            for tf in TIMEFRAMES:
                self._current[tf]["sell_vol"] += qty

    def get_current(self, timeframe: str) -> dict:
        """Delta parcial del periodo en curso."""
        buf = self._current[timeframe]
        buy = buf["buy_vol"]
        sell = buf["sell_vol"]
        total = buy + sell
        delta = buy - sell
        return {
            "delta": delta,
            "buy_volume": buy,
            "sell_volume": sell,
            "total_volume": total,
        }

    def close_period(self, timeframe: str, period_start: float) -> dict:
        """Cierra el periodo, guarda en historial, limpia buffer."""
        buf = self._current[timeframe]
        buy = buf["buy_vol"]
        sell = buf["sell_vol"]
        total = buy + sell
        delta = buy - sell

        bar = {
            "timestamp": period_start,
            "delta": delta,
            "buy_volume": buy,
            "sell_volume": sell,
            "total_volume": total,
        }
        self._history[timeframe].append(bar)

        # Actualizar delta de sesión
        self._session_delta += delta

        # Resetear buffer
        self._current[timeframe] = {"buy_vol": 0.0, "sell_vol": 0.0}

        return bar

    def get_accum_24bars(self, timeframe: str) -> tuple[float, int]:
        """Suma de deltas de las últimas 24 barras. Retorna (sum, n_bars)."""
        bars = list(self._history[timeframe])[-24:]
        n = len(bars)
        total = sum(b["delta"] for b in bars)
        return total, n

    def get_volume_total_24bars(self, timeframe: str) -> float:
        """Suma del volumen total (buy+sell) de las últimas 24 barras."""
        bars = list(self._history[timeframe])[-24:]
        return sum(b["total_volume"] for b in bars)

    def get_history(self, timeframe: str) -> list:
        return list(self._history[timeframe])

    def reset_daily(self) -> None:
        self._session_delta = 0.0

    def get_all_indicators(self, timeframe: str) -> dict:
        """Todos los indicadores delta para un timeframe dado."""
        hist = list(self._history[timeframe])
        last = hist[-1] if hist else None
        current = self.get_current(timeframe)
        accum, n_bars = self.get_accum_24bars(timeframe)

        buy = last["buy_volume"] if last else 0.0
        sell = last["sell_volume"] if last else 0.0
        total = last["total_volume"] if last else 0.0
        delta = last["delta"] if last else 0.0

        ratio = buy / sell if sell > 0 else 0.0
        strength = abs(delta) / total * 100 if total > 0 else 0.0
        neutral_threshold = total * 0.05
        if abs(delta) < neutral_threshold:
            dominance = "NEUTRAL"
        elif delta > 0:
            dominance = "BUYERS"
        else:
            dominance = "SELLERS"

        vol_total_24bars = self.get_volume_total_24bars(timeframe)
        delta_ratio_24bars = (
            accum / vol_total_24bars if vol_total_24bars > 0 else 0.0
        )

        return {
            f"delta_{timeframe}": delta,
            f"delta_current_{timeframe}": current["delta"],
            f"delta_buy_volume_{timeframe}": buy,
            f"delta_sell_volume_{timeframe}": sell,
            f"delta_ratio_{timeframe}": ratio,
            f"delta_dominance_{timeframe}": dominance,
            f"delta_strength_{timeframe}": strength,
            f"delta_history_{timeframe}": hist[-50:],
            f"delta_accum_24bars_{timeframe}": accum,
            f"delta_accum_24bars_{timeframe}_n": n_bars,
            f"delta_ratio_24bars_{timeframe}": delta_ratio_24bars,
        }
