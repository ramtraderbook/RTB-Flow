"""AbsorptionDetector — Detecta absorción agresiva (precio no se mueve con delta fuerte)."""
from __future__ import annotations
from collections import deque
from backend.config import TIMEFRAMES


class AbsorptionDetector:
    """Detecta absorción compradora y vendedora."""

    def __init__(self):
        # Buffer del periodo actual: {tf: {buy_vol, sell_vol, open_price, current_price}}
        self._current: dict[str, dict] = {}
        for tf in TIMEFRAMES:
            self._current[tf] = {"buy_vol": 0.0, "sell_vol": 0.0, "open": 0.0, "close": 0.0, "initialized": False}
        # Historial de barras: {tf: deque}
        self._history: dict[str, deque] = {tf: deque(maxlen=50) for tf in TIMEFRAMES}

    def add_trade(self, trade: dict) -> None:
        qty = trade["quantity"]
        price = trade["price"]
        for tf in TIMEFRAMES:
            buf = self._current[tf]
            if not buf["initialized"]:
                buf["open"] = price
                buf["initialized"] = True
            buf["close"] = price
            if not trade["is_buyer_maker"]:
                buf["buy_vol"] += qty
            else:
                buf["sell_vol"] += qty

    def close_period(self, timeframe: str) -> dict:
        buf = self._current[timeframe]
        buy = buf["buy_vol"]
        sell = buf["sell_vol"]
        total = buy + sell
        delta = buy - sell
        open_p = buf["open"]
        close_p = buf["close"]
        price_change = close_p - open_p if open_p > 0 else 0.0
        price_change_pct = price_change / open_p * 100 if open_p > 0 else 0.0

        # Calcular avg_delta de las últimas 20 barras
        hist = list(self._history[timeframe])

        # Guard: con menos de 5 barras el threshold es inestable — deshabilitar absorción
        # para evitar falsos positivos durante el warmup post-reinicio.
        if len(hist) < 5:
            bar = {
                "delta": delta, "buy_vol": buy, "sell_vol": sell, "total_vol": total,
                "price_change_pct": price_change_pct,
                "absorption_buy": False, "absorption_sell": False,
            }
            self._history[timeframe].append(bar)
            self._current[timeframe] = {"buy_vol": 0.0, "sell_vol": 0.0, "open": 0.0, "close": 0.0, "initialized": False}
            return bar

        avg_abs_delta = sum(abs(b["delta"]) for b in hist[-20:]) / max(len(hist[-20:]), 1)
        threshold = max(avg_abs_delta * 1.5, total * 0.1)  # al menos 10% del volumen

        absorption_sell = delta > threshold and price_change_pct <= 0 and total > 0
        absorption_buy = delta < -threshold and price_change_pct >= 0 and total > 0

        bar = {
            "delta": delta,
            "buy_vol": buy,
            "sell_vol": sell,
            "total_vol": total,
            "price_change_pct": price_change_pct,
            "absorption_buy": absorption_buy,
            "absorption_sell": absorption_sell,
        }
        self._history[timeframe].append(bar)

        # Reset
        self._current[timeframe] = {"buy_vol": 0.0, "sell_vol": 0.0, "open": 0.0, "close": 0.0, "initialized": False}
        return bar

    def detect_cluster(self, timeframe: str, lookback: int = 5) -> dict:
        """Detecta ≥2 huellas de absorción en las últimas N barras (señal P1)."""
        hist = list(self._history[timeframe])[-lookback:]
        buy_count = sum(1 for b in hist if b.get("absorption_buy"))
        sell_count = sum(1 for b in hist if b.get("absorption_sell"))

        buy_strength = 0.0
        sell_strength = 0.0
        buy_bars = [b for b in hist if b.get("absorption_buy")]
        sell_bars = [b for b in hist if b.get("absorption_sell")]
        if buy_bars:
            buy_strength = sum(abs(b["delta"]) for b in buy_bars) / len(buy_bars)
        if sell_bars:
            sell_strength = sum(abs(b["delta"]) for b in sell_bars) / len(sell_bars)

        return {
            "buy_cluster": buy_count >= 2,
            "sell_cluster": sell_count >= 2,
            "buy_count": buy_count,
            "sell_count": sell_count,
            "buy_strength": buy_strength,
            "sell_strength": sell_strength,
        }

    def get_current_absorption(self, timeframe: str) -> dict:
        """Absorción de la barra en curso (sin cerrar).

        Requiere al menos 5 barras en historial para que el threshold sea confiable
        (mismo criterio que close_period). Si no hay historial suficiente, devuelve {}.
        """
        hist = list(self._history[timeframe])
        if len(hist) < 5:
            return {}

        buf = self._current[timeframe]
        if not buf["initialized"] or (buf["buy_vol"] + buf["sell_vol"]) == 0:
            return {}

        buy = buf["buy_vol"]
        sell = buf["sell_vol"]
        total = buy + sell
        delta = buy - sell
        open_p = buf["open"]
        close_p = buf["close"]
        price_change_pct = (close_p - open_p) / open_p * 100 if open_p > 0 else 0.0

        avg_abs_delta = sum(abs(b["delta"]) for b in hist[-20:]) / max(len(hist[-20:]), 1)
        threshold = max(avg_abs_delta * 1.5, total * 0.1)

        return {
            f"absorption_buy_live_{timeframe}": delta < -threshold and price_change_pct >= 0,
            f"absorption_sell_live_{timeframe}": delta > threshold and price_change_pct <= 0,
        }

    def get_all_indicators(self, timeframe: str) -> dict:
        hist = list(self._history[timeframe])
        last = hist[-1] if hist else {}
        cluster = self.detect_cluster(timeframe)
        any_active = cluster["buy_cluster"] or cluster["sell_cluster"]
        return {
            f"absorption_buy_{timeframe}": last.get("absorption_buy", False),
            f"absorption_sell_{timeframe}": last.get("absorption_sell", False),
            f"absorption_buy_cluster_{timeframe}": cluster["buy_cluster"],
            f"absorption_sell_cluster_{timeframe}": cluster["sell_cluster"],
            f"absorption_buy_count_{timeframe}": cluster["buy_count"],
            f"absorption_sell_count_{timeframe}": cluster["sell_count"],
            f"absorption_buy_strength_{timeframe}": cluster["buy_strength"],
            f"absorption_sell_strength_{timeframe}": cluster["sell_strength"],
            f"absorption_active_{timeframe}": any_active,
        }
