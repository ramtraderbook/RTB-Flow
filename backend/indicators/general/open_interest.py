"""OpenInterestTracker mejorado para el módulo General."""

from __future__ import annotations

import asyncio
from collections import deque
from typing import TYPE_CHECKING, Any

from backend.utils.logger import get_logger
from backend.utils.poller_health import PollerHealth

if TYPE_CHECKING:
    from backend.binance.rest_client import BinanceRESTClient

logger = get_logger(__name__)

OI_POLL_INTERVAL_S   = 60    # Polling REST cada 60s (no cambiar — OISignals lo necesita)
LONG_SAMPLE_INTERVAL = 1800  # 1 muestra larga cada 30min
LONG_HISTORY_SIZE    = 48    # 48 × 30min = 24h de historia larga
SHORT_HISTORY_SIZE   = 60    # 60 × 60s  = 1h de historia fina (para trend/divergence 1h)
WEEK_HISTORY_SIZE    = 336   # 48 × 7    = 7 días de muestras de 30min
_SHORT_WINDOW_TREND_MS = 3_600_000
_LONG_WINDOW_TREND_MS = 4 * 3_600_000
_PRICE_TOLERANCE_MS = 10 * 60 * 1000

# Tolerancia máxima para búsqueda por timestamp:
# si el entry más cercano está más lejos que esto, se considera gap y se devuelve None
_1H_TOLERANCE_MS   = 45 * 60 * 1000   # ±45min para target 1h
_4H_TOLERANCE_MS   = 90 * 60 * 1000   # ±90min para target 4h
_DAY_TOLERANCE_MS  = 2 * LONG_SAMPLE_INTERVAL * 1000  # ±60min para target 24h

# Thresholds para divergencia
_DIVERGENCE_OI_THRESHOLD_PCT = 0.3   # ±0.3% OI change para considerar señal
_DIVERGENCE_PRICE_THRESHOLD_PCT = 0.15  # ±0.15% price change para considerar señal

# Flush detection
_FLUSH_DROP_THRESHOLD_PCT = 1.5   # >1.5% drop en OI
_FLUSH_WINDOW_MINUTES = 5         # en ≤5 minutos


class OITracker:
    """Tracker de Open Interest con polling REST y métricas avanzadas.

    Historia dual + historia semanal:
    - _history_short: cada 60s, maxlen=30 → 30min de granularidad fina (OISignals)
    - _history_long:  cada 30min, maxlen=48 → 24h de contexto para Signal Engine P3
    - _history_week:  alimentado desde history_long cada 30min, maxlen=336 → 7 días

    DUPLICACIÓN CONOCIDA: el ``OpenInterestTracker`` legacy
    (``backend/engine/open_interest.py``, task ``oi-poll``) pollea el mismo
    endpoint cada 60s en el mismo proceso, para consumidores distintos
    (métricas SQLite, rutas /metrics*, fallback del snapshot). Ver el
    docstring de esa clase para el detalle y por qué NO se mergean.
    """

    def __init__(self, rest_client: BinanceRESTClient) -> None:
        self._client = rest_client
        self._history_short: deque[dict] = deque(maxlen=SHORT_HISTORY_SIZE)
        self._history_long:  deque[dict] = deque(maxlen=LONG_HISTORY_SIZE)
        self._history_week:  deque[float] = deque(maxlen=WEEK_HISTORY_SIZE)
        self._last_long_sample_ts_ms: float = 0.0
        self._last_week_feed_ts_ms: float = 0.0
        self._task: asyncio.Task | None = None
        self._on_update: Any | None = None
        # Precio actual para diverge
        self._current_price: float = 0.0
        self._price_history_short: deque[dict] = deque(maxlen=SHORT_HISTORY_SIZE)
        # H9.2: salud del poller (last_success/last_error/consecutive_failures) —
        # no cambia cadencia ni lógica, solo observa cada intento.
        self.health = PollerHealth("oi_tracker_general")

    def set_update_callback(self, callback: Any) -> None:
        self._on_update = callback

    def update_price(self, price: float) -> None:
        """Actualiza el precio actual para cálculos de divergencia."""
        self._current_price = price

    @staticmethod
    def _window_by_timestamp(history: list[dict], start_ts_ms: float, end_ts_ms: float) -> list[dict]:
        return [entry for entry in history if start_ts_ms <= entry["timestamp"] <= end_ts_ms]

    async def seed_from_history(self) -> dict:
        """Pre-carga historias desde la REST API de Binance.

        Descarga OI histórico para pre-llenar _history_long (24h),
        _history_week (7d) y _history_short (30min) al arrancar.

        Returns:
            Dict con estadísticas del seed (para logging).
        """
        stats = {"short": 0, "long": 0, "week": 0}

        try:
            # ── 1. Historia de 7 días (periodo 30min) → _history_long + _history_week ──
            # 7 días × 48 muestras/día = 336 muestras de 30min
            # Binance permite max 500, así que pedimos 336
            raw_30m = await self._client.get_oi_history(period="30m", limit=336)
            if raw_30m:
                # Ordenar por timestamp ascendente (más antiguo primero)
                raw_30m.sort(key=lambda x: x["timestamp"])

                for entry in raw_30m:
                    oi_val = entry["oi"]
                    ts_ms = entry["timestamp"]
                    snapshot = {"oi_current": round(oi_val, 4), "timestamp": ts_ms}

                    # Alimentar _history_week con todos los datos (7 días)
                    self._history_week.append(oi_val)
                    stats["week"] += 1

                # Para _history_long: solo las últimas 48 muestras (24h)
                last_48 = raw_30m[-LONG_HISTORY_SIZE:] if len(raw_30m) > LONG_HISTORY_SIZE else raw_30m
                for entry in last_48:
                    oi_val = entry["oi"]
                    ts_ms = entry["timestamp"]
                    self._history_long.append({"oi_current": round(oi_val, 4), "timestamp": ts_ms})
                    stats["long"] += 1

                # Actualizar timestamp de última muestra larga
                if self._history_long:
                    self._last_long_sample_ts_ms = self._history_long[-1]["timestamp"]
                    self._last_week_feed_ts_ms = self._last_long_sample_ts_ms

        except Exception as exc:
            logger.warning("OITracker seed 30m error: %s", exc)

        try:
            # ── 2. Historia corta (periodo 5min, últimas 12 muestras = 60min) ──
            # El runtime live llena _history_short a 1 sample/min hasta 60 min.
            # En seed histórico Binance solo ofrece granularidad 5min, así que
            # usamos 12 samples para cubrir una hora real al arrancar.
            raw_5m = await self._client.get_oi_history(period="5m", limit=12)
            if raw_5m:
                raw_5m.sort(key=lambda x: x["timestamp"])
                for entry in raw_5m:
                    oi_val = entry["oi"]
                    ts_ms = entry["timestamp"]
                    self._history_short.append({"oi_current": round(oi_val, 4), "timestamp": ts_ms, "price": None})
                    stats["short"] += 1

        except Exception as exc:
            logger.warning("OITracker seed 5m error: %s", exc)

        return stats

    @property
    def _last(self) -> dict | None:
        return self._history_short[-1] if self._history_short else None

    @staticmethod
    def _find_by_timestamp(
        history: list[dict],
        target_ts_ms: float,
        tolerance_ms: float,
    ) -> dict | None:
        """Devuelve la entrada más cercana a target_ts_ms dentro de la tolerancia.

        Usa búsqueda por timestamp en lugar de índice fijo para ser robusto
        ante gaps por gaps por reinicios del backend.
        """
        if not history:
            return None
        closest = min(history, key=lambda h: abs(h["timestamp"] - target_ts_ms))
        if abs(closest["timestamp"] - target_ts_ms) <= tolerance_ms:
            return closest
        return None

    @staticmethod
    def _calc_trend(values: list[float]) -> str:
        """Linear regression slope to determine trend direction.

        Args:
            values: Lista de valores OI (ordenados de más antiguo a más reciente).

        Returns:
            "rising" si slope_pct > +0.05%, "falling" si < -0.05%, "flat" si no.
        """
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
        # Normalize slope as % of mean
        slope_pct = (slope / y_mean * 100) if y_mean > 0 else 0.0
        if slope_pct > 0.05:
            return "rising"
        if slope_pct < -0.05:
            return "falling"
        return "flat"

    def _feed_history_week(self, oi_current: float, ts_ms: float) -> None:
        """Alimenta _history_week desde history_long cada 30min."""
        if ts_ms - self._last_week_feed_ts_ms >= LONG_SAMPLE_INTERVAL * 1000:
            self._history_week.append(oi_current)
            self._last_week_feed_ts_ms = ts_ms

    async def poll(self) -> dict:
        """Consulta el OI actual y retorna indicadores."""
        data   = await self._client.get_open_interest()
        new_oi = data["oi"]
        ts_ms  = data["timestamp"]

        # ── Guardar en historia corta (siempre) ─────────────────────────────
        snapshot_short = {
            "oi_current": round(new_oi, 4),
            "timestamp":   ts_ms,
            "price": self._current_price if self._current_price > 0 else None,
        }
        self._history_short.append(snapshot_short)
        self._price_history_short.append({"price": self._current_price, "timestamp": ts_ms})

        # ── Guardar en historia larga (cada 30min) ───────────────────────────
        if ts_ms - self._last_long_sample_ts_ms >= LONG_SAMPLE_INTERVAL * 1000:
            self._history_long.append({"oi_current": round(new_oi, 4), "timestamp": ts_ms})
            self._last_long_sample_ts_ms = ts_ms
            # Alimentar historia semanal desde la muestra larga
            self._feed_history_week(new_oi, ts_ms)

        hist_short = list(self._history_short)
        hist_long  = list(self._history_long)

        # ── Tendencia 1h: linear regression en últimas 60 entries de history_short ─
        short_window = self._window_by_timestamp(hist_short, ts_ms - _SHORT_WINDOW_TREND_MS, ts_ms)
        short_vals = [h["oi_current"] for h in short_window]
        oi_trend_1h = "flat"
        if len(short_vals) >= 3:
            oi_trend_1h = self._calc_trend(short_vals)

        # ── Tendencia 4h: linear regression en history_long ──────────────────
        long_window = self._window_by_timestamp(hist_long, ts_ms - _LONG_WINDOW_TREND_MS, ts_ms)
        long_vals = [h["oi_current"] for h in long_window]
        oi_trend_4h = "flat"
        if len(long_vals) >= 3:
            oi_trend_4h = self._calc_trend(long_vals)

        day_vals = [h["oi_current"] for h in hist_long]

        # ── Cambios porcentules por timestamp ────────────────────────────────
        target_1h  = ts_ms - 3_600_000
        target_4h  = ts_ms - 4 * 3_600_000
        target_day = ts_ms - 86_400_000

        entry_1h  = self._find_by_timestamp(hist_long, target_1h,  _1H_TOLERANCE_MS)
        entry_4h  = self._find_by_timestamp(hist_long, target_4h,  _4H_TOLERANCE_MS)
        entry_day = self._find_by_timestamp(hist_long, target_day, _DAY_TOLERANCE_MS)

        def _change_pct(ref: dict | None) -> float | None:
            if ref is None or ref["oi_current"] == 0:
                return None
            return round((new_oi - ref["oi_current"]) / ref["oi_current"] * 100, 4)

        oi_change_1h_pct  = _change_pct(entry_1h)
        oi_change_4h_pct  = _change_pct(entry_4h)
        oi_change_day_pct = _change_pct(entry_day)

        # ── Stats 24h desde historia larga ───────────────────────────────────
        oi_high_24h = max(day_vals) if day_vals else new_oi
        oi_low_24h  = min(day_vals) if day_vals else new_oi

        # El OI actual pertenece al rango aun entre muestras de 30 minutos.
        day_min = min(oi_low_24h, new_oi)
        day_max = max(oi_high_24h, new_oi)
        oi_range_24h = day_max - day_min
        oi_percentile_24h = (
            round((new_oi - day_min) / oi_range_24h * 100, 1)
            if oi_range_24h > 0 else 50.0
        )

        # ── Percentil semana ──────────────────────────────────────────────
        week_vals = list(self._history_week)
        oi_percentile_week: float | None = None
        if len(week_vals) >= 10:
            week_min = min(min(week_vals), new_oi)
            week_max = max(max(week_vals), new_oi)
            week_range = week_max - week_min
            if week_range > 0:
                oi_percentile_week = round((new_oi - week_min) / week_range * 100, 1)
            else:
                oi_percentile_week = 50.0

        # ── Divergencia OI vs Precio ──────────────────────────────────────
        oi_divergence = self._calc_divergence(oi_change_1h_pct, ts_ms)

        # ── Flush detection ───────────────────────────────────────────────
        oi_flush = self._calc_flush(new_oi, ts_ms)

        return {
            "oi_current":         round(new_oi, 4),
            "oi_trend_1h":        oi_trend_1h,
            "oi_trend_4h":        oi_trend_4h,
            "oi_change_1h_pct":   oi_change_1h_pct,
            "oi_change_4h_pct":   oi_change_4h_pct,
            "oi_change_day_pct":  oi_change_day_pct,
            "oi_high_24h":        round(oi_high_24h, 4),
            "oi_low_24h":         round(oi_low_24h, 4),
            "oi_percentile_24h":  oi_percentile_24h,
            "oi_percentile_week": oi_percentile_week,
            "oi_divergence":      oi_divergence,
            "oi_flush":           oi_flush,
            "timestamp":          ts_ms,
        }

    def _calc_divergence(self, oi_change_1h_pct: float | None, ts_ms: float) -> dict:
        """Calcula divergencia OI vs Precio.

        Args:
            oi_change_1h_pct: Cambio % del OI en la última hora.
            ts_ms: Timestamp actual en ms.

        Returns:
            Dict con type, signal, oi_change_pct, price_change_pct.
        """
        # Calcular cambio de precio 1h
        price_change_pct: float | None = None
        ref_price_entry = self._find_by_timestamp(
            [h for h in self._history_short if h.get("price") is not None],
            ts_ms - _SHORT_WINDOW_TREND_MS,
            _PRICE_TOLERANCE_MS,
        )
        if ref_price_entry and ref_price_entry.get("price", 0) > 0 and self._current_price > 0:
            price_old = ref_price_entry["price"]
            price_change_pct = round((self._current_price - price_old) / price_old * 100, 4)

        # Determinar tipo de divergencia
        oi_up = oi_change_1h_pct is not None and oi_change_1h_pct > _DIVERGENCE_OI_THRESHOLD_PCT
        oi_down = oi_change_1h_pct is not None and oi_change_1h_pct < -_DIVERGENCE_OI_THRESHOLD_PCT
        price_up = price_change_pct is not None and price_change_pct > _DIVERGENCE_PRICE_THRESHOLD_PCT
        price_down = price_change_pct is not None and price_change_pct < -_DIVERGENCE_PRICE_THRESHOLD_PCT

        if oi_up and price_down:
            div_type = "OI_UP_PRICE_DOWN"
        elif oi_up and price_up:
            div_type = "OI_UP_PRICE_UP"
        elif oi_down and price_up:
            div_type = "OI_DOWN_PRICE_UP"
        elif oi_down and price_down:
            div_type = "OI_DOWN_PRICE_DOWN"
        else:
            div_type = "NEUTRAL"

        # Determinar señal
        signal = "NEUTRAL"
        if div_type == "OI_UP_PRICE_DOWN":
            signal = "SHORT_SQUEEZE_RISK"
        elif div_type == "OI_UP_PRICE_UP":
            signal = "TREND_CONFIRM"
        elif div_type == "OI_DOWN_PRICE_UP":
            signal = "SHORT_COVERING"
        elif div_type == "OI_DOWN_PRICE_DOWN":
            signal = "CAPITULATION"

        return {
            "type":             div_type,
            "signal":           signal,
            "oi_change_pct":    oi_change_1h_pct if oi_change_1h_pct is not None else 0.0,
            "price_change_pct": price_change_pct if price_change_pct is not None else 0.0,
        }

    def _calc_flush(self, current_oi: float, ts_ms: float) -> dict:
        """Detecta liquidation wipeout en los últimos 15 minutos.

        Args:
            current_oi: OI actual.
            ts_ms: Timestamp actual en ms.

        Returns:
            Dict con detected, magnitude_pct, direction, window_minutes.
        """
        hist = list(self._history_short)
        if len(hist) < 2:
            return {
                "detected": False,
                "magnitude_pct": 0.0,
                "direction": None,
                "window_minutes": 0,
            }

        recent = self._window_by_timestamp(hist, ts_ms - (_FLUSH_WINDOW_MINUTES * 60_000), ts_ms)
        if not recent:
            recent = hist[-1:]
        max_oi_entry = max(recent, key=lambda h: h["oi_current"])
        max_oi = max_oi_entry["oi_current"]

        # Calcular drop
        if max_oi > 0:
            drop_pct = (max_oi - current_oi) / max_oi * 100
        else:
            drop_pct = 0.0

        # Detectar flush: drop > 1.5% en ≤ 5 minutos
        if drop_pct > _FLUSH_DROP_THRESHOLD_PCT:
            # Calcular window: tiempo entre max_oi y ahora
            max_ts = max_oi_entry["timestamp"]
            window_ms = ts_ms - max_ts
            window_min = round(window_ms / 60_000)

            if window_min <= _FLUSH_WINDOW_MINUTES:
                # Determinar dirección desde precio
                direction = None
                entry_price = max_oi_entry.get("price")
                if entry_price and self._current_price > 0:
                    if self._current_price < entry_price:
                        direction = "LONG_LIQUIDATION"
                    elif self._current_price > entry_price:
                        direction = "SHORT_LIQUIDATION"

                return {
                    "detected": True,
                    "magnitude_pct": round(drop_pct, 4),
                    "direction": direction,
                    "window_minutes": window_min,
                }

        return {
            "detected": False,
            "magnitude_pct": 0.0,
            "direction": None,
            "window_minutes": 0,
        }

    async def _poll_loop(self) -> None:
        # Seed histórico antes de empezar polling
        try:
            stats = await self.seed_from_history()
            logger.info(
                "OITracker: seed histórico completado — short=%d, long=%d, week=%d",
                stats["short"], stats["long"], stats["week"]
            )
        except Exception as exc:
            logger.warning("OITracker: seed histórico falló: %s (continuando sin seed)", exc)

        logger.info("OITracker: iniciando polling cada %ds", OI_POLL_INTERVAL_S)
        while True:
            # C6: `record_error` se escopea al fallo REST/poll real — un
            # callback downstream (`_on_update`) que lanza NO es un fallo del
            # poller (el REST respondió); se loguea aparte sin inflar la racha.
            try:
                indicators = await self.poll()
            except Exception as exc:
                logger.warning("OITracker poll error: %s", exc)
                self.health.record_error(exc)
            else:
                self.health.record_success()
                if self._on_update:
                    try:
                        await self._on_update(indicators)
                    except Exception as exc:
                        logger.warning("OITracker callback downstream falló: %s", exc)
            await asyncio.sleep(OI_POLL_INTERVAL_S)

    def start_polling(self) -> asyncio.Task:
        self._task = asyncio.create_task(self._poll_loop(), name="oi-tracker-general")
        return self._task

    def get_current(self) -> dict:
        """Retorna los indicadores actuales."""
        return self._last or {
            "oi_current":         0.0,
            "oi_trend_1h":        "flat",
            "oi_trend_4h":        "flat",
            "oi_change_1h_pct":   None,
            "oi_change_4h_pct":   None,
            "oi_change_day_pct":  None,
            "oi_high_24h":        0.0,
            "oi_low_24h":         0.0,
            "oi_percentile_24h":  50.0,
            "oi_percentile_week": None,
            "oi_divergence": {
                "type":             "NEUTRAL",
                "signal":           "NEUTRAL",
                "oi_change_pct":    0.0,
                "price_change_pct": 0.0,
            },
            "oi_flush": {
                "detected":         False,
                "magnitude_pct":    0.0,
                "direction":        None,
                "window_minutes":   0,
            },
            "timestamp":          0,
        }
