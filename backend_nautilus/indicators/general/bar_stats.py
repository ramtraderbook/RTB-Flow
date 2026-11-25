"""BarStatsCalculator: estadísticas completas por barra cerrada."""

from __future__ import annotations

import math
from collections import deque
from typing import Optional

from backend_nautilus.indicators.base_accumulator_actor import TIMEFRAMES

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

        # ── Cache de window stats ────────────────────────────────────────────
        # Las stats (avg_vol/avg_delta/avg_oi_change/vol_std/delta_std/last_bar)
        # solo cambian cuando se cierra una barra: dependen de _history[tf] y
        # de la lista oi_change de cada barra cerrada. NO dependen del acc
        # corriente. Por eso se cachean y solo se recalculan en el cierre.
        # Fidelity 100% preservada: recomputar por trade vs por close da el
        # mismo valor exacto, porque el window solo cambia al cerrar.
        self._cache_dirty: dict[str, bool] = {tf: True for tf in TIMEFRAMES}
        self._c_avg_vol: dict[str, float] = {tf: 0.0 for tf in TIMEFRAMES}
        self._c_avg_delta: dict[str, float] = {tf: 0.0 for tf in TIMEFRAMES}
        self._c_avg_oi_change: dict[str, Optional[float]] = {tf: None for tf in TIMEFRAMES}
        self._c_vol_std: dict[str, Optional[float]] = {tf: None for tf in TIMEFRAMES}
        self._c_delta_std: dict[str, Optional[float]] = {tf: None for tf in TIMEFRAMES}
        self._c_avg_vol_rounded: dict[str, float] = {tf: 0.0 for tf in TIMEFRAMES}
        self._c_avg_delta_rounded: dict[str, float] = {tf: 0.0 for tf in TIMEFRAMES}
        self._c_avg_oi_change_rounded: dict[str, Optional[float]] = {tf: None for tf in TIMEFRAMES}
        self._c_vol_std_rounded: dict[str, Optional[float]] = {tf: None for tf in TIMEFRAMES}
        self._c_delta_std_rounded: dict[str, Optional[float]] = {tf: None for tf in TIMEFRAMES}
        self._c_last_bar: dict[str, dict] = {tf: {} for tf in TIMEFRAMES}
        self._c_has_min_entries: dict[str, bool] = {tf: False for tf in TIMEFRAMES}
        # Nombres de las claves publicadas por TF: se arman una vez, no por trade.
        self._keys: dict[str, tuple[str, ...]] = {
            tf: tuple(f"bar_stats_{tf}_{name}" for name in (
                "current", "last", "avg_volume", "avg_delta", "avg_oi_change",
                "volume_stddev", "delta_stddev", "vol_vs_avg_pct", "delta_vs_avg_pct"))
            for tf in TIMEFRAMES
        }

    def _recompute_window_stats(self, tf: str) -> None:
        """Recalcula y cachea las stats del window. Solo se llama en cierre de barra."""
        hist = list(self._history[tf])
        lookback = LOOKBACK[tf]
        window = hist[-lookback:]
        n_window = len(window)

        if n_window:
            avg_vol = sum(b["total_volume"] for b in window) / n_window
            avg_delta = sum(b["delta"] for b in window) / n_window
        else:
            avg_vol = 0.0
            avg_delta = 0.0

        oi_vals_valid = [b["oi_change"] for b in window if b["oi_change"] is not None]
        avg_oi_change = sum(oi_vals_valid) / len(oi_vals_valid) if oi_vals_valid else None

        min_entries = MIN_STDDEV[tf]
        has_min = n_window >= min_entries
        if has_min:
            vols = [b["total_volume"] for b in window]
            deltas = [b["delta"] for b in window]
            vol_std = _stddev(vols)
            delta_std = _stddev(deltas)
        else:
            vol_std = None
            delta_std = None

        self._c_avg_vol[tf] = avg_vol
        self._c_avg_delta[tf] = avg_delta
        self._c_avg_oi_change[tf] = avg_oi_change
        self._c_vol_std[tf] = vol_std
        self._c_delta_std[tf] = delta_std
        self._c_avg_vol_rounded[tf] = round(avg_vol, 4)
        self._c_avg_delta_rounded[tf] = round(avg_delta, 4)
        self._c_avg_oi_change_rounded[tf] = round(avg_oi_change, 4) if avg_oi_change is not None else None
        self._c_vol_std_rounded[tf] = round(vol_std, 4) if vol_std is not None else None
        self._c_delta_std_rounded[tf] = round(delta_std, 4) if delta_std is not None else None
        self._c_last_bar[tf] = hist[-1] if hist else {}
        self._c_has_min_entries[tf] = has_min
        self._cache_dirty[tf] = False

    def update_trade(self, trade: dict) -> dict:
        """Actualiza con un trade y retorna indicadores.

        Optimización: las stats del window (avg_vol/avg_delta/avg_oi_change/
        vol_std/delta_std/last_bar) se cachean y solo se recalculan al cerrar
        una barra. El hot path por trade queda en O(1) — solo se actualiza el
        accumulator corriente y se derivan vol_vs_avg_pct y delta_vs_avg_pct
        a partir del cache + acc actual. Fidelity idéntica a la versión que
        recomputaba por trade: el window solo cambia al cerrar barra.
        """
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
                self._cache_dirty[tf] = True   # invalidar cache de window

            acc.add_trade(trade)

            # Recomputar cache si está sucio (solo tras cerrar una barra)
            if self._cache_dirty[tf]:
                self._recompute_window_stats(tf)

            avg_vol       = self._c_avg_vol[tf]
            avg_delta     = self._c_avg_delta[tf]
            avg_oi_change = self._c_avg_oi_change[tf]
            vol_std       = self._c_vol_std[tf]
            delta_std     = self._c_delta_std[tf]
            has_min       = self._c_has_min_entries[tf]

            # Distancia al promedio: depende del acc corriente (cambia cada trade)
            # PERO solo se publica cuando n_window >= min_entries (igual que original).
            if has_min:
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
                vol_vs_avg_pct = delta_vs_avg_pct = None

            k = self._keys[tf]
            result[tf] = {
                k[0]: acc.to_dict(),
                k[1]: self._c_last_bar[tf],
                k[2]: self._c_avg_vol_rounded[tf],
                k[3]: self._c_avg_delta_rounded[tf],
                k[4]: self._c_avg_oi_change_rounded[tf],
                k[5]: self._c_vol_std_rounded[tf],
                k[6]: self._c_delta_std_rounded[tf],
                k[7]: vol_vs_avg_pct,
                k[8]: delta_vs_avg_pct,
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
        self._cache_dirty[tf] = True

    def get_history(self, tf: str, bars: int = 24) -> list[dict]:
        return list(self._history.get(tf, []))[-bars:]
