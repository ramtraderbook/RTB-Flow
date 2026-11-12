"""LiquidationTracker — Liquidaciones + contexto de squeeze/exhaustion."""

from __future__ import annotations

import logging
import time
from collections import deque
from typing import Any

from backend.config import DELTA_ACCUM_BARS_BY_TF, DELTA_ACCUM_LABEL_BY_TF, TIMEFRAMES

logger = logging.getLogger(__name__)

CASCADE_WINDOW = 60.0  # segundos
CASCADE_MIN_COUNT = 10
WINDOW_SECONDS_BY_TF = {tf: TIMEFRAMES[tf] * DELTA_ACCUM_BARS_BY_TF[tf] for tf in TIMEFRAMES}

# ── Techos de memoria fail-safe de las ventanas temporales ───────────────────
# En TODAS estas ventanas el bound REAL es el cutoff temporal (_prune_cascade /
# _prune_window), que poda ANTES de cada append en add_liquidation (nunca al
# revés — append-then-prune dejaría que, al tocar maxlen, el propio append
# evicte el item más viejo ANTES de que el cutoff pueda correr, silenciando
# eventos aún vigentes). maxlen es solo un techo de memoria contra un feed con
# timestamps estancados (que dejaría al cutoff sin podar — la única forma real
# de llegar a maxlen). Se derivan del throttle de Binance: el stream
# `<symbol>@forceOrder` empuja como máximo 1 liquidación por símbolo cada
# 1000ms → ≤ N eventos en una ventana de N segundos.
#
# Cascada (60s): ≤ ~60 eventos → 500 deja >8× de margen (ya era seguro).
CASCADE_WINDOW_MAXLEN = 500
# Ventana por TF: ≤ window_seconds eventos; ×2 de margen. El cap viejo fijo de
# 5.000 TRUNCABA las ventanas largas (1h=1d→86.400s, 4h=7d→604.800s,
# 1D=30d→2,59M s de capacidad): con >5.000 liquidaciones DENTRO de la ventana,
# los eventos más viejos-pero-vigentes se caían y subcontaban total_count/
# value_usd/percentiles/severidad — bug de correctitud, no solo memoria.
#
# Memoria worst-case (HONESTO, no redondeado): WINDOW_MAXLEN_BY_TF["1D"] =
# 2_592_000s (30d) × 2 = 5_184_000 entries. Sumado a los otros 4 TFs
# (57_600 + 115_200 + 172_800 + 1_209_600 + 5_184_000 = 6_739_200 ≈ 6.7M
# entries), cada uno un dict `enriched` COPIADO por TF (`dict(enriched)` en
# add_liquidation, no comparten identidad) → multi-GB en el caso worst-case.
# Ese worst-case SOLO es alcanzable bajo un feed de timestamps estancado (el
# cutoff deja de podar porque `now_ts_s` no avanza) — a la cadencia real del
# throttle Binance (1 evento/s), llenar el maxlen de 1D (5_184_000 entries)
# tomaría ~5_184_000s ≈ 60 días de stream estancado sostenido. Correctitud del
# cutoff pesa más que el bound de memoria: un cap fijo tipo
# min(window_s*2, 100_000) truncaría el caso 1D real, donde hasta 2,59M eventos
# caben legítimamente en ventana (30 días × 1 evento/s).
WINDOW_MAXLEN_BY_TF = {tf: WINDOW_SECONDS_BY_TF[tf] * 2 for tf in TIMEFRAMES}
MIN_BARS_FOR_PRELIMINARY = 1
MIN_BARS_FOR_MATURE = 5
MIN_EVENTS_FOR_PRELIMINARY = 2
MIN_EVENTS_FOR_MATURE = 3


def _percentile_rank(value: float, history: list[float]) -> float:
    """Percentil rank-based (0-100) robusto contra outliers."""
    if not history:
        return 0.0
    return (sum(1 for item in history if item < value) / len(history)) * 100.0


def _dominant_side(long_value: float, short_value: float) -> str:
    """Clasifica el lado dominante por valor liquidado."""
    if long_value > short_value * 1.5:
        return "LONGS"
    if short_value > long_value * 1.5:
        return "SHORTS"
    return "BALANCED"


def _signal_from_dominant(dominant: str) -> str:
    """Convierte la dominancia en señal interpretables para el frontend."""
    if dominant == "LONGS":
        return "LONG_SQUEEZE"
    if dominant == "SHORTS":
        return "SHORT_SQUEEZE"
    return "BALANCED"


def _readiness_from_history(bars_history: int, total_count: int) -> str:
    """Clasifica la madurez del timeframe según barras cerradas y eventos observados."""
    if bars_history < MIN_BARS_FOR_PRELIMINARY or total_count < MIN_EVENTS_FOR_PRELIMINARY:
        return "warming_up"
    if bars_history < MIN_BARS_FOR_MATURE or total_count < MIN_EVENTS_FOR_MATURE:
        return "preliminary"
    return "mature"


def _confidence_score(bars_history: int, total_count: int, hist_len: int) -> float:
    """Calcula una confianza 0-100 a partir de historia cerrada y eventos."""
    if bars_history < MIN_BARS_FOR_PRELIMINARY or total_count < MIN_EVENTS_FOR_PRELIMINARY:
        return 0.0
    bars_component = min(bars_history / MIN_BARS_FOR_MATURE, 1.0)
    count_component = min(total_count / MIN_EVENTS_FOR_MATURE, 1.0)
    baseline_component = min(hist_len / MIN_BARS_FOR_MATURE, 1.0)
    score = (0.5 * bars_component) + (0.35 * count_component) + (0.15 * baseline_component)
    return round(score * 100.0, 1)


def _gated_label(value: str, readiness: str) -> str:
    """Oculta interpretaciones fuertes hasta que el TF madura."""
    if readiness == "mature":
        return value
    return "BALANCED" if value in {"LONG_SQUEEZE", "SHORT_SQUEEZE"} else value


def _severity_from_score(
    score: float,
    has_history: bool,
    readiness: str,
    total_count: int = 0,
    total_value_usd: float = 0.0,
    cascade_active: bool = False,
    ) -> str:
    """Escala de severidad basada en percentiles del historial."""
    if total_count <= 0 and total_value_usd <= 0:
        return "WARMING_UP"
    if readiness == "warming_up":
        return "WARMING_UP"
    if readiness == "preliminary":
        return "LOW"
    if not has_history:
        if cascade_active or total_count >= 10:
            return "EXTREME"
        if total_count >= 5:
            return "HIGH"
        if total_count >= 2:
            return "NORMAL"
        return "LOW"
    if score >= 90:
        return "EXTREME"
    if score >= 75:
        return "HIGH"
    if score >= 50:
        return "NORMAL"
    return "LOW"


def _price_direction(open_price: float, close_price: float) -> str:
    """Dirección de la vela cerrada."""
    if close_price > open_price:
        return "UP"
    if close_price < open_price:
        return "DOWN"
    return "FLAT"


def _context_from_price(dominant: str, price_dir: str) -> str:
    """Contexto de la liquidación según lado dominante y dirección de precio."""
    if dominant == "LONGS":
        if price_dir == "DOWN":
            return "CONTINUATION"
        if price_dir == "UP":
            return "EXHAUSTION"
    elif dominant == "SHORTS":
        if price_dir == "UP":
            return "CONTINUATION"
        if price_dir == "DOWN":
            return "EXHAUSTION"
    return "NEUTRAL"


class LiquidationTracker:
    """Liquidaciones forzadas + detección de cascadas + contexto multi-TF.

    El tracker mantiene:
    - un feed reciente de eventos (`liq_recent_list`);
    - una ventana temporal por timeframe alineada al horizonte operativo;
    - un historial de barras cerradas por timeframe para clasificar severidad;
    - una ventana corta de 60s para detectar cascadas.
    """

    def __init__(self) -> None:
        self._liqs: deque[dict[str, Any]] = deque(maxlen=200)
        self._recent: deque[dict[str, Any]] = deque(maxlen=50)
        self._cascade_window: deque[dict[str, Any]] = deque(maxlen=CASCADE_WINDOW_MAXLEN)  # bound real = cutoff 60s

        self._period: dict[str, dict[str, Any]] = {
            tf: self._empty_period(tf) for tf in TIMEFRAMES
        }
        self._last_closed: dict[str, dict[str, Any]] = {
            tf: self._empty_snapshot(tf) for tf in TIMEFRAMES
        }
        self._history: dict[str, deque[dict[str, Any]]] = {
            tf: deque(maxlen=DELTA_ACCUM_BARS_BY_TF[tf]) for tf in TIMEFRAMES
        }
        self._last_event_ts_s: float = 0.0

        # One-shot (no wall-clock, no per-event spam) visibility flags: se
        # activan la primera vez que cada ventana llega a maxlen tras un
        # append, para que una truncación silenciosa del feed estancado nunca
        # pase desapercibida. No afectan valores publicados.
        self._cascade_window_maxlen_warned: bool = False
        self._window_maxlen_warned: dict[str, bool] = {tf: False for tf in TIMEFRAMES}

    def _empty_period(self, timeframe: str) -> dict[str, Any]:
        return {
            "timeframe": timeframe,
            "window_label": DELTA_ACCUM_LABEL_BY_TF[timeframe],
            "window_seconds": WINDOW_SECONDS_BY_TF[timeframe],
            "long_vol": 0.0,
            "short_vol": 0.0,
            "long_count": 0,
            "short_count": 0,
            "long_value_usd": 0.0,
            "short_value_usd": 0.0,
            "events": 0,
            "open_price": 0.0,
            "close_price": 0.0,
            "high_price": 0.0,
            "low_price": 0.0,
            "first_ts": 0,
            "last_ts": 0,
        }

    def _empty_snapshot(self, timeframe: str) -> dict[str, Any]:
        base = self._empty_period(timeframe)
        return {
            **base,
            "total_volume": 0.0,
            "total_count": 0,
            "total_value_usd": 0.0,
            "imbalance_pct": 0.0,
            "dominant": "BALANCED",
            "raw_dominant": "BALANCED",
            "signal": "BALANCED",
            "raw_signal": "BALANCED",
            "severity": "WARMING_UP",
            "above_avg": False,
            "context": "NEUTRAL",
            "raw_context": "NEUTRAL",
            "readiness": "warming_up",
            "confidence_score": 0.0,
            "price_direction": "FLAT",
            "bar_range_pct": 0.0,
            "events_per_min": 0.0,
            "bars_history": 0,
            "percentile_ready": False,
            "value_percentile": None,
            "count_percentile": None,
        }

    def _warn_cascade_window_maxlen_once(self) -> None:
        """One-shot WARNING the first time `_cascade_window` hits maxlen.

        Only reachable under a pathologically stalled-timestamp feed (see
        derivation above CASCADE_WINDOW_MAXLEN) — must be observable, not
        silent. Emitted once per tracker lifetime, no wall-clock, does not
        affect published values.
        """
        if self._cascade_window_maxlen_warned:
            return
        self._cascade_window_maxlen_warned = True
        logger.warning(
            "LiquidationTracker: _cascade_window reached maxlen=%d — events "
            "older than the newest %d may have been evicted before the 60s "
            "cutoff could prune them (stalled-timestamp feed?).",
            CASCADE_WINDOW_MAXLEN, CASCADE_WINDOW_MAXLEN,
        )

    def _warn_window_maxlen_once(self, timeframe: str) -> None:
        """One-shot WARNING the first time a per-TF window hits maxlen.

        Only reachable under a pathologically stalled-timestamp feed — see
        the memory worst-case derivation above WINDOW_MAXLEN_BY_TF. Emitted
        once per (tracker, timeframe), no wall-clock, does not affect
        published values.
        """
        if self._window_maxlen_warned.get(timeframe):
            return
        self._window_maxlen_warned[timeframe] = True
        maxlen = WINDOW_MAXLEN_BY_TF[timeframe]
        logger.warning(
            "LiquidationTracker: window for tf=%s reached maxlen=%d — events "
            "older than the newest %d may have been evicted before the "
            "%.0fs cutoff could prune them (stalled-timestamp feed?).",
            timeframe, maxlen, maxlen, WINDOW_SECONDS_BY_TF[timeframe],
        )

    def _prune_cascade(self, now_ts_s: float) -> None:
        cutoff = now_ts_s - CASCADE_WINDOW
        while self._cascade_window and self._cascade_window[0]["timestamp_s"] < cutoff:
            self._cascade_window.popleft()

    def _prune_window(self, timeframe: str, now_ts_s: float) -> None:
        cutoff = now_ts_s - WINDOW_SECONDS_BY_TF[timeframe]
        window = self._period_window(timeframe)
        while window and window[0]["timestamp_s"] < cutoff:
            window.popleft()

    def _period_window(self, timeframe: str) -> deque[dict[str, Any]]:
        if not hasattr(self, "_windows"):
            # bound real = cutoff temporal por TF (_prune_window); ver WINDOW_MAXLEN_BY_TF
            self._windows: dict[str, deque[dict[str, Any]]] = {
                tf: deque(maxlen=WINDOW_MAXLEN_BY_TF[tf]) for tf in TIMEFRAMES
            }
        return self._windows[timeframe]

    def _window_snapshot(self, timeframe: str, *, now_ts_s: float | None = None) -> dict[str, Any]:
        """Calcula la foto activa del timeframe usando la ventana temporal."""
        if now_ts_s is None:
            now_ts_s = self._last_event_ts_s
        self._prune_window(timeframe, now_ts_s)

        window = list(self._period_window(timeframe))
        long_volume = sum(item["quantity"] for item in window if item["liq_type"] == "LONG")
        short_volume = sum(item["quantity"] for item in window if item["liq_type"] == "SHORT")
        long_count = sum(1 for item in window if item["liq_type"] == "LONG")
        short_count = sum(1 for item in window if item["liq_type"] == "SHORT")
        long_value_usd = sum(item["value_usd"] for item in window if item["liq_type"] == "LONG")
        short_value_usd = sum(item["value_usd"] for item in window if item["liq_type"] == "SHORT")

        total_volume = long_volume + short_volume
        total_count = long_count + short_count
        total_value_usd = long_value_usd + short_value_usd
        dominant = _dominant_side(long_value_usd, short_value_usd)
        raw_signal = _signal_from_dominant(dominant)

        if total_value_usd > 0:
            imbalance_pct = ((short_value_usd - long_value_usd) / total_value_usd) * 100.0
        else:
            imbalance_pct = 0.0

        hist = list(self._history[timeframe])
        hist_values = [item["total_value_usd"] for item in hist]
        hist_counts = [item["total_count"] for item in hist]
        value_pct = _percentile_rank(total_value_usd, hist_values)
        count_pct = _percentile_rank(total_count, hist_counts)
        score = max(value_pct, count_pct)
        readiness = _readiness_from_history(len(hist), total_count)
        confidence_score = _confidence_score(len(hist), total_count, len(hist))
        percentile_ready = readiness == "mature"
        severity = _severity_from_score(
            score,
            has_history=len(hist) >= MIN_BARS_FOR_MATURE,
            readiness=readiness,
            total_count=total_count,
            total_value_usd=total_value_usd,
        )

        avg_value = sum(hist_values[-5:]) / min(len(hist_values), 5) if hist_values else 0.0
        above_avg = bool(percentile_ready and avg_value > 0 and total_value_usd > avg_value * 1.5)

        open_price = float(self._last_closed[timeframe].get("open_price") or 0.0)
        close_price = float(self._last_closed[timeframe].get("close_price") or 0.0)
        if not open_price and window:
            open_price = float(window[0].get("price", 0.0) or 0.0)
        if not close_price and window:
            close_price = float(window[-1].get("price", 0.0) or 0.0)

        price_dir = _price_direction(open_price, close_price) if open_price > 0 and close_price > 0 else "FLAT"
        raw_context = _context_from_price(dominant, price_dir)
        gated_dominant = dominant if readiness == "mature" else "BALANCED"
        gated_signal = _gated_label(raw_signal, readiness)
        context = raw_context if readiness == "mature" else "NEUTRAL"

        bar_range_pct = abs(close_price - open_price) / open_price * 100.0 if open_price > 0 and close_price > 0 else 0.0
        duration_s = WINDOW_SECONDS_BY_TF[timeframe]
        events_per_min = total_count / (duration_s / 60.0) if duration_s > 0 else 0.0

        snapshot = {
            "timeframe": timeframe,
            "window_label": DELTA_ACCUM_LABEL_BY_TF[timeframe],
            "window_seconds": WINDOW_SECONDS_BY_TF[timeframe],
            "bars_history": len(hist),
            "readiness": readiness,
            "confidence_score": confidence_score,
            "long_volume": round(long_volume, 6),
            "short_volume": round(short_volume, 6),
            "long_count": long_count,
            "short_count": short_count,
            "long_value_usd": round(long_value_usd, 2),
            "short_value_usd": round(short_value_usd, 2),
            "total_volume": round(total_volume, 6),
            "total_count": total_count,
            "total_value_usd": round(total_value_usd, 2),
            "imbalance_pct": round(imbalance_pct, 2),
            "dominant": gated_dominant,
            "raw_dominant": dominant,
            "signal": gated_signal,
            "raw_signal": raw_signal,
            "severity": severity,
            "above_avg": above_avg,
            "context": context,
            "raw_context": raw_context,
            "price_direction": price_dir,
            "bar_range_pct": round(bar_range_pct, 3),
            "events_per_min": round(events_per_min, 2),
            "percentile_ready": percentile_ready,
            "value_percentile": round(value_pct, 1) if percentile_ready else None,
            "count_percentile": round(count_pct, 1) if percentile_ready else None,
        }

        self._last_closed[timeframe] = snapshot
        return snapshot

    def add_liquidation(self, data: dict[str, Any]) -> None:
        """Registra una liquidación forzada del stream forceOrder."""
        qty = float(data.get("quantity", 0.0) or 0.0)
        price = float(data.get("price", 0.0) or 0.0)
        ts = int(data.get("timestamp", 0) or 0)
        ts_s = ts / 1000.0 if ts > 1e10 else float(ts or self._last_event_ts_s or 0.0)
        side = str(data.get("side", "SELL") or "SELL").upper()

        liq_type = "SHORT" if side == "BUY" else "LONG"
        value_usd = qty * price

        enriched: dict[str, Any] = {
            "timestamp": ts,
            "timestamp_s": ts_s,
            "price": price,
            "quantity": qty,
            "side": side,
            "liq_type": liq_type,
            "pressure": "BULLISH" if liq_type == "SHORT" else "BEARISH",
            "signal": "SHORT_SQUEEZE" if liq_type == "SHORT" else "LONG_SQUEEZE",
            "raw_signal": "SHORT_SQUEEZE" if liq_type == "SHORT" else "LONG_SQUEEZE",
            "value_usd": value_usd,
        }
        self._last_event_ts_s = ts_s

        self._liqs.append(enriched)
        self._recent.append(enriched)

        for tf in TIMEFRAMES:
            period = self._period[tf]
            if period["events"] == 0:
                period["open_price"] = price
                period["high_price"] = price
                period["low_price"] = price
                period["first_ts"] = ts

            period["close_price"] = price
            period["high_price"] = price if period["high_price"] == 0 else max(period["high_price"], price)
            period["low_price"] = price if period["low_price"] == 0 else min(period["low_price"], price)
            period["last_ts"] = ts
            period["events"] += 1

            if liq_type == "LONG":
                period["long_vol"] += qty
                period["long_count"] += 1
                period["long_value_usd"] += value_usd
            else:
                period["short_vol"] += qty
                period["short_count"] += 1
                period["short_value_usd"] += value_usd

        # Poda ANTES de append (no al revés) — ver comentario de
        # WINDOW_MAXLEN_BY_TF / CASCADE_WINDOW_MAXLEN arriba: con
        # append-then-prune, al tocar maxlen el propio append evictúa el item
        # más viejo ANTES de que el cutoff temporal pueda correr, silenciando
        # eventos aún dentro de la ventana. Podar primero con el cutoff
        # derivado del evento nuevo produce el mismo contenido que
        # append-then-prune en todo caso donde maxlen no evictúa, y es
        # estrictamente correcto en el caso límite donde sí evictúa.
        self._prune_cascade(ts_s)
        self._cascade_window.append({"timestamp_s": ts_s, "liq_type": liq_type, "quantity": qty, "value_usd": value_usd})
        if len(self._cascade_window) == self._cascade_window.maxlen:
            self._warn_cascade_window_maxlen_once()
        cascade = self.detect_cascade(ts_s)
        enriched.update(
            {
                "cascade_active": cascade["active"],
                "cascade_direction": cascade["direction"],
                "cascade_count": cascade["count"],
                "cascade_volume": cascade["volume"],
            }
        )

        for tf in TIMEFRAMES:
            # Poda ANTES de append — misma razón que _cascade_window arriba.
            self._prune_window(tf, ts_s)
            window = self._period_window(tf)
            window.append(dict(enriched))
            if len(window) == window.maxlen:
                self._warn_window_maxlen_once(tf)

        feed_summary = self.get_summary("5m")
        enriched.update(
            {
                "readiness": feed_summary["readiness"],
                "confidence_score": feed_summary["confidence_score"],
                "summary_dominant": feed_summary["raw_dominant"],
                "summary_signal": feed_summary["signal"],
                "summary_context": feed_summary["context"],
                "summary_severity": feed_summary["severity"],
                "summary_imbalance_pct": feed_summary["imbalance_pct"],
                "summary_window_label": feed_summary["window_label"],
                "summary_total_count": feed_summary["total_count"],
                "summary_total_value_usd": feed_summary["total_value_usd"],
            }
        )

    def _finalize_period(self, timeframe: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
        """Cierra el periodo actual y guarda el snapshot en el historial."""
        period = self._period[timeframe]
        open_price = float((data or {}).get("open") or period["open_price"] or (data or {}).get("vwap") or 0.0)
        close_price = float((data or {}).get("close") or period["close_price"] or (data or {}).get("vwap") or 0.0)
        high_price = float(period["high_price"] or max(open_price, close_price))
        low_price = float(period["low_price"] or min(open_price, close_price))

        total_volume = period["long_vol"] + period["short_vol"]
        total_count = period["long_count"] + period["short_count"]
        total_value_usd = period["long_value_usd"] + period["short_value_usd"]
        dominant = _dominant_side(period["long_value_usd"], period["short_value_usd"])
        raw_signal = _signal_from_dominant(dominant)
        if total_value_usd > 0:
            imbalance_pct = ((period["short_value_usd"] - period["long_value_usd"]) / total_value_usd) * 100.0
        else:
            imbalance_pct = 0.0

        hist = list(self._history[timeframe])
        hist_values = [item["total_value_usd"] for item in hist]
        hist_counts = [item["total_count"] for item in hist]
        value_pct = _percentile_rank(total_value_usd, hist_values)
        count_pct = _percentile_rank(total_count, hist_counts)
        score = max(value_pct, count_pct)
        readiness = _readiness_from_history(len(hist), total_count)
        confidence_score = _confidence_score(len(hist), total_count, len(hist))
        percentile_ready = readiness == "mature"
        severity = _severity_from_score(
            score,
            has_history=len(hist) >= MIN_BARS_FOR_MATURE,
            readiness=readiness,
            total_count=total_count,
            total_value_usd=total_value_usd,
        )

        avg_value = sum(hist_values[-5:]) / min(len(hist_values), 5) if hist_values else 0.0
        above_avg = bool(percentile_ready and avg_value > 0 and total_value_usd > avg_value * 1.5)
        price_dir = _price_direction(open_price, close_price) if open_price > 0 and close_price > 0 else "FLAT"
        raw_context = _context_from_price(dominant, price_dir)
        gated_dominant = dominant if readiness == "mature" else "BALANCED"
        gated_signal = _gated_label(raw_signal, readiness)
        context = raw_context if readiness == "mature" else "NEUTRAL"

        duration_s = (
            max((period["last_ts"] - period["first_ts"]), 0) / 1000.0
            if period["first_ts"] and period["last_ts"]
            else WINDOW_SECONDS_BY_TF[timeframe]
        )
        events_per_min = total_count / (duration_s / 60.0) if duration_s > 0 else 0.0
        bar_range_pct = abs(close_price - open_price) / open_price * 100.0 if open_price > 0 and close_price > 0 else 0.0

        snapshot = {
            "timeframe": timeframe,
            "window_label": DELTA_ACCUM_LABEL_BY_TF[timeframe],
            "window_seconds": WINDOW_SECONDS_BY_TF[timeframe],
            "long_vol": round(period["long_vol"], 6),
            "short_vol": round(period["short_vol"], 6),
            "long_count": period["long_count"],
            "short_count": period["short_count"],
            "long_value_usd": round(period["long_value_usd"], 2),
            "short_value_usd": round(period["short_value_usd"], 2),
            "events": period["events"],
            "open_price": round(open_price, 2),
            "close_price": round(close_price, 2),
            "high_price": round(high_price, 2),
            "low_price": round(low_price, 2),
            "total_volume": round(total_volume, 6),
            "total_count": total_count,
            "total_value_usd": round(total_value_usd, 2),
            "imbalance_pct": round(imbalance_pct, 2),
            "dominant": gated_dominant,
            "raw_dominant": dominant,
            "signal": gated_signal,
            "raw_signal": raw_signal,
            "severity": severity,
            "above_avg": above_avg,
            "context": context,
            "raw_context": raw_context,
            "price_direction": price_dir,
            "bar_range_pct": round(bar_range_pct, 3),
            "events_per_min": round(events_per_min, 2),
            "bars_history": len(hist),
            "readiness": readiness,
            "confidence_score": confidence_score,
            "percentile_ready": percentile_ready,
            "value_percentile": round(value_pct, 1) if percentile_ready else None,
            "count_percentile": round(count_pct, 1) if percentile_ready else None,
        }

        self._history[timeframe].append(snapshot)
        self._last_closed[timeframe] = snapshot
        self._period[timeframe] = self._empty_period(timeframe)
        return snapshot

    def close_period(self, timeframe: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
        """Cierra un periodo del timeframe y devuelve el snapshot final."""
        return self._finalize_period(timeframe, data)

    def detect_cascade(self, now_ts_s: float | None = None) -> dict[str, Any]:
        """Detecta cascada de liquidaciones en la ventana corta de 60s."""
        if now_ts_s is None:
            now_ts_s = self._last_event_ts_s
        self._prune_cascade(now_ts_s)

        window = list(self._cascade_window)
        long_liqs = [item for item in window if item["liq_type"] == "LONG"]
        short_liqs = [item for item in window if item["liq_type"] == "SHORT"]

        if len(long_liqs) >= CASCADE_MIN_COUNT or len(short_liqs) >= CASCADE_MIN_COUNT:
            if len(long_liqs) > len(short_liqs):
                direction = "LONG_LIQUIDATION"
                relevant = long_liqs
            elif len(short_liqs) > len(long_liqs):
                direction = "SHORT_LIQUIDATION"
                relevant = short_liqs
            else:
                long_value = sum(item["value_usd"] for item in long_liqs)
                short_value = sum(item["value_usd"] for item in short_liqs)
                if long_value >= short_value:
                    direction = "LONG_LIQUIDATION"
                    relevant = long_liqs
                else:
                    direction = "SHORT_LIQUIDATION"
                    relevant = short_liqs

            return {
                "active": True,
                "direction": direction,
                "volume": round(sum(item["quantity"] for item in relevant), 6),
                "count": len(relevant),
            }

        return {"active": False, "direction": None, "volume": 0.0, "count": 0}

    def get_all_indicators(self, now_ts_s: float | None = None) -> dict[str, Any]:
        """Retorna el estado más reciente de liquidaciones por timeframe."""
        cascade = self.detect_cascade(now_ts_s)
        result: dict[str, Any] = {
            "liq_cascade_active": cascade["active"],
            "liq_cascade_direction": cascade["direction"],
            "liq_cascade_volume": cascade["volume"],
            "liq_cascade_count": cascade["count"],
            "liq_recent_list": list(self._recent),
        }

        for tf in TIMEFRAMES:
            period = self._period[tf]
            last_closed = self._last_closed[tf]
            if period["events"] > 0:
                total_volume = period["long_vol"] + period["short_vol"]
                total_count = period["long_count"] + period["short_count"]
                total_value_usd = period["long_value_usd"] + period["short_value_usd"]
                dominant = _dominant_side(period["long_value_usd"], period["short_value_usd"])
                raw_signal = _signal_from_dominant(dominant)
                if total_value_usd > 0:
                    imbalance_pct = ((period["short_value_usd"] - period["long_value_usd"]) / total_value_usd) * 100.0
                else:
                    imbalance_pct = 0.0
                price_dir = _price_direction(period["open_price"], period["close_price"])
                raw_context = _context_from_price(dominant, price_dir)
                bar_range_pct = abs(period["close_price"] - period["open_price"]) / period["open_price"] * 100.0 if period["open_price"] > 0 and period["close_price"] > 0 else 0.0
                duration_s = (
                    max((period["last_ts"] - period["first_ts"]), 0) / 1000.0
                    if period["first_ts"] and period["last_ts"]
                    else WINDOW_SECONDS_BY_TF[tf]
                )
                events_per_min = total_count / (duration_s / 60.0) if duration_s > 0 else 0.0
                readiness = _readiness_from_history(len(self._history[tf]), total_count)
                gated_dominant = dominant if readiness == "mature" else "BALANCED"
                gated_signal = _gated_label(raw_signal, readiness)
                gated_context = raw_context if readiness == "mature" else "NEUTRAL"
                snapshot = {
                    **period,
                    "total_volume": total_volume,
                    "total_count": total_count,
                    "total_value_usd": total_value_usd,
                    "imbalance_pct": imbalance_pct,
                    "dominant": gated_dominant,
                    "raw_dominant": dominant,
                    "signal": gated_signal,
                    "raw_signal": raw_signal,
                    "severity": last_closed.get("severity", "WARMING_UP"),
                    "above_avg": last_closed.get("above_avg", False),
                    "context": gated_context,
                    "raw_context": raw_context,
                    "price_direction": price_dir,
                    "bar_range_pct": bar_range_pct,
                    "events_per_min": events_per_min,
                }
            else:
                snapshot = last_closed or self._empty_snapshot(tf)

            hist = list(self._history[tf])
            hist_values = [item["total_value_usd"] for item in hist]
            hist_counts = [item["total_count"] for item in hist]
            total_value_usd = float(snapshot.get("total_value_usd", 0.0) or 0.0)
            total_count = int(snapshot.get("total_count", 0) or 0)
            value_pct = _percentile_rank(total_value_usd, hist_values)
            count_pct = _percentile_rank(total_count, hist_counts)
            score = max(value_pct, count_pct)
            readiness = _readiness_from_history(len(hist), total_count)
            severity = _severity_from_score(
                score,
                has_history=len(hist) >= MIN_BARS_FOR_MATURE,
                readiness=readiness,
                total_count=total_count,
                total_value_usd=total_value_usd,
                cascade_active=cascade["active"],
            )

            avg_value = sum(hist_values[-5:]) / min(len(hist_values), 5) if hist_values else 0.0
            percentile_ready = readiness == "mature"
            above_avg = bool(percentile_ready and avg_value > 0 and total_value_usd > avg_value * 1.5)

            # Mantener compatibilidad con los nombres antiguos y añadir la capa nueva.
            result[f"liq_long_volume_{tf}"] = round(float(snapshot.get("long_vol", snapshot.get("long_volume", 0.0)) or 0.0), 6)
            result[f"liq_short_volume_{tf}"] = round(float(snapshot.get("short_vol", snapshot.get("short_volume", 0.0)) or 0.0), 6)
            result[f"liq_long_count_{tf}"] = int(snapshot.get("long_count", 0) or 0)
            result[f"liq_short_count_{tf}"] = int(snapshot.get("short_count", 0) or 0)
            result[f"liq_long_value_usd_{tf}"] = round(float(snapshot.get("long_value_usd", 0.0) or 0.0), 2)
            result[f"liq_short_value_usd_{tf}"] = round(float(snapshot.get("short_value_usd", 0.0) or 0.0), 2)
            result[f"liq_total_volume_{tf}"] = round(float(snapshot.get("total_volume", 0.0) or 0.0), 6)
            result[f"liq_total_count_{tf}"] = total_count
            result[f"liq_total_value_usd_{tf}"] = round(total_value_usd, 2)
            result[f"liq_imbalance_pct_{tf}"] = round(float(snapshot.get("imbalance_pct", 0.0) or 0.0), 2)
            result[f"liq_readiness_{tf}"] = readiness
            result[f"liq_confidence_score_{tf}"] = round(float(snapshot.get("confidence_score", 0.0) or 0.0), 1)
            result[f"liq_raw_dominant_{tf}"] = snapshot.get("raw_dominant", snapshot.get("dominant", "BALANCED"))
            result[f"liq_raw_signal_{tf}"] = snapshot.get("raw_signal", _signal_from_dominant(str(snapshot.get("raw_dominant", snapshot.get("dominant", "BALANCED")))))
            result[f"liq_raw_context_{tf}"] = snapshot.get("raw_context", "NEUTRAL")
            result[f"liq_dominant_{tf}"] = snapshot.get("dominant", "BALANCED")
            result[f"liq_signal_{tf}"] = snapshot.get("signal", _signal_from_dominant(str(snapshot.get("dominant", "BALANCED"))))
            result[f"liq_severity_{tf}"] = severity
            result[f"liq_context_{tf}"] = snapshot.get("context", "NEUTRAL")
            result[f"liq_price_direction_{tf}"] = snapshot.get("price_direction", "FLAT")
            result[f"liq_bar_range_pct_{tf}"] = round(float(snapshot.get("bar_range_pct", 0.0) or 0.0), 3)
            result[f"liq_events_per_min_{tf}"] = round(float(snapshot.get("events_per_min", 0.0) or 0.0), 2)
            result[f"liq_above_avg_{tf}"] = above_avg
            result[f"liq_history_bars_{tf}"] = len(hist)
            result[f"liq_window_label_{tf}"] = DELTA_ACCUM_LABEL_BY_TF[tf]
            result[f"liq_percentile_ready_{tf}"] = percentile_ready
            result[f"liq_value_percentile_{tf}"] = round(value_pct, 1) if percentile_ready else None
            result[f"liq_count_percentile_{tf}"] = round(count_pct, 1) if percentile_ready else None

        return result

    def reset_daily(self) -> None:
        """No resetea el feed: la historia es rolling por ventana y por barras."""
        return

    def get_summary(self, timeframe: str | None = None) -> dict[str, Any]:
        """Retorna el resumen rolling del timeframe indicado (por defecto 5m)."""
        tf = timeframe or "5m"
        now_ts_s = self._last_event_ts_s
        self._prune_window(tf, now_ts_s)
        summary = self._window_snapshot(tf, now_ts_s=now_ts_s)
        self._last_closed[tf] = summary
        return dict(summary)

    def get_all_summaries(self) -> dict[str, dict[str, Any]]:
        """Retorna el resumen rolling de todos los timeframes."""
        return {tf: dict(self.get_summary(tf)) for tf in TIMEFRAMES}

    def get_recent(self, limit: int = 50) -> list[dict[str, Any]]:
        """Retorna las liquidaciones más recientes, de más reciente a más antigua."""
        items = list(self._recent)
        return list(reversed(items))[:limit]
