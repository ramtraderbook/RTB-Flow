"""VolumeAnalyzer: análisis avanzado de volumen por timeframe.

Reemplaza la funcionalidad de volumen de BarStatsCalculator con lógicas
avanzadas para detectar condiciones de volumen significativas.

Indicadores registrados por timeframe (5m, 15m, 1h, 4h, 1D):
- volume_{tf}                    → float: volumen total de la última barra cerrada (BTC)
- volume_{tf}_avg                → float: promedio rolling del lookback
- volume_{tf}_sma_short          → float: SMA(6) de volumen (tendencia corta)
- volume_{tf}_sma_long           → float: SMA(24) de volumen (tendencia larga)
- volume_{tf}_zscore             → float: z-score del volumen actual vs promedio
- volume_{tf}_percentile         → int: percentil del volumen actual (0-100)
- volume_{tf}_atr                → float: ATR de volumen (volatilidad del volumen)
- volume_{tf}_unusual           → bool: True si volumen puntual fuera de lo normal (z > 2 OR p99)
- volume_{tf}_increasing         → str: "SURGE" | "RISING" | "NORMAL" | "DECLINING" | "DRY"
- volume_{tf}_regime             → str: "EXPLOSIVE" | "HIGH" | "NORMAL" | "LOW" | "DEAD"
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
# Ventana de referencia para calcular promedios, percentiles, z-scores.
# Cada TF tiene su horizonte: scalping (corto) vs swing (largo) vs macro.
LOOKBACK: dict[str, int] = {
    "5m":  864,   # 864 × 5min  = 3 días (3 ciclos Asia/EU/US)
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

# ── Mínimo de entradas para publicar stats ───────────────────────────────────
# ~50% del lookback: suficiente para estadísticas confiables
MIN_ENTRIES: dict[str, int] = {
    "5m":  432,   # 1.5 días
    "15m": 672,   # 7 días
    "1h":  168,   # 7 días
    "4h":  84,    # 14 días
    "1D":  30,    # 30 días
}

# ── Constantes de cálculo ────────────────────────────────────────────────────
SMA_SHORT_PERIOD: int = 6
SMA_LONG_PERIOD: int = 24
ATR_PERIOD: int = 14
ZSCORE_THRESHOLD: float = 2.0
PERCENTILE_UNUSUAL: int = 99


def _mean(values: list[float]) -> float:
    """Promedio simple. Retorna 0.0 si lista vacía."""
    if not values:
        return 0.0
    return sum(values) / len(values)


def _stddev(values: list[float]) -> float:
    """Desviación estándar muestral. Retorna 0.0 si n < 2."""
    n = len(values)
    if n < 2:
        return 0.0
    m = _mean(values)
    variance = sum((v - m) ** 2 for v in values) / (n - 1)
    return math.sqrt(variance)


def _percentile(sorted_values: list[float], value: float) -> int:
    """Calcula percentil de un valor en una lista ordenada.
    
    Retorna entero 0-100. Si la lista está vacía, retorna 0.
    """
    if not sorted_values:
        return 0
    # Clamp al rango
    if value <= sorted_values[0]:
        return 0
    if value >= sorted_values[-1]:
        return 100
    # Buscar posición usando búsqueda binaria
    lo, hi = 0, len(sorted_values) - 1
    while lo < hi:
        mid = (lo + hi) // 2
        if sorted_values[mid] < value:
            lo = mid + 1
        else:
            hi = mid
    # Linear interpolation para mayor precisión
    if lo == 0:
        return 0
    if lo >= len(sorted_values):
        return 100
    # Fractional position entre sorted_values[lo-1] y sorted_values[lo]
    prev_val = sorted_values[lo - 1]
    next_val = sorted_values[lo]
    if next_val == prev_val:
        return int(lo / len(sorted_values) * 100)
    fraction = (value - prev_val) / (next_val - prev_val)
    return int(((lo - 1 + fraction) / len(sorted_values)) * 100)


def _atr(volumes: list[float], period: int = ATR_PERIOD) -> float:
    """ATR de volumen: promedio de abs(vol[i] - vol[i-1]) sobre period barras.
    
    Si no hay suficientes datos, retorna 0.0.
    """
    if len(volumes) < 2:
        return 0.0
    changes = [abs(volumes[i] - volumes[i - 1]) for i in range(1, len(volumes))]
    if not changes:
        return 0.0
    # Usar último 'period' cambios
    recent = changes[-period:] if len(changes) >= period else changes
    return _mean(recent)


def _sma(values: list[float], period: int) -> float:
    """Simple Moving Average sobre el final de la lista."""
    if len(values) < period:
        return 0.0
    return _mean(values[-period:])


def _increasing_str(sma_short: float, sma_long: float) -> str:
    """Determina el estado de incremento de volumen."""
    if sma_long == 0:
        return "NORMAL"
    ratio = sma_short / sma_long
    if ratio > 1.3:
        return "SURGE"
    elif ratio > 1.1:
        return "RISING"
    elif ratio > 0.9:
        return "NORMAL"
    elif ratio > 0.7:
        return "DECLINING"
    else:
        return "DRY"


def _regime_str(percentile: int) -> str:
    """Determina el régimen de volumen basado en percentil."""
    if percentile >= 95:
        return "EXPLOSIVE"
    elif percentile >= 75:
        return "HIGH"
    elif percentile >= 25:
        return "NORMAL"
    elif percentile >= 10:
        return "LOW"
    else:
        return "DEAD"


class VolumeAnalyzer:
    """Análisis avanzado de volumen por timeframe.
    
    Esta clase es INDEPENDIENTE de BarStatsCalculator y solo maneja
    indicadores de volumen. No tracks OHLC, delta, ni OI.
    
    Uso:
        analyzer = VolumeAnalyzer()
        
        # Cuando cierra una barra:
        indicators = analyzer.update_bar("5m", 125.5)
        
        # Para actualizar la barra en formación ( trades en vivo):
        analyzer.update_current("5m", buy_vol=80.0, sell_vol=50.0)
        
        # Consultas:
        current = analyzer.get_current_volume("5m")
        history = analyzer.get_history("5m", bars=24)
    """

    def __init__(self) -> None:
        # Historial de volúmenes cerrados por TF (solo el total, no buy/sell)
        self._history: dict[str, deque[float]] = {
            tf: deque(maxlen=MAXLEN[tf]) for tf in TIMEFRAMES
        }
        # Barra en formación: volumen acumulado
        self._current: dict[str, float] = {tf: 0.0 for tf in TIMEFRAMES}
        # Flag: ya se hizo seed histórico para este TF
        self._seeded: dict[str, bool] = {tf: False for tf in TIMEFRAMES}
        # Metadata de cada barra: timestamp de cierre (para uso futuro)
        self._bar_timestamps: dict[str, deque[float]] = {
            tf: deque(maxlen=MAXLEN[tf]) for tf in TIMEFRAMES
        }

    def seed_from_klines(self, tf: str, klines: list[dict]) -> dict[str, Any]:
        """Pre-carga historial de volúmenes desde klines históricas.

        Permite que al arrancar el backend ya haya datos estadísticos
        disponibles sin esperar a que se acumulen barras en vivo.

        Args:
            tf: Timeframe (5m, 15m, 1h, 4h, 1D)
            klines: Lista de klines con al menos key 'volume' (float).
                    Deben estar en orden cronológico (más antiguo primero).

        Returns:
            Dict con indicadores calculados sobre la última barra del seed.
        """
        if tf not in TIMEFRAMES or not klines:
            return {}

        for kline in klines:
            vol = float(kline.get("volume", 0) or 0)
            if vol > 0:
                self._history[tf].append(vol)

        self._seeded[tf] = True

        # Calcular y retornar indicadores sobre la última barra cargada
        if not self._history[tf]:
            return {}
        return self._compute_indicators(tf, self._history[tf][-1])

    def _compute_indicators(self, tf: str, last_volume: float) -> dict[str, Any]:
        """Calcula todos los indicadores para un TF dado el último volumen.

        Método interno compartido por update_bar y seed_from_klines.
        """
        lookback = LOOKBACK[tf]
        min_entries = MIN_ENTRIES[tf]
        window = list(self._history[tf])[-lookback:]
        baseline_window = window[:-1] if len(window) > 1 else []
        n = len(baseline_window)

        if n >= min_entries:
            avg = _mean(baseline_window)
            std = _stddev(baseline_window)
            zscore = (last_volume - avg) / std if std > 0 else 0.0
            sorted_window = sorted(baseline_window)
            percentile = _percentile(sorted_window, last_volume)
            atr = _atr(baseline_window, ATR_PERIOD)
            all_vols = baseline_window
            sma_short = _sma(all_vols, SMA_SHORT_PERIOD)
            sma_long = _sma(all_vols, SMA_LONG_PERIOD)
            unusual = zscore > ZSCORE_THRESHOLD or percentile >= PERCENTILE_UNUSUAL
            increasing = _increasing_str(sma_short, sma_long)
            regime = _regime_str(percentile)
        else:
            avg = zscore = percentile = atr = sma_short = sma_long = None
            unusual = increasing = regime = None

        return {
            f"volume_{tf}": round(last_volume, 4),
            f"volume_{tf}_avg": round(avg, 4) if avg is not None else None,
            f"volume_{tf}_sma_short": round(sma_short, 4) if sma_short is not None else None,
            f"volume_{tf}_sma_long": round(sma_long, 4) if sma_long is not None else None,
            f"volume_{tf}_zscore": round(zscore, 2) if zscore is not None else None,
            f"volume_{tf}_percentile": percentile,
            f"volume_{tf}_atr": round(atr, 4) if atr is not None else None,
            f"volume_{tf}_unusual": unusual,
            f"volume_{tf}_increasing": increasing,
            f"volume_{tf}_regime": regime,
            f"volume_{tf}_lookback": LOOKBACK_LABEL.get(tf, ""),
        }

    def update_bar(self, tf: str, total_volume: float) -> dict[str, Any]:
        """Registra el cierre de una barra y recalcula todos los indicadores.

        Args:
            tf: Timeframe (5m, 15m, 1h, 4h, 1D)
            total_volume: Volumen total de la barra cerrada (BTC)

        Returns:
            Dict con todos los indicadores volume_{tf}_* para este TF.
            Si aún no hay suficientes datos, los indicadores estadísticos
            retornan None.
        """
        if tf not in TIMEFRAMES:
            return {}

        # Agregar el volumen de la barra cerrada al historial.
        # total_volume viene del cierre de período (aggregator).
        # Si total_volume es 0 pero hay volumen acumulado en la barra
        # en formación, usar ese como fallback.
        vol_to_record = total_volume if total_volume > 0 else self._current[tf]
        if vol_to_record > 0:
            self._history[tf].append(vol_to_record)

        # Resetear barra en formación
        self._current[tf] = 0.0

        # Calcular indicadores con método compartido
        last_volume = self._history[tf][-1] if self._history[tf] else 0.0
        return self._compute_indicators(tf, last_volume)

    def get_current_volume(self, tf: str) -> float:
        """Retorna el volumen de la barra en formación para el TF dado."""
        if tf not in TIMEFRAMES:
            return 0.0
        return self._current[tf]

    def update_current(self, tf: str, buy_volume: float, sell_volume: float) -> None:
        """Setea el volumen acumulado de la barra en formación.
        
        NOTA: buy_volume y sell_volume son los ACUMULADOS de toda la barra,
        no el incremento de un solo trade. Se llama desde process_trade
        con bar_stats._current[tf].buy_volume/sell_volume que ya son totales.
        
        Args:
            tf: Timeframe
            buy_volume: Volumen acumulado de compras de la barra en curso
            sell_volume: Volumen acumulado de ventas de la barra en curso
        """
        if tf in TIMEFRAMES:
            self._current[tf] = buy_volume + sell_volume

    def get_history(self, tf: str, bars: int = 24) -> list[dict]:
        """Retorna las últimas N barras con todas las métricas de volumen.
        
        Args:
            tf: Timeframe
            bars: Cantidad de barras a retornar (default 24)
        
        Returns:
            Lista de dicts con keys: volume, sma_short, sma_long, zscore, 
            percentile, atr, unusual, increasing, regime
        """
        if tf not in TIMEFRAMES:
            return []

        lookback = LOOKBACK[tf]
        min_entries = MIN_ENTRIES[tf]
        history = list(self._history[tf])

        if len(history) < min_entries:
            # No hay suficientes datos para calcular estadísticas
            return []

        result = []
        # Necesitamos al menos SMA_LONG_PERIOD para todos los cálculos
        if len(history) < SMA_LONG_PERIOD:
            return []

        for i in range(1, min(bars, len(history)) + 1):
            idx = -i
            window = history[max(0, idx - lookback):idx]
            if len(window) < min_entries:
                continue

            vol = history[idx]
            avg = _mean(window)
            std = _stddev(window)

            if std > 0:
                zscore = (vol - avg) / std
            else:
                zscore = 0.0

            sorted_window = sorted(window)
            percentile = _percentile(sorted_window, vol)
            atr = _atr(history[:len(history) - i + 1], ATR_PERIOD)

            # SMAs requieren historial completo hasta ese punto
            vol_slice = history[:len(history) - i + 1]
            sma_short = _sma(vol_slice, SMA_SHORT_PERIOD) if len(vol_slice) >= SMA_SHORT_PERIOD else None
            sma_long = _sma(vol_slice, SMA_LONG_PERIOD) if len(vol_slice) >= SMA_LONG_PERIOD else None

            unusual = zscore > ZSCORE_THRESHOLD or percentile >= PERCENTILE_UNUSUAL
            increasing = _increasing_str(sma_short or 0, sma_long or 0)
            regime = _regime_str(percentile)

            result.append({
                "volume": round(vol, 4),
                "sma_short": round(sma_short, 4) if sma_short is not None else None,
                "sma_long": round(sma_long, 4) if sma_long is not None else None,
                "zscore": round(zscore, 2),
                "percentile": percentile,
                "atr": round(atr, 4) if atr is not None else None,
                "unusual": unusual,
                "increasing": increasing,
                "regime": regime,
            })

        return result

    def get_all_indicators(self, tf: str) -> dict[str, Any]:
        """Retorna todos los indicadores actuales para un TF (sin update).
        
        Útil para consulta directa del estado sin cerrar barra.
        """
        if tf not in TIMEFRAMES:
            return {}

        lookback = LOOKBACK[tf]
        min_entries = MIN_ENTRIES[tf]
        history = list(self._history[tf])
        n = len(history)

        if n < min_entries:
            return {
                f"volume_{tf}": self._current[tf],
                f"volume_{tf}_avg": None,
                f"volume_{tf}_sma_short": None,
                f"volume_{tf}_sma_long": None,
                f"volume_{tf}_zscore": None,
                f"volume_{tf}_percentile": None,
                f"volume_{tf}_atr": None,
                f"volume_{tf}_unusual": None,
                f"volume_{tf}_increasing": None,
                f"volume_{tf}_regime": None,
            }

        last_volume = self._current[tf] if self._current[tf] > 0 else (history[-1] if history else 0.0)
        window = history[-lookback:]

        avg = _mean(window)
        std = _stddev(window)

        if std > 0:
            zscore = (last_volume - avg) / std
        else:
            zscore = 0.0

        sorted_window = sorted(window)
        percentile = _percentile(sorted_window, last_volume)
        atr = _atr(history, ATR_PERIOD)

        all_vols = history + [self._current[tf]] if self._current[tf] > 0 else history
        sma_short = _sma(all_vols, SMA_SHORT_PERIOD) if len(all_vols) >= SMA_SHORT_PERIOD else None
        sma_long = _sma(all_vols, SMA_LONG_PERIOD) if len(all_vols) >= SMA_LONG_PERIOD else None

        unusual = zscore > ZSCORE_THRESHOLD or percentile >= PERCENTILE_UNUSUAL
        increasing = _increasing_str(sma_short or 0, sma_long or 0)
        regime = _regime_str(percentile)

        return {
            f"volume_{tf}": round(last_volume, 4),
            f"volume_{tf}_avg": round(avg, 4),
            f"volume_{tf}_sma_short": round(sma_short, 4) if sma_short is not None else None,
            f"volume_{tf}_sma_long": round(sma_long, 4) if sma_long is not None else None,
            f"volume_{tf}_zscore": round(zscore, 2),
            f"volume_{tf}_percentile": percentile,
            f"volume_{tf}_atr": round(atr, 4),
            f"volume_{tf}_unusual": unusual,
            f"volume_{tf}_increasing": increasing,
            f"volume_{tf}_regime": regime,
        }
