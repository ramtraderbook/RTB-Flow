"""Tracker de Funding Rate del stream markPrice."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone


SAMPLE_INTERVAL_S = 1800   # 1 muestra cada 30 minutos
HISTORY_SIZE      = 48     # 48 × 30min = 24h de historia
SETTLEMENT_LOOKBACK = 16   # 16 × 30min ≈ 8h → ciclo de funding previo
TREND_THRESHOLD   = 0.00001  # Δrate mínimo para declarar tendencia (~0.001%)


class FundingTracker:
    """Procesa funding rate del stream markPrice@1s.

    Muestrea cada 30 min para mantener 24h de historia útil.
    El stream llega cada segundo pero el rate cambia lentamente,
    por lo que guardar cada tick produce historia sin valor.
    """

    def __init__(self) -> None:
        self._history: deque[dict] = deque(maxlen=HISTORY_SIZE)
        self._last_sample_ts_s: float = 0.0
        self._last_rate: float = 0.0
        self._last_next_time: int = 0
        self._last_ts_ms: float = 0.0

    def update(self, data: dict) -> dict:
        """Actualiza con datos del markPrice stream y retorna indicadores."""
        rate      = data.get("funding_rate", 0.0)
        next_time = data.get("next_funding_time", 0)
        ts_ms     = data.get("timestamp") or self._last_ts_ms or self._last_next_time or 0.0
        ts_s      = ts_ms / 1000

        self._last_rate      = rate
        self._last_next_time = next_time
        self._last_ts_ms     = ts_ms

        # Guardar muestra cada 30 minutos
        if ts_s - self._last_sample_ts_s >= SAMPLE_INTERVAL_S:
            self._history.append({"rate": rate, "timestamp": ts_ms})
            self._last_sample_ts_s = ts_s

        hist = list(self._history)

        # ── Dirección ──────────────────────────────────────────────────────
        direction = (
            "long_pays"  if rate > 0 else
            "short_pays" if rate < 0 else
            "neutral"
        )

        # ── Countdown próximo funding ───────────────────────────────────────
        now_ms      = ts_ms
        countdown_s = max(0.0, (next_time - now_ms) / 1000) if next_time else 0.0

        # ── Tendencia (primera vs última entrada del historial) ─────────────
        trend = "flat"
        if len(hist) >= 2:
            delta = hist[-1]["rate"] - hist[0]["rate"]
            if delta > TREND_THRESHOLD:
                trend = "rising"
            elif delta < -TREND_THRESHOLD:
                trend = "falling"

        # ── Horas en zona actual (positivo/negativo consecutivo) ────────────
        hours_in_zone = 0.0
        if hist:
            current_sign = 1 if rate >= 0 else -1
            consecutive  = 0
            for entry in reversed(hist):
                entry_sign = 1 if entry["rate"] >= 0 else -1
                if entry_sign == current_sign:
                    consecutive += 1
                else:
                    break
            hours_in_zone = round(consecutive * SAMPLE_INTERVAL_S / 3600, 1)

        # ── Funding del ciclo previo (~8h atrás) ────────────────────────────
        prev_settlement: float | None = None
        if len(hist) >= SETTLEMENT_LOOKBACK:
            prev_settlement = round(hist[-SETTLEMENT_LOOKBACK]["rate"] * 100, 6)

        # ── Promedio del historial disponible (honesto) ──────────────────────
        avg_recent = round(sum(h["rate"] for h in hist) / len(hist) * 100, 6) if hist else 0.0

        return {
            "funding_rate_current":      round(rate * 100, 6),
            "funding_rate_annualized":   round(rate * 3 * 365 * 100, 4),
            "next_funding_time":         next_time,
            "next_funding_countdown_s":  round(countdown_s, 1),
            "funding_direction":         direction,
            "funding_trend":             trend,
            "funding_hours_in_zone":     hours_in_zone,
            "funding_prev_settlement":   prev_settlement,
            "funding_avg_recent":        avg_recent,
            "funding_history": [
                {"rate": round(h["rate"] * 100, 6), "timestamp": h["timestamp"]}
                for h in hist
            ],
        }
