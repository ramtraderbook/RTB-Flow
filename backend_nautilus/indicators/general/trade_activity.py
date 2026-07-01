"""TradeActivityAnalyzer: análisis de actividad de trades por timeframe.

Indicadores registrados por timeframe (5m, 15m, 1h, 4h, 1D):
- trades_{tf}                    → int: número de trades de la última barra cerrada
- trades_{tf}_avg                → float: promedio rolling del lookback
- trades_{tf}_zscore             → float: z-score del trade count actual vs promedio
- trades_{tf}_percentile         → int: percentil del trade count actual (0-100)
- trades_{tf}_unusual            → bool: True si trades puntual fuera de lo normal (z > 2 OR p99)
- trades_{tf}_increasing         → str: "SURGE" | "RISING" | "NORMAL" | "DECLINING" | "DRY"
- trades_{tf}_regime             → str: "FRENZY" | "ACTIVE" | "NORMAL" | "QUIET" | "DEAD"
- trades_{tf}_vol_divergence     → str: "WHALE" | "RETAIL" | "NEUTRAL"
  (WHALE = volume up but trades normal/low = big players;
   RETAIL = trades up but volume normal/low = retail frenzy/noise)

El divergence requiere que el coordinator pase el volume_percentile
desde VolumeAnalyzer — se calcula en update_bar() cuando está disponible.
"""

from __future__ import annotations

import math
from collections import deque
from typing import Any

# Local TIMEFRAMES (drop backend.config dependency for Nautilus isolation)
TIMEFRAMES: dict[str, int] = {
    "5m":  300,
    "15m": 900,
    "1h":  3600,
    "4h":  14400,
    "1D":  86400,
}

# ── Lookback por TF ──────────────────────────────────────────────────────────
# Mismos horizontes que VolumeAnalyzer para consistencia.
LOOKBACK: dict[str, int] = {
    "5m":  864,   # 864 × 5min  = 3 días
    "15m": 1440,  # 1440 × 15min = 15 días
    "1h":  360,   # 360 × 1h   = 15 días
    "4h":  180,   # 180 × 4h   = 30 días
    "1D":  90,    # 90 días (3 meses)
}

# ── Etiqueta legible del lookback (para frontend) ───────────────────────────
LOOKBACK_LABEL: dict[str, str] = {
    "5m":  "3d",
    "15m": "15d",
    "1h":  "15d",
    "4h":  "30d",
    "1D":  "90d",
}

# ── maxlen del deque: lookback + margen ──────────────────────────────────────
MAXLEN: dict[str, int] = {tf: lb + 48 for tf, lb in LOOKBACK.items()}

# ── Mínimo de entradas para publicar indicadores estadísticos ────────────────
MIN_STATS: dict[str, int] = {
    "5m":  432,   # 1.5 días
    "15m": 672,   # 7 días
    "1h":  168,   # 7 días
    "4h":  84,    # 14 días
    "1D":  30,    # 30 días
}


# ── Helpers estadísticos ────────────────────────────────────────────────────────

def _mean(values: list[float]) -> float:
    """Promedio simple. 0.0 si lista vacía."""
    if not values:
        return 0.0
    return sum(values) / len(values)


def _stddev(values: list[float]) -> float:
    """Desviación estándar muestral (n-1). 0.0 si n < 2."""
    n = len(values)
    if n < 2:
        return 0.0
    m = _mean(values)
    return math.sqrt(sum((v - m) ** 2 for v in values) / (n - 1))


def _percentile(values: list[float], p: float) -> float | None:
    """Percentil usando interpolación linear (método numpy default).

    Retorna None si la lista está vacía.
    """
    if not values:
        return None
    sorted_vals = sorted(values)
    n = len(sorted_vals)
    if n == 1:
        return sorted_vals[0]
    # Índice fraccional
    idx = (p / 100.0) * (n - 1)
    lower = int(idx)
    upper = lower + 1
    if upper >= n:
        return sorted_vals[-1]
    frac = idx - lower
    return sorted_vals[lower] + frac * (sorted_vals[upper] - sorted_vals[lower])


def _zscore(current: float, mean: float, std: float) -> float | None:
    """Z-score. None si stddev es 0 o no hay datos."""
    if std <= 0 or mean == 0:
        return None
    return (current - mean) / std


# ── _TradeBuffer ────────────────────────────────────────────────────────────────

class _TradeBuffer:
    """Buffer circular de trade counts para un timeframe."""

    __slots__ = ("tf", "history", "current_count", "min_stats")

    def __init__(self, tf: str) -> None:
        self.tf = tf
        maxlen = MAXLEN[tf]
        self.history: deque[int] = deque(maxlen=maxlen)
        self.current_count: int = 0
        self.min_stats = MIN_STATS[tf]

    @property
    def lookback(self) -> int:
        return LOOKBACK[self.tf]

    @property
    def n_history(self) -> int:
        return len(self.history)

    def push_bar(self, count: int) -> None:
        """Agrega el trade count de la barra cerrada al historial."""
        self.history.append(count)

    def set_current(self, count: int) -> None:
        """Actualiza el count de la barra en curso (sin cerrar)."""
        self.current_count = count

    def window(self, n: int) -> list[int]:
        """Últimas n barras cerradas."""
        hist = list(self.history)
        return hist[-n:] if len(hist) >= n else hist

    def has_min_stats(self) -> bool:
        """Hay suficientes datos para calcular estadísticas."""
        return self.n_history >= self.min_stats


# ── TradeActivityAnalyzer ───────────────────────────────────────────────────────

class TradeActivityAnalyzer:
    """Análisis de actividad de trades por timeframe.

    Rastrea el conteo de trades por barra cerrada y calcula:
    - Estadísticas rolling (avg, stddev, z-score, percentil)
    - Clasificación de régimen de actividad
    - Detección de divergencia volumen/trades (whale vs retail)

    Usage:
        analyzer = TradeActivityAnalyzer()
        # Al cerrar una barra:
        result = analyzer.update_bar("5m", trade_count=150, volume_percentile=80)
        # Donde volume_percentile viene de VolumeAnalyzer
    """

    def __init__(self) -> None:
        self._buffers: dict[str, _TradeBuffer] = {
            tf: _TradeBuffer(tf) for tf in TIMEFRAMES
        }
        self._seeded: dict[str, bool] = {tf: False for tf in TIMEFRAMES}

    def seed_from_klines(
        self,
        tf: str,
        klines: list[dict],
        volume_percentile: int | None = None,
    ) -> dict[str, Any]:
        """Pre-carga historial de trade counts desde klines históricas.

        Permite que al arrancar el backend ya haya datos estadísticos
        disponibles sin esperar a que se acumulen barras en vivo.

        Args:
            tf: Timeframe (5m, 15m, 1h, 4h, 1D)
            klines: Lista de klines con key 'num_trades' (int).
                    Orden cronológico (más antiguo primero).
            volume_percentile: Percentil del volumen (para divergencia),
                    calculado sobre la última barra del seed.

        Returns:
            Dict con indicadores calculados sobre la última barra del seed.
        """
        if tf not in self._buffers or not klines:
            return {}

        buf = self._buffers[tf]
        for kline in klines:
            tc = int(kline.get("num_trades", 0) or 0)
            if tc > 0:
                buf.history.append(tc)

        self._seeded[tf] = True

        # Calcular indicadores sobre la última barra
        if not buf.history:
            return {}
        last_count = buf.history[-1]
        buf.current_count = last_count
        return self._compute_indicators(tf, last_count, volume_percentile)

    def _compute_indicators(
        self,
        tf: str,
        trade_count: int,
        volume_percentile: int | None = None,
    ) -> dict[str, Any]:
        """Calcula todos los indicadores para un TF dado un trade_count.

        Método interno compartido por update_bar y seed_from_klines.
        """
        buf = self._buffers[tf]
        result: dict[str, Any] = {f"trades_{tf}": trade_count}

        result[f"trades_{tf}_lookback"] = LOOKBACK_LABEL.get(tf, "")

        if not buf.has_min_stats():
            result[f"trades_{tf}_avg"] = None
            result[f"trades_{tf}_zscore"] = None
            result[f"trades_{tf}_percentile"] = None
            result[f"trades_{tf}_unusual"] = None
            result[f"trades_{tf}_increasing"] = None
            result[f"trades_{tf}_regime"] = None
            result[f"trades_{tf}_vol_divergence"] = None
            return result

        lookback = buf.lookback
        window = buf.window(lookback)
        baseline_window = window[:-1] if len(window) > 1 else []
        if not window:
            return result

        # Estadísticas básicas
        float_window = [float(v) for v in baseline_window]
        if len(float_window) < buf.min_stats:
            result[f"trades_{tf}_avg"] = None
            result[f"trades_{tf}_zscore"] = None
            result[f"trades_{tf}_percentile"] = None
            result[f"trades_{tf}_unusual"] = None
            result[f"trades_{tf}_increasing"] = None
            result[f"trades_{tf}_regime"] = None
            result[f"trades_{tf}_vol_divergence"] = None
            return result
        avg = _mean(float_window)
        std = _stddev(float_window)
        result[f"trades_{tf}_avg"] = round(avg, 2)

        # Z-score
        zscore = _zscore(float(trade_count), avg, std)
        result[f"trades_{tf}_zscore"] = round(zscore, 2) if zscore is not None else None

        # Percentil: rank-based
        sorted_hist = sorted(baseline_window)
        rank = sum(1 for v in sorted_hist if v < trade_count)
        real_percentile = int(round((rank / len(sorted_hist)) * 100.0))
        result[f"trades_{tf}_percentile"] = real_percentile

        # Unusual
        p99 = _percentile(float_window, 99.0)
        is_unusual = False
        if zscore is not None and abs(zscore) > 2:
            is_unusual = True
        if p99 is not None and trade_count >= p99:
            is_unusual = True
        result[f"trades_{tf}_unusual"] = is_unusual

        # Increasing
        result[f"trades_{tf}_increasing"] = self._calc_increasing(baseline_window)

        # Regime
        result[f"trades_{tf}_regime"] = self._calc_regime(real_percentile)

        # Divergence
        if volume_percentile is not None:
            result[f"trades_{tf}_vol_divergence"] = self._calc_vol_divergence(
                real_percentile, volume_percentile
            )
        else:
            result[f"trades_{tf}_vol_divergence"] = None

        return result

    def update_bar(
        self,
        tf: str,
        trade_count: int,
        volume_percentile: int | None = None,
    ) -> dict[str, Any]:
        """Procesa el cierre de una barra y retorna indicadores.

        Args:
            tf: Timeframe (5m, 15m, 1h, 4h, 1D).
            trade_count: Número de trades en la barra cerrada.
            volume_percentile: Percentil del volume (0-100) pasado desde
                VolumeAnalyzer para calcular divergencia trades vs volumen.

        Returns:
            Dict de indicadores name → value.
        """
        if tf not in self._buffers:
            return {}

        buf = self._buffers[tf]

        # Empujar trade_count como barra cerrada al historial
        buf.push_bar(trade_count)
        buf.set_current(trade_count)

        return self._compute_indicators(tf, trade_count, volume_percentile)

    def _calc_increasing(self, baseline_window: list[int]) -> str:
        """Clasifica el trend de trades usando ratio SMA6/SMA24.

        Returns:
            "SURGE"     → ratio > 2.0 (actividad explosiva)
            "RISING"    → ratio > 1.2 (actividad en aumento)
            "NORMAL"    → ratio entre 0.8 y 1.2
            "DECLINING" → ratio < 0.8 (actividad bajando)
            "DRY"       → ratio < 0.5 (escasez de trades)
        """
        window24 = baseline_window
        if len(window24) < 6:
            return "NORMAL"

        avg6 = _mean(window24[-6:]) if len(window24) >= 6 else _mean(window24)
        avg24 = _mean(window24)

        if avg24 <= 0:
            return "NORMAL"

        ratio = avg6 / avg24

        if ratio > 2.0:
            return "SURGE"
        elif ratio > 1.2:
            return "RISING"
        elif ratio < 0.5:
            return "DRY"
        elif ratio < 0.8:
            return "DECLINING"
        return "NORMAL"

    @staticmethod
    def _calc_regime(percentile: int) -> str:
        """Clasifica el régimen de actividad según percentil.

        Returns:
            "FRENZY" → percentile >= 95 (actividad extrema)
            "ACTIVE" → percentile >= 75
            "NORMAL" → percentile >= 25
            "QUIET"  → percentile >= 10
            "DEAD"   → else
        """
        if percentile >= 95:
            return "FRENZY"
        elif percentile >= 75:
            return "ACTIVE"
        elif percentile >= 25:
            return "NORMAL"
        elif percentile >= 10:
            return "QUIET"
        return "DEAD"

    @staticmethod
    def _calc_vol_divergence(
        trade_percentile: int,
        volume_percentile: int,
    ) -> str:
        """Detecta divergencia entre volumen y trade count.

        El concepto:
        - WHALE  = volume alto (>=75) pero trades bajo (<50)
                   → pocos trades, tamaño grande = jugadores institucionales
        - RETAIL = trades alto (>=75) pero volume bajo (<50)
                   → muchos trades pequeños = retail ruidoso / frení
        - NEUTRAL = caso contrario

        Args:
            trade_percentile: Percentil del trade count actual.
            volume_percentile: Percentil del volume actual (de VolumeAnalyzer).
        """
        if volume_percentile >= 75 and trade_percentile < 50:
            return "WHALE"
        elif trade_percentile >= 75 and volume_percentile < 50:
            return "RETAIL"
        return "NEUTRAL"

    def get_history(self, tf: str, bars: int = 24) -> list[dict]:
        """Retorna las últimas N barras de actividad de trades.

        Args:
            tf: Timeframe.
            bars: Cantidad de barras a retornar (default 24).

        Returns:
            Lista de dicts con trade_count por barra.
        """
        if tf not in self._buffers:
            return []
        buf = self._buffers[tf]
        hist = list(buf.history)[-bars:]
        return [{"trade_count": tc} for tc in hist]

    def get_current_count(self, tf: str) -> int:
        """Retorna el trade count de la barra en curso para un TF."""
        if tf not in self._buffers:
            return 0
        return self._buffers[tf].current_count
