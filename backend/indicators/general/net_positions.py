"""NetPositionTracker: Ratio Long/Short de Top Traders (Dinero/Posiciones)."""

from __future__ import annotations

import asyncio
from collections import deque
from typing import TYPE_CHECKING, Any

from backend.utils.logger import get_logger
from backend.utils.poller_health import PollerHealth

if TYPE_CHECKING:
    from backend.binance.rest_client import BinanceRESTClient

logger = get_logger(__name__)

NET_POLL_INTERVAL_S  = 300   # 5 minutos — Binance actualiza cada 5min

# Historia corta: 8 horas a 5 min = 96 muestras (usamos 100)
SHORT_HISTORY_SIZE = 100

# Historia semanal: 7 días a 1 hora = 168 muestras
WEEK_HISTORY_SIZE = 168

# Thresholds para divergencia en 4H
_DIVERGENCE_PRICE_THRESHOLD_PCT = 0.5  # 0.5% mov en precio
_DIVERGENCE_NET_THRESHOLD_PCT = 0.05   # Cambio abs de 0.05 en el ratio


class NetPositionTracker:
    """Pollea ratio Long/Short de Top Traders (Position Ratio) cada 5 min.

    Historia dual (memoria pura, sin SQLite):
    - _history_short: deque(maxlen=100) → últimas 8h en intervalos de 5m
    - _history_week:  deque(maxlen=168) → últimos 7 días en intervalos de 1h
    """

    def __init__(self, rest_client: BinanceRESTClient) -> None:
        self._client = rest_client
        self._history_short: deque[dict] = deque(maxlen=SHORT_HISTORY_SIZE)
        self._history_week:  deque[float] = deque(maxlen=WEEK_HISTORY_SIZE)
        
        self._last_week_feed_ts_ms: float = 0.0
        self._task: asyncio.Task | None = None
        self._on_update: Any | None = None
        # H9.2: salud del poller — no cambia cadencia ni lógica.
        self.health = PollerHealth("net_positions_top_traders")
        
        # Precio actual para divergencia
        self._current_price: float = 0.0
        self._price_history_short: deque[float] = deque(maxlen=SHORT_HISTORY_SIZE)
        
        self._last_snap: dict = {}

    def set_update_callback(self, callback: Any) -> None:
        self._on_update = callback

    def update_price(self, price: float) -> None:
        """Actualiza precio actual para cálculos de divergencia."""
        self._current_price = price
        self._price_history_short.append(price)

    @staticmethod
    def _calc_trend(values: list[float]) -> str:
        """Linear regression slope to determine trend direction."""
        n = len(values)
        if n < 3:
            return "flat"
        x_mean = (n - 1) / 2.0
        y_mean = sum(values) / n
        numerator = sum((i - x_mean) * (v - y_mean) for i, v in enumerate(values))
        denominator = sum((i - x_mean) ** 2 for i in range(n))
        if denominator == 0:
            return "flat"
        slope = numerator / denominator
        # slope representa el cambio del ratio por periodo (5min).
        # Un cambio significativo es > 0.005 por periodo (0.5%)
        slope_pct = (slope / y_mean * 100) if y_mean > 0 else 0.0
        if slope_pct > 0.1:
            return "rising"
        if slope_pct < -0.1:
            return "falling"
        return "flat"

    async def seed_from_history(self) -> dict:
        """Descarga datos históricos para poblar las historias sin requerir SQLite."""
        stats = {"short": 0, "week": 0}
        
        try:
            # 1. Historia 7 días (1h)
            raw_1h = await self._client.get_top_position_ratio_history(period="1h", limit=168)
            if raw_1h:
                raw_1h.sort(key=lambda x: x["timestamp"])
                for entry in raw_1h:
                    try:
                        ls_ratio = float(entry.get("longShortRatio", 0.0))
                        if ls_ratio > 0:
                            self._history_week.append(ls_ratio)
                            stats["week"] += 1
                    except (ValueError, TypeError):
                        pass
                
                if raw_1h:
                    self._last_week_feed_ts_ms = raw_1h[-1]["timestamp"]

        except Exception as exc:
            logger.warning("NetPositionTracker seed 1h error: %s", exc)

        try:
            # 2. Historia 8h (5m)
            raw_5m = await self._client.get_top_position_ratio_history(period="5m", limit=100)
            if raw_5m:
                raw_5m.sort(key=lambda x: x["timestamp"])
                for entry in raw_5m:
                    try:
                        long_acc = float(entry.get("longAccount", 0.0))
                        short_acc = float(entry.get("shortAccount", 0.0))
                        ls_ratio = float(entry.get("longShortRatio", 0.0))
                        ts_ms = entry["timestamp"]
                        
                        if ls_ratio > 0:
                            self._history_short.append({
                                "ratio": ls_ratio,
                                "long": long_acc,
                                "short": short_acc,
                                "timestamp": ts_ms
                            })
                            stats["short"] += 1
                    except (ValueError, TypeError):
                        pass

        except Exception as exc:
            logger.warning("NetPositionTracker seed 5m error: %s", exc)

        return stats

    def _feed_history_week(self, current_ratio: float, ts_ms: float) -> None:
        """Alimenta historia 1h (semanal)."""
        # Cada hora = 3.600.000 ms
        if ts_ms - self._last_week_feed_ts_ms >= 3_600_000:
            self._history_week.append(current_ratio)
            self._last_week_feed_ts_ms = ts_ms

    async def poll(self) -> dict:
        """Consulta el endpoint y retorna indicadores limpios."""
        try:
            data = await self._client._request(
                "GET",
                "/futures/data/topLongShortPositionRatio",
                params={"symbol": "BTCUSDT", "period": "5m", "limit": 1},
            )
            if not data or not isinstance(data, list):
                return self.get_current()
            entry = data[0]
        except Exception as exc:
            logger.warning("NetPositionTracker fetch error: %s", exc)
            return self.get_current()

        try:
            long_pct  = float(entry.get("longAccount", 0.0)) * 100
            short_pct = float(entry.get("shortAccount", 0.0)) * 100
            ls_ratio  = float(entry.get("longShortRatio", 0.0))
        except (ValueError, TypeError):
            return self.get_current()

        ts_ms = int(__import__("time").time() * 1000)

        # ── Guardar en historia ──────────────────────────────────────────────
        snap = {
            "ratio": ls_ratio,
            "long": long_pct,
            "short": short_pct,
            "timestamp": ts_ms
        }
        self._history_short.append(snap)
        self._feed_history_week(ls_ratio, ts_ms)

        hist_short = list(self._history_short)
        short_vals = [h["ratio"] for h in hist_short]

        # ── Tendencia 1h y 4h ───────────────────────────────────────────────
        # 1h = ultimas 12 muestras (12 * 5m = 60m)
        trend_1h = "flat"
        if len(short_vals) >= 6:
            trend_1h = self._calc_trend(short_vals[-12:])
            
        # 4h = ultimas 48 muestras (48 * 5m = 240m)
        trend_4h = "flat"
        if len(short_vals) >= 12:
            trend_4h = self._calc_trend(short_vals[-48:])

        # ── Percentil sobre historia completa (7 días) ──────────────────────
        week_vals = list(self._history_week)
        percentile_7d: float | None = None
        if len(week_vals) >= 24: # Al menos 24h de data
            week_min = min(week_vals)
            week_max = max(week_vals)
            week_range = week_max - week_min
            if week_range > 0:
                percentile_7d = round((ls_ratio - week_min) / week_range * 100, 1)
            else:
                percentile_7d = 50.0

        # ── Divergencia Precio vs Net Position (4H lookback) ──────────────────
        divergence = self._calc_divergence(ls_ratio, hist_short)

        result = {
            "net_ls_ratio":        round(ls_ratio, 4),
            "net_long_pct":        round(long_pct, 2),
            "net_short_pct":       round(short_pct, 2),
            "net_trend_1h":        trend_1h,
            "net_trend_4h":        trend_4h,
            "net_percentile_7d":   percentile_7d,
            "net_divergence":      divergence,
            "timestamp":           ts_ms,
        }

        self._last_snap = result
        return result

    def _calc_divergence(self, current_ratio: float, hist_short: list[dict]) -> dict:
        """Calcula divergencia entre precio y net position (whales)."""
        price_vals = list(self._price_history_short)
        
        # Necesitamos ventana de ~4h (48 muestras de 5m)
        lookback = 48
        
        if len(hist_short) < 10 or len(price_vals) < 10:
            return {"type": "NEUTRAL", "signal": "NEUTRAL", "ratio_change": 0.0, "price_change_pct": 0.0}

        ref_entry = hist_short[-lookback] if len(hist_short) >= lookback else hist_short[0]
        ref_ratio = ref_entry["ratio"]
        ratio_change = current_ratio - ref_ratio

        ref_price = price_vals[-lookback] if len(price_vals) >= lookback else price_vals[0]
        price_change_pct = ((self._current_price - ref_price) / ref_price * 100) if ref_price > 0 else 0.0

        # Evaluar
        ratio_up = ratio_change > _DIVERGENCE_NET_THRESHOLD_PCT
        ratio_down = ratio_change < -_DIVERGENCE_NET_THRESHOLD_PCT
        price_up = price_change_pct > _DIVERGENCE_PRICE_THRESHOLD_PCT
        price_down = price_change_pct < -_DIVERGENCE_PRICE_THRESHOLD_PCT

        if ratio_up and price_down:
            div_type = "BULLISH_DIVERGENCE"
            signal = "WHALES_BUYING_DIP"
        elif ratio_down and price_up:
            div_type = "BEARISH_DIVERGENCE"
            signal = "WHALES_SELLING_PUMP"
        elif ratio_up and price_up:
            div_type = "BULLISH_CONFIRMATION"
            signal = "TREND_CONFIRM"
        elif ratio_down and price_down:
            div_type = "BEARISH_CONFIRMATION"
            signal = "TREND_CONFIRM"
        else:
            div_type = "NEUTRAL"
            signal = "NEUTRAL"

        return {
            "type": div_type,
            "signal": signal,
            "ratio_change": round(ratio_change, 4),
            "price_change_pct": round(price_change_pct, 2)
        }

    async def _poll_loop(self) -> None:
        try:
            stats = await self.seed_from_history()
            logger.info("NetPositionTracker: seed histórico completado — short=%d, week=%d", stats["short"], stats["week"])
        except Exception as exc:
            logger.warning("NetPositionTracker: seed histórico falló: %s", exc)

        logger.info("NetPositionTracker: iniciando polling cada %ds", NET_POLL_INTERVAL_S)
        while True:
            # C6: `record_error` se escopea al fallo REST/poll real — un
            # callback downstream (`_on_update`) que lanza NO es un fallo del
            # poller (el REST respondió); se loguea aparte sin inflar la racha.
            try:
                indicators = await self.poll()
            except Exception as exc:
                logger.warning("NetPositionTracker error: %s", exc)
                self.health.record_error(exc)
            else:
                self.health.record_success()
                if self._on_update:
                    try:
                        await self._on_update(indicators)
                    except Exception as exc:
                        logger.warning("NetPositionTracker callback downstream falló: %s", exc)
            await asyncio.sleep(NET_POLL_INTERVAL_S)

    def start_polling(self) -> asyncio.Task:
        self._task = asyncio.create_task(self._poll_loop(), name="net-positions")
        return self._task

    def get_current(self) -> dict:
        return self._last_snap or {
            "net_ls_ratio":        0.0,
            "net_long_pct":        0.0,
            "net_short_pct":       0.0,
            "net_trend_1h":        "flat",
            "net_trend_4h":        "flat",
            "net_percentile_7d":   None,
            "net_divergence":      {"type": "NEUTRAL", "signal": "NEUTRAL", "ratio_change": 0.0, "price_change_pct": 0.0},
            "timestamp":           0,
        }
