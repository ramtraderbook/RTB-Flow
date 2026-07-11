"""Delta Calculator — Buy Volume - Sell Volume por timeframe.

Ventana de acumulación por TF (DELTA_ACCUM_BARS_BY_TF):
  5m  → 96 barras ≈ 8h  (sesión completa Asia+Europa o Europa+NY)
  15m → 64 barras ≈ 16h (día completo con estructura de sesiones)
  1h  → 24 barras ≈ 1d  (día operativo completo)
  4h  → 42 barras ≈ 7d  (semana de swings — contexto IA)
  1D  → 30 barras ≈ 1m  (mes completo — ciclo macro IA)
"""
from __future__ import annotations
from collections import deque

# Local constants (drop backend.config dependency for Nautilus isolation)
TIMEFRAMES: dict[str, int] = {
    "5m":  300,
    "15m": 900,
    "1h":  3600,
    "4h":  14400,
    "1D":  86400,
}
DELTA_ACCUM_BARS_BY_TF: dict[str, int] = {
    "5m":  96,
    "15m": 64,
    "1h":  24,
    "4h":  42,
    "1D":  30,
}
DELTA_ACCUM_LABEL_BY_TF: dict[str, str] = {
    "5m":  "8h",
    "15m": "16h",
    "1h":  "1d",
    "4h":  "7d",
    "1D":  "1m",
}

# maxlen del historial: ventana máxima + margen para no perder datos
_HISTORY_MAXLEN: dict[str, int] = {
    tf: bars + 10 for tf, bars in DELTA_ACCUM_BARS_BY_TF.items()
}


class DeltaCalculator:
    """Calcula Delta, Delta Acumulado y Delta Acumulado por ventana variable por TF."""

    def __init__(self):
        # Buffer del periodo actual: {tf: {buy_vol, sell_vol}}
        self._current: dict[str, dict] = {tf: {"buy_vol": 0.0, "sell_vol": 0.0} for tf in TIMEFRAMES}
        # Historial de barras cerradas: {tf: deque con maxlen dinámico por TF}
        self._history: dict[str, deque] = {
            tf: deque(maxlen=_HISTORY_MAXLEN[tf]) for tf in TIMEFRAMES
        }
        # Delta acumulado de sesión
        self._session_delta: float = 0.0

    def add_trade(self, trade: dict) -> None:
        """Acumula trade en el buffer de todos los timeframes."""
        qty = trade["quantity"]
        # is_buyer_maker=True → venta agresiva (maker es comprador, agresor es vendedor)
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

    def get_accum_nbars(self, timeframe: str) -> tuple[float, int]:
        """Suma de deltas de las últimas N barras según la ventana del TF.

        Retorna (sum, n_bars_reales).
        N viene de DELTA_ACCUM_BARS_BY_TF[timeframe].
        """
        n_bars = DELTA_ACCUM_BARS_BY_TF[timeframe]
        bars = list(self._history[timeframe])[-n_bars:]
        n = len(bars)
        total = sum(b["delta"] for b in bars)
        return total, n

    def get_volume_total_nbars(self, timeframe: str) -> float:
        """Suma del volumen total (buy+sell) de las últimas N barras del TF."""
        n_bars = DELTA_ACCUM_BARS_BY_TF[timeframe]
        bars = list(self._history[timeframe])[-n_bars:]
        return sum(b["total_volume"] for b in bars)

    def seed_from_klines(self, timeframe: str, klines: list[dict]) -> None:
        """Pre-carga el historial desde klines REST de Binance al arrancar.

        Klines format (campos esperados):
            - "taker_buy_base_vol": volumen comprador (taker buy, base asset BTC)
            - "volume": volumen total de la barra
        Si no vienen, se guarda delta=0 para mantener el conteo de barras.

        Esto permite que delta_accum_nbars_{tf} tenga datos estadísticos desde
        el arranque sin esperar horas a que se llenen las ventanas.
        """
        for k in klines:
            try:
                vol_total = float(k.get("volume", 0.0))
                buy_vol = float(k.get("taker_buy_base_vol", 0.0))
                sell_vol = max(0.0, vol_total - buy_vol)
                delta = buy_vol - sell_vol
                bar = {
                    "timestamp": float(k.get("timestamp", 0.0)),
                    "delta": delta,
                    "buy_volume": buy_vol,
                    "sell_volume": sell_vol,
                    "total_volume": vol_total,
                }
                self._history[timeframe].append(bar)
            except (ValueError, TypeError):
                continue

    def get_history(self, timeframe: str) -> list:
        return list(self._history[timeframe])

    def _compute_accum_zscore(self, hist: list[dict], window_bars: int) -> float | None:
        """PASS 2: regime-independent z-score of the trailing accum-delta window.

        The raw `delta_accum_{tf}` (a.k.a. `delta_accum_24bars_{tf}` legacy
        key) is an absolute sum — it can't tell "unusually strong buying
        pressure for THIS regime" from "just a normal accumulation reading in
        a high-volatility regime". This companion z-scores the current
        trailing `window_bars`-sum against the population of trailing sums
        observed at each PAST bar close within the retained history (bounded
        by `_HISTORY_MAXLEN[tf]` = window_bars + 10, so the population is
        capped at ~11 samples — small by design, O(len(hist)) per call, never
        unbounded).

        Uses prefix sums so building the whole trailing-sum series is O(n)
        instead of O(n * window_bars).

        Returns None when:
        - there isn't yet one full `window_bars` window (n < window_bars), or
        - fewer than 2 trailing-sum samples exist (can't estimate variance), or
        - the population std is 0 (degenerate/constant regime — division
          would fabricate an infinite/undefined z-score).
        """
        n = len(hist)
        if n < window_bars:
            return None

        prefix = [0.0]
        for b in hist:
            prefix.append(prefix[-1] + b["delta"])

        series = [
            prefix[i + 1] - prefix[i + 1 - window_bars]
            for i in range(window_bars - 1, n)
        ]
        if len(series) < 2:
            return None

        mean = sum(series) / len(series)
        variance = sum((x - mean) ** 2 for x in series) / len(series)
        std = variance ** 0.5
        if std == 0:
            return None

        return (series[-1] - mean) / std

    def reset_daily(self) -> None:
        self._session_delta = 0.0

    def get_all_indicators(self, timeframe: str) -> dict:
        """Todos los indicadores delta para un timeframe dado.

        Optimización: convierte el deque a lista UNA sola vez y reutiliza
        para todos los cálculos internos (sin re-conversiones redundantes).

        delta_ratio_{tf}: fracción compradora buy / (buy + sell).
        """
        hist = list(self._history[timeframe])
        last = hist[-1] if hist else None
        current = self.get_current(timeframe)
        window_bars = DELTA_ACCUM_BARS_BY_TF[timeframe]
        window_label = DELTA_ACCUM_LABEL_BY_TF[timeframe]
        bars = hist[-window_bars:]
        n_bars = len(bars)
        accum = sum(b["delta"] for b in bars)

        buy = last["buy_volume"] if last else 0.0
        sell = last["sell_volume"] if last else 0.0
        total = last["total_volume"] if last else 0.0
        delta = last["delta"] if last else 0.0

        ratio = buy / total if total > 0 else 0.0
        strength = abs(delta) / total * 100 if total > 0 else 0.0
        neutral_threshold = total * 0.05
        if total == 0:
            # Empty bar (no trades): NEUTRAL, not SELLERS. `abs(0) < 0` is False
            # so this guard must be explicit — otherwise delta==0 falls through
            # to the SELLERS branch (delta > 0 is also False).
            dominance = "NEUTRAL"
        elif abs(delta) < neutral_threshold:
            dominance = "NEUTRAL"
        elif delta > 0:
            dominance = "BUYERS"
        else:
            dominance = "SELLERS"

        vol_total_nbars = sum(b["total_volume"] for b in bars)
        delta_ratio_nbars = accum / vol_total_nbars if vol_total_nbars > 0 else 0.0

        accum_zscore = self._compute_accum_zscore(hist, window_bars)

        return {
            f"delta_{timeframe}": delta,
            f"delta_current_{timeframe}": current["delta"],
            f"delta_buy_volume_{timeframe}": buy,
            f"delta_sell_volume_{timeframe}": sell,
            f"delta_ratio_{timeframe}": ratio,
            f"delta_dominance_{timeframe}": dominance,
            f"delta_strength_{timeframe}": strength,
            f"delta_history_{timeframe}": hist,
            f"delta_accum_24bars_{timeframe}": accum,          # nombre legacy mantenido por compatibilidad
            f"delta_accum_24bars_{timeframe}_n": n_bars,        # barras reales en el historial
            f"delta_ratio_24bars_{timeframe}": delta_ratio_nbars,
            f"delta_accum_window_{timeframe}": window_bars,     # nuevo: ventana configurada
            f"delta_accum_horizon_{timeframe}": window_label,   # nuevo: label legible ("8h", "16h", etc.)
            f"delta_accum_zscore_{timeframe}": accum_zscore,    # PASS 2: regime-independent z-score, None if insufficient history/std==0
        }
