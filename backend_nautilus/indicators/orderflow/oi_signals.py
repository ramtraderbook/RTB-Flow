"""OISignalDetector — OI Squeeze + Alineación triple OI+Delta+Precio."""
from __future__ import annotations
from collections import deque
from backend_nautilus.indicators.base_accumulator_actor import TIMEFRAMES


class OISignalDetector:
    """Señales derivadas de Open Interest combinado con Delta y Precio."""

    def __init__(self):
        # Historial de OI y precio por barras cerradas: {tf: deque}
        self._oi_history: dict[str, deque] = {tf: deque(maxlen=20) for tf in TIMEFRAMES}
        self._squeeze_bars: dict[str, int] = {tf: 0 for tf in TIMEFRAMES}

    def on_period_close(self, timeframe: str, data: dict, delta_value: float, price_open: float, price_close: float) -> dict:
        """
        Evalúa señales OI al cierre de cada periodo.
        data contiene oi y los campos del aggregator. oi_change se calcula localmente.
        """
        oi = data.get("oi", 0.0)
        bar_delta = data.get("delta", delta_value)

        price_range = abs(price_close - price_open) if price_open > 0 else 0.0

        # Calcular oi_change localmente desde el historial
        hist = self._oi_history[timeframe]
        oi_change = 0.0
        if hist and hist[-1].get("oi", 0) > 0:
            oi_change = oi - hist[-1]["oi"]

        # Guardar en historial
        self._oi_history[timeframe].append({
            "oi": oi,
            "oi_change": oi_change,
            "delta": bar_delta,
            "price_open": price_open,
            "price_close": price_close,
            "price_range": price_range,
        })

        squeeze = self._detect_squeeze(timeframe)
        alignment = self._detect_alignment(timeframe, oi_change, bar_delta, price_open, price_close)
        position = self._detect_position_flow(timeframe, oi_change, bar_delta)

        return {**squeeze, **alignment, **position}

    def _detect_squeeze(self, timeframe: str) -> dict:
        """OI cayendo + precio en rango estrecho ≥3 velas consecutivas.

        Retorna None (no data) si el historial no tiene datos OI reales,
        permitiendo que backtest_mode trate la condición como neutral.

        NOTA: oi_squeeze_5m es poco confiable para scalping. El OI se pollea
        cada 60s vía REST — en barras de 5m es común que oi_change=0 entre dos
        cierres consecutivos si no hubo poll entre ellos. Para estrategias que
        usen OI Squeeze como señal, referenciar oi_squeeze_1h o oi_squeeze_4h
        como filtro de contexto, no como trigger de entrada.
        """
        hist = list(self._oi_history[timeframe])
        # Guard: 10 barras mínimas para que avg_range sea estadísticamente confiable
        if len(hist) < 10:
            return {f"oi_squeeze_{timeframe}": None, f"oi_squeeze_{timeframe}_bars": 0}

        # Sin datos OI reales → no podemos detectar squeeze, retornar None
        # (permite que _backtest_mode lo trate como condición neutral)
        all_oi_zero = all(b.get("oi", 0) == 0 for b in hist)
        if all_oi_zero:
            return {f"oi_squeeze_{timeframe}": None, f"oi_squeeze_{timeframe}_bars": 0}

        # Calcular rango promedio
        ranges = [b["price_range"] for b in hist if b["price_range"] > 0]
        avg_range = sum(ranges) / len(ranges) if ranges else 1.0

        # Contar consecutivos al final
        streak = 0
        for bar in reversed(hist):
            oi_falling = bar["oi_change"] < 0
            narrow_range = bar["price_range"] < avg_range * 0.5
            if oi_falling and narrow_range:
                streak += 1
            else:
                break

        detected = streak >= 3
        return {
            f"oi_squeeze_{timeframe}": detected,
            f"oi_squeeze_{timeframe}_bars": streak,
        }

    def _detect_alignment(self, timeframe: str, oi_change: float, delta: float, price_open: float, price_close: float) -> dict:
        oi_rising = oi_change > 0
        oi_falling = oi_change < 0
        delta_positive = delta > 0
        delta_negative = delta < 0
        price_rising = price_close > price_open if price_open > 0 else False
        price_falling = price_close < price_open if price_open > 0 else False

        alignment = None
        components = {
            "oi_rising": oi_rising,
            "delta_direction": "POSITIVE" if delta_positive else ("NEGATIVE" if delta_negative else "FLAT"),
            "price_direction": "UP" if price_rising else ("DOWN" if price_falling else "FLAT"),
        }

        if oi_rising and delta_positive and price_rising:
            alignment = "BULLISH"
        elif oi_rising and delta_negative and price_falling:
            alignment = "BEARISH"

        strength = "STRONG" if alignment else "MODERATE"

        return {
            f"oi_alignment_{timeframe}": alignment,
            f"oi_alignment_{timeframe}_components": components,
            f"oi_alignment_strength_{timeframe}": strength if alignment else None,
        }

    def _detect_position_flow(self, timeframe: str, oi_change: float, delta: float) -> dict:
        """Determina qué tipo de posiciones están fluyendo."""
        oi_up = oi_change > 0
        oi_down = oi_change < 0
        delta_pos = delta > 0
        delta_neg = delta < 0

        # OI sube + delta positivo = nuevos longs
        # OI sube + delta negativo = nuevos shorts
        # OI baja + delta positivo = shorts cerrando (short squeeze)
        # OI baja + delta negativo = longs cerrando (long squeeze)
        return {
            f"oi_longs_entering_{timeframe}": oi_up and delta_pos,
            f"oi_shorts_entering_{timeframe}": oi_up and delta_neg,
            f"oi_longs_exiting_{timeframe}": oi_down and delta_neg,
            f"oi_shorts_exiting_{timeframe}": oi_down and delta_pos,
        }

    def get_all_indicators(self, timeframe: str) -> dict:
        """Último estado de señales OI para el timeframe."""
        hist = list(self._oi_history[timeframe])
        if not hist:
            return {}
        last = hist[-1]
        squeeze = self._detect_squeeze(timeframe)
        alignment = self._detect_alignment(
            timeframe,
            last["oi_change"],
            last["delta"],
            last.get("price_open", 0),
            last.get("price_close", 0),
        )
        position = self._detect_position_flow(timeframe, last["oi_change"], last["delta"])
        return {**squeeze, **alignment, **position}
