"""BarStatsCalculator: estadísticas completas por barra cerrada."""

from __future__ import annotations

import math
from collections import deque
from typing import Optional

from backend.config import TIMEFRAMES

# ── Lookback por TF: barras que representan ~24h (o 2 semanas para 1D) ──────
LOOKBACK: dict[str, int] = {
    "5m":  288,   # 288 × 5min  = 24h
    "15m": 96,    # 96  × 15min = 24h
    "1h":  24,    # 24  × 1h   = 24h
    "4h":  6,     # 6   × 4h   = 24h
    "1D":  14,    # 14  días   = 2 semanas
}

# ── maxlen del deque: lookback + margen ─────────────────────────────────────
MAXLEN: dict[str, int] = {
    "5m":  300,
    "15m": 100,
    "1h":  30,
    "4h":  10,
    "1D":  20,
}

# ── Mínimo de entradas para publicar stddev (mitad del lookback) ─────────────
MIN_STDDEV: dict[str, int] = {
    "5m":  144,
    "15m": 48,
    "1h":  12,
    "4h":  3,
    "1D":  7,
}


def _stddev(values: list[float]) -> float:
    """Desviación estándar muestral. Devuelve 0.0 si n < 2."""
    n = len(values)
    if n < 2:
        return 0.0
    mean = sum(values) / n
    return math.sqrt(sum((v - mean) ** 2 for v in values) / (n - 1))


class _BarAccumulator:
    """Acumulador de estadísticas para una barra en curso."""

    def __init__(self) -> None:
        self.buy_volume: float = 0.0
        self.sell_volume: float = 0.0
        self.trade_count: int = 0
        self.open: float = 0.0
        self.high: float = 0.0
        self.low: float = float("inf")
        self.close: float = 0.0
        self.period_start_ms: int = 0

    def add_trade(self, trade: dict) -> None:
        price = trade["price"]
        qty   = trade["quantity"]
        is_maker = trade.get("is_buyer_maker", False)

        if self.open == 0:
            self.open = price
        if price > self.high:
            self.high = price
        if price < self.low:
            self.low = price
        self.close = price
        self.trade_count += 1

        if is_maker:
            self.sell_volume += qty
        else:
            self.buy_volume += qty

    def to_dict(self, oi_change: Optional[float] = None) -> dict:
        """Convert to dict. oi_change is per-bar OI change (not the removed tick-to-tick oi_change)."""
        total     = self.buy_volume + self.sell_volume
        delta     = self.buy_volume - self.sell_volume
        r         = self.high - (self.low if self.low != float("inf") else self.high)
        range_pct = r / self.open * 100 if self.open > 0 else 0.0
        bsr       = self.buy_volume / self.sell_volume if self.sell_volume > 0 else 0.0
        return {
            "delta":          round(delta, 4),
            "buy_volume":     round(self.buy_volume, 4),
            "sell_volume":    round(self.sell_volume, 4),
            "total_volume":   round(total, 4),
            "trade_count":    self.trade_count,
            "oi_change":      round(oi_change, 4) if oi_change is not None else None,
            "open":           self.open,
            "high":           self.high,
            "low":            self.low if self.low != float("inf") else 0.0,
            "close":          self.close,
            "range_pct":      round(range_pct, 4),
            "buy_sell_ratio": round(bsr, 4),
            "period_start_ms": self.period_start_ms,
        }


def _period_start_ms(ts_ms: int, duration_s: int) -> int:
    return (ts_ms // 1000 // duration_s) * duration_s * 1000


class BarStatsCalculator:
    """Calcula estadísticas por barra para cada timeframe."""

    def __init__(self) -> None:
        self._current: dict[str, _BarAccumulator] = {
            tf: _BarAccumulator() for tf in TIMEFRAMES
        }
        # Deques con maxlen por TF (no un tamaño fijo para todos)
        self._history: dict[str, deque[dict]] = {
            tf: deque(maxlen=MAXLEN[tf]) for tf in TIMEFRAMES
        }
        self._last_oi: float = 0.0
        self._period_oi_start: dict[str, float] = {tf: 0.0 for tf in TIMEFRAMES}
        # Bandera por TF: ¿se recibió al menos un update de OI en esta barra?
        self._oi_updated: dict[str, bool] = {tf: False for tf in TIMEFRAMES}

    def update_trade(self, trade: dict) -> dict:
        """Actualiza con un trade y retorna indicadores."""
        ts_ms  = trade["timestamp"]
        result: dict[str, dict] = {}

        for tf, duration in TIMEFRAMES.items():
            ps  = _period_start_ms(ts_ms, duration)
            acc = self._current[tf]

            if acc.period_start_ms == 0:
                acc.period_start_ms = ps
                self._period_oi_start[tf] = self._last_oi

            if ps > acc.period_start_ms:
                # ── Cierre de barra ──────────────────────────────────────────
                oi_change: Optional[float] = (
                    self._last_oi - self._period_oi_start[tf]
                    if self._oi_updated[tf]
                    else None
                )
                closed = acc.to_dict(oi_change)
                self._history[tf].append(closed)

                # Nueva barra
                acc2 = _BarAccumulator()
                acc2.period_start_ms = ps
                self._current[tf] = acc2
                acc = acc2
                self._period_oi_start[tf] = self._last_oi
                self._oi_updated[tf] = False   # reset para la nueva barra

            acc.add_trade(trade)

            # ── Calcular stats sobre el historial ────────────────────────────
            hist     = list(self._history[tf])
            lookback = LOOKBACK[tf]
            window   = hist[-lookback:]
            n_window = len(window)

            # NOTE: oi_change in bar_stats is per-bar OI change (within 4h/1h window),
            # NOT the removed tick-to-tick oi_change from OITracker.
            # Promedios (excluir oi_change = None del promedio)
            avg_vol   = (
                sum(b["total_volume"] for b in window) / n_window
                if n_window else 0.0
            )
            avg_delta = (
                sum(b["delta"] for b in window) / n_window
                if n_window else 0.0
            )
            oi_vals_valid = [
                b["oi_change"] for b in window if b["oi_change"] is not None
            ]
            avg_oi_change = (
                sum(oi_vals_valid) / len(oi_vals_valid)
                if oi_vals_valid else None
            )

            # Stddev y distancia al promedio (solo si hay datos suficientes)
            min_entries = MIN_STDDEV[tf]
            if n_window >= min_entries:
                vols   = [b["total_volume"] for b in window]
                deltas = [b["delta"] for b in window]

                vol_std   = _stddev(vols)
                delta_std = _stddev(deltas)

                current_vol   = acc.buy_volume + acc.sell_volume
                current_delta = acc.buy_volume - acc.sell_volume

                vol_vs_avg_pct = (
                    round((current_vol - avg_vol) / avg_vol * 100, 2)
                    if avg_vol > 0 else None
                )
                delta_vs_avg_pct = (
                    round((current_delta - avg_delta) / avg_delta * 100, 2)
                    if avg_delta != 0 else None
                )
            else:
                vol_std = delta_std = None
                vol_vs_avg_pct = delta_vs_avg_pct = None

            result[tf] = {
                f"bar_stats_{tf}_current":       self._current[tf].to_dict(),
                f"bar_stats_{tf}_last":          hist[-1] if hist else {},
                f"bar_stats_{tf}_avg_volume":    round(avg_vol, 4),
                f"bar_stats_{tf}_avg_delta":     round(avg_delta, 4),
                f"bar_stats_{tf}_avg_oi_change": round(avg_oi_change, 4) if avg_oi_change is not None else None,
                f"bar_stats_{tf}_volume_stddev": round(vol_std, 4) if vol_std is not None else None,
                f"bar_stats_{tf}_delta_stddev":  round(delta_std, 4) if delta_std is not None else None,
                f"bar_stats_{tf}_vol_vs_avg_pct":   vol_vs_avg_pct,
                f"bar_stats_{tf}_delta_vs_avg_pct": delta_vs_avg_pct,
            }

        return result

    def update_oi(self, oi: float) -> None:
        """Actualiza el OI de referencia y marca todas las barras como actualizadas."""
        self._last_oi = oi
        for tf in TIMEFRAMES:
            self._oi_updated[tf] = True

    def push_period_bar(self, tf: str, data: dict) -> None:
        """Agrega una barra cerrada al historial desde datos de on_period_close.

        Usado en backtest vectorizado (precise/full) donde process_trade() no se
        llama y los OHLCV llegan directamente en el evento de cierre de periodo.
        """
        if tf not in self._history:
            return
        high = data.get("high", 0.0)
        low  = data.get("low",  0.0)
        open_ = data.get("open", data.get("close", 0.0))
        close = data.get("close", 0.0)
        buy_vol  = float(data.get("buy_volume",  0.0) or 0.0)
        sell_vol = float(data.get("sell_volume", 0.0) or 0.0)
        total    = buy_vol + sell_vol
        delta    = buy_vol - sell_vol
        range_pct = (high - low) / open_ * 100 if open_ > 0 else 0.0
        bsr = buy_vol / sell_vol if sell_vol > 0 else 0.0
        bar = {
            "open":            open_,
            "high":            high,
            "low":             low,
            "close":           close,
            "delta":           round(delta, 4),
            "buy_volume":      round(buy_vol, 4),
            "sell_volume":     round(sell_vol, 4),
            "total_volume":    round(total, 4),
            "trade_count":     int(data.get("trade_count", 0) or 0),
            "oi_change":       data.get("oi_change"),
            "range_pct":       round(range_pct, 4),
            "buy_sell_ratio":  round(bsr, 4),
            "period_start_ms": int(data.get("period_start", 0)),
        }
        self._history[tf].append(bar)

    def get_history(self, tf: str, bars: int = 24) -> list[dict]:
        return list(self._history.get(tf, []))[-bars:]
