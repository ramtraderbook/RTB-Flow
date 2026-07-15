"""VWAP Multi-Período: semanal (1h), mensual (1h), semestral, anual (1D)."""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from backend_nautilus.indicators.errors import MissingSimTimeError

if TYPE_CHECKING:
    pass  # BinanceRESTClient not available in nautilus context

logger = logging.getLogger(__name__)

_RETRY_COUNT = 3
_RETRY_DELAY = 2.0

# Duration of a 1D bar in ms — used to recover the session day a closed 1D bar's
# data represents from its close-stamp (see on_daily_close() fidelity note).
_ONE_DAY_MS = 86_400_000

# ─── _VwapTapTracker ──────────────────────────────────────────────────────────

_VWAP_TAP_TOLERANCE = 5.0  # $5 (0.5 * 10.0 tick size from VP)


class _VwapTapTracker:
    """Rastrea eventos de tap en niveles VWAP con cooldown por key.

    Mismo patrón que _TapTracker de volume_profile.py.
    """

    def __init__(self) -> None:
        self._last_tap_time: dict[str, float] = {}   # key → timestamp en segundos del último tap
        self._cooldowns: dict[str, int] = {}          # key → cooldown en segundos

    def register_cooldown(self, key: str, cooldown_s: int) -> None:
        """Registra el cooldown para una key dada."""
        self._cooldowns[key] = cooldown_s

    def check_tap(self, key: str, price: float, level: float, tolerance: float, now_s: float) -> bool:
        """Verifica si price acaba de tocar un nivel.

        Returns:
            True si es un tap nuevo (no está en cooldown).
            False si está en cooldown o el precio no tocó el nivel.
        """
        if abs(price - level) > tolerance:
            return False
        last = self._last_tap_time.get(key, 0)
        cooldown = self._cooldowns.get(key, 300)
        if now_s - last < cooldown:
            return False
        self._last_tap_time[key] = now_s
        return True

    def is_active(self, key: str, now_s: float) -> bool:
        """Verifica si un tap está activo (aún dentro de la ventana de cooldown)."""
        last = self._last_tap_time.get(key, 0)
        cooldown = self._cooldowns.get(key, 300)
        return (now_s - last) < cooldown and last > 0


# ─── p1b-vwap-events: reclaim / stretch / slope (weekly, monthly, semiannual,
# annual) ───────────────────────────────────────────────────────────────────
# NOTA: duplicado deliberado del bloque equivalente en vwap.py (session) — sigue
# la convención existente de _VwapTapTracker de este mismo archivo (duplicado,
# no importado), para no acoplar los módulos session/weekly.

_SLOPE_N = 3
_SLOPE_INTERVAL_S = 3600
_SLOPE_FLAT_DEADZONE_BPS = 2.0
_RECLAIM_COOLDOWN_S = 300
# Semiannual/annual reclaim trackers only get a NEW `.update()` call once per
# closed 1D bar (on_daily_close / update_daily), not per-trade like weekly/
# monthly. With the 300s per-trade cooldown, `_ReclaimTracker.get()` returns
# fire_side only for ~5min after that single daily update, then None for the
# remaining ~23h55m — the signal is effectively invisible almost all day.
# Use a 1-day cooldown instead so the reclaim stays visible continuously from
# the triggering daily close until the next one (~24h).
_RECLAIM_COOLDOWN_DAILY_S = 86_400
# Semiannual/annual VWAPs only advance once per closed 1D bar (on_daily_close /
# update_daily), never per-trade like weekly/monthly — so their slope buckets
# use a 1-day unit (matching their own update cadence) instead of the 1h unit
# used by weekly/monthly. Using the 1h unit here would make _slope_trend's
# contiguous-bucket check (newest - oldest == n) permanently unsatisfiable,
# since consecutive daily samples would land ~24 hourly-buckets apart.
_DAILY_SLOPE_INTERVAL_S = 86_400


class _ReclaimTracker:
    """Rastrea cruces de precio sobre/bajo VWAP (crossing-only, sin confirmación
    de cierre de barra).

    Modelada en `_BreakoutTracker` (price_levels.py) pero sin bar-close
    confirmation: cada nueva observación price/vwap decide side de inmediato.
    """

    def __init__(self) -> None:
        self.last_side: str | None = None  # "ABOVE" | "BELOW" | None
        self.fire_side: str | None = None  # "LONG_RECLAIM" | "SHORT_RECLAIM" | None
        self.fire_s: float = float("-inf")

    def update(self, price: float, vwap: float, now_s: float, cooldown_s: float) -> None:
        """Actualiza el estado con una nueva observación price/vwap en sim-time."""
        side = "ABOVE" if price > vwap else "BELOW"
        if self.last_side is None:
            self.last_side = side
            return
        if side != self.last_side:
            candidate = "LONG_RECLAIM" if side == "ABOVE" else "SHORT_RECLAIM"
            if now_s - self.fire_s >= cooldown_s:
                self.fire_side = candidate
                self.fire_s = now_s
            else:
                # Re-cruce dentro del cooldown: no re-dispara pero invalida la
                # señal previa (el precio ya se movió lejos del estado
                # "recién reclaimed").
                self.fire_side = None
        self.last_side = side

    def get(self, now_s: float, cooldown_s: float) -> str | None:
        """Retorna fire_side mientras esté dentro de la ventana de cooldown."""
        if self.fire_side is not None and (now_s - self.fire_s) < cooldown_s:
            return self.fire_side
        return None

    def reset(self) -> None:
        """Limpia last_side y fire state (discontinuidad de VWAP no debe disparar
        cruce fantasma, ni dejar viva una señal fired antes del reset — el nuevo
        período arranca su VWAP desde cero, la señal previa ya no aplica)."""
        self.last_side = None
        self.fire_side = None
        self.fire_s = float("-inf")


def _stretch(price: float, vwap: float | None, sd: float | None) -> str | None:
    """Categoriza la posición del precio respecto a las bandas SD de VWAP.

    price <= 0 means no genuine trade tick has been observed yet (see
    MultiPeriodVWAPCalculator._current_price's 0.0 warmup sentinel) — never
    classify a fabricated price against the bands. Same intent as _deviation()'s
    warmup guard in get_indicators() (which uses `price == 0`); this uses the
    slightly broader `price <= 0` since a negative price is never a real tick.
    """
    if price <= 0 or not vwap or sd is None or sd <= 0:
        return None
    if price > vwap + 2 * sd:
        return "STRETCHED_ABOVE_2SD"
    if price > vwap + sd:
        return "STRETCHED_ABOVE_1SD"
    if price < vwap - 2 * sd:
        return "STRETCHED_BELOW_2SD"
    if price < vwap - sd:
        return "STRETCHED_BELOW_1SD"
    return "NORMAL"


def _slope_trend(buf: deque, n: int, deadzone_bps: float) -> str | None:
    """Clasifica la tendencia de VWAP comparando la muestra actual vs N atrás.

    Args:
        buf: deque de tuplas (bucket, vwap) sampleadas en boundaries sim-time.
        n: cantidad de observaciones de lookback requeridas (buffer debe tener n+1).
        deadzone_bps: umbral en basis points para clasificar como FLAT.
    """
    if len(buf) < n + 1:
        return None
    oldest_bucket = buf[0][0]
    newest_bucket = buf[-1][0]
    if newest_bucket - oldest_bucket != n:
        # Un gap de trades estiró la ventana (o algo la comprimió) — la
        # muestra ya no cubre exactamente N buckets contiguos, no es fiable.
        return None
    oldest_vwap = buf[0][1]
    newest_vwap = buf[-1][1]
    if not oldest_vwap:
        return None
    bps = (newest_vwap - oldest_vwap) / oldest_vwap * 1e4
    if bps > deadzone_bps:
        return "RISING"
    if bps < -deadzone_bps:
        return "FALLING"
    return "FLAT"


class MultiPeriodVWAPCalculator:
    """Calcula VWAPs de largo plazo desde klines históricos de Binance.

    Períodos:
        - Semanal:    últimas 168 velas 1h (~7 días), actualización por trade
        - Mensual:    últimas 720 velas 1h (~30 días), actualización por trade
        - Semestral:  últimas 180 velas 1D, actualización al cierre 1D
        - Anual:      últimas 365 velas 1D, actualización al cierre 1D
    """

    def __init__(self) -> None:
        # Acumulados VWAP semanal (actualizado por trade)
        self._cum_pv_weekly: float = 0.0
        self._cum_v_weekly: float = 0.0
        # Legacy naive accumulator (Sigma p^2*v), kept ONLY for one-shot
        # bootstrap compat (see _bootstrap_trade_M2). It keeps being
        # incremented on every trade in update_with_trade() forever, but is
        # dead weight post-bootstrap — only the West mu/M2 state above is
        # actually consumed by _calc_trade_sd from that point on.
        self._cum_pv2_weekly: float = 0.0
        self._weekly_start: datetime | None = None
        # West's incremental weighted variance state for the weekly period.
        # W == self._cum_v_weekly (both track total qty since the last reset).
        self._weekly_mu: float = 0.0
        self._weekly_M2: float = 0.0

        # Acumulados VWAP mensual (actualizado por trade)
        self._cum_pv_monthly: float = 0.0
        self._cum_v_monthly: float = 0.0
        # Legacy naive accumulator (Sigma p^2*v), kept ONLY for one-shot
        # bootstrap compat (see _bootstrap_trade_M2) — dead weight after
        # bootstrap, same as _cum_pv2_weekly above.
        self._cum_pv2_monthly: float = 0.0
        self._monthly_start: datetime | None = None
        # West's incremental weighted variance state for the monthly period.
        # W == self._cum_v_monthly (both track total qty since the last reset).
        self._monthly_mu: float = 0.0
        self._monthly_M2: float = 0.0

        # Deques para ventana deslizante de klines diarios
        self._klines_semiannual: deque[dict] = deque(maxlen=180)
        self._klines_annual: deque[dict] = deque(maxlen=365)

        # Valores calculados (None = aún no inicializado)
        self.vwap_weekly: float | None = None
        self.vwap_monthly: float | None = None
        self.vwap_semiannual: float | None = None
        self.vwap_annual: float | None = None

        # SD por período (kline-based: calculadas en _calc_deque_with_sd)
        self._sd_semiannual: float = 0.0
        self._sd_annual: float = 0.0
        # SD por período (trade-based: calculadas en update_with_trade / get_indicators)
        self._sd_weekly: float = 0.0
        self._sd_monthly: float = 0.0

        self._initialized_at: datetime | None = None
        self._current_price: float = 0.0

        # Reloj de referencia: actualizado por update_with_trade con sim-time
        # del último trade. Usado por get_indicators para taps en lugar de
        # datetime.now() (que rompía fidelity en backtest porque check_tap
        # usa sim-time pero is_active leía wall-time → mismatch perpetuo).
        self._last_ts_s: float = 0.0
        self._weekly_period: tuple[int, int] | None = None
        self._monthly_period: tuple[int, int] | None = None
        self._semiannual_period: tuple[int, int] | None = None
        self._annual_period: int | None = None
        self._next_weekly_reset_ms: int = 0
        self._next_monthly_reset_ms: int = 0

        # Tap tracker para niveles VWAP multiperíodo (cooldown 300s = 5 min)
        self._tap = _VwapTapTracker()
        self._tap.register_cooldown("vwap_weekly", 300)
        self._tap.register_cooldown("vwap_monthly", 300)
        self._tap.register_cooldown("vwap_semiannual", 300)
        self._tap.register_cooldown("vwap_annual", 300)
        # SD bands - weekly
        self._tap.register_cooldown("vwap_weekly_1sd_upper", 300)
        self._tap.register_cooldown("vwap_weekly_1sd_lower", 300)
        self._tap.register_cooldown("vwap_weekly_2sd_upper", 300)
        self._tap.register_cooldown("vwap_weekly_2sd_lower", 300)
        # SD bands - monthly
        self._tap.register_cooldown("vwap_monthly_1sd_upper", 300)
        self._tap.register_cooldown("vwap_monthly_1sd_lower", 300)
        self._tap.register_cooldown("vwap_monthly_2sd_upper", 300)
        self._tap.register_cooldown("vwap_monthly_2sd_lower", 300)
        # SD bands - semiannual
        self._tap.register_cooldown("vwap_semiannual_1sd_upper", 300)
        self._tap.register_cooldown("vwap_semiannual_1sd_lower", 300)
        self._tap.register_cooldown("vwap_semiannual_2sd_upper", 300)
        self._tap.register_cooldown("vwap_semiannual_2sd_lower", 300)
        # SD bands - annual
        self._tap.register_cooldown("vwap_annual_1sd_upper", 300)
        self._tap.register_cooldown("vwap_annual_1sd_lower", 300)
        self._tap.register_cooldown("vwap_annual_2sd_upper", 300)
        self._tap.register_cooldown("vwap_annual_2sd_lower", 300)

        # p1b-vwap-events: reclaim / slope state (weekly + monthly/semiannual/
        # annual; sim-time only)
        self._weekly_reclaim = _ReclaimTracker()
        self._weekly_slope_buf: deque = deque(maxlen=_SLOPE_N + 1)
        self._weekly_slope_last_bucket: int | None = None

        self._monthly_reclaim = _ReclaimTracker()
        self._monthly_slope_buf: deque = deque(maxlen=_SLOPE_N + 1)
        self._monthly_slope_last_bucket: int | None = None

        self._semiannual_reclaim = _ReclaimTracker()
        self._semiannual_slope_buf: deque = deque(maxlen=_SLOPE_N + 1)
        self._semiannual_slope_last_bucket: int | None = None

        self._annual_reclaim = _ReclaimTracker()
        self._annual_slope_buf: deque = deque(maxlen=_SLOPE_N + 1)
        self._annual_slope_last_bucket: int | None = None

    @staticmethod
    def _week_key(dt: datetime) -> tuple[int, int]:
        iso = dt.isocalendar()
        return iso.year, iso.week

    @staticmethod
    def _month_key(dt: datetime) -> tuple[int, int]:
        return dt.year, dt.month

    @staticmethod
    def _halfyear_key(dt: datetime) -> tuple[int, int]:
        return dt.year, 1 if dt.month <= 6 else 2

    @staticmethod
    def _week_start(dt: datetime) -> datetime:
        midnight = dt.replace(hour=0, minute=0, second=0, microsecond=0)
        return midnight - timedelta(days=dt.weekday())

    @staticmethod
    def _month_start(dt: datetime) -> datetime:
        return dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    def _reset_weekly(self, dt: datetime) -> None:
        self._cum_pv_weekly = 0.0
        self._cum_v_weekly = 0.0
        self._cum_pv2_weekly = 0.0
        self._weekly_mu = 0.0
        self._weekly_M2 = 0.0
        self.vwap_weekly = None
        self._weekly_start = self._week_start(dt)
        self._weekly_period = self._week_key(dt)
        self._next_weekly_reset_ms = int((self._weekly_start + timedelta(days=7)).timestamp() * 1000)
        self._weekly_reclaim.reset()
        self._weekly_slope_buf.clear()
        self._weekly_slope_last_bucket = None

    def _reset_monthly(self, dt: datetime) -> None:
        self._cum_pv_monthly = 0.0
        self._cum_v_monthly = 0.0
        self._cum_pv2_monthly = 0.0
        self._monthly_mu = 0.0
        self._monthly_M2 = 0.0
        self.vwap_monthly = None
        self._monthly_start = self._month_start(dt)
        self._monthly_period = self._month_key(dt)
        if self._monthly_start.month == 12:
            next_month = self._monthly_start.replace(year=self._monthly_start.year + 1, month=1)
        else:
            next_month = self._monthly_start.replace(month=self._monthly_start.month + 1)
        self._next_monthly_reset_ms = int(next_month.timestamp() * 1000)
        self._monthly_reclaim.reset()
        self._monthly_slope_buf.clear()
        self._monthly_slope_last_bucket = None

    async def initialize(self, rest_client) -> None:
        """Carga datos históricos y calcula VWAPs iniciales.

        Args:
            rest_client: Cliente REST de Binance ya inicializado.
        """
        # VWAPs semanales y mensuales desde 720 klines 1h
        try:
            raw_1h = await self._fetch_with_retry(rest_client, "1h", 720)
            if raw_1h:
                anchor_dt = datetime.fromtimestamp(float(raw_1h[-1][0]) / 1000, tz=timezone.utc)
                weekly_key = self._week_key(anchor_dt)
                monthly_key = self._month_key(anchor_dt)
                weekly_klines = [k for k in raw_1h if self._week_key(datetime.fromtimestamp(float(k[0]) / 1000, tz=timezone.utc)) == weekly_key]
                pv_w = sum(
                    (float(k[2]) + float(k[3]) + float(k[4])) / 3 * float(k[5])
                    for k in weekly_klines
                )
                v_w = sum(float(k[5]) for k in weekly_klines)
                pv2_w = sum(
                    ((float(k[2]) + float(k[3]) + float(k[4])) / 3) ** 2 * float(k[5])
                    for k in weekly_klines
                )
                if v_w > 0:
                    self._cum_pv_weekly = pv_w
                    self._cum_v_weekly = v_w
                    self._cum_pv2_weekly = pv2_w
                    self.vwap_weekly = round(pv_w / v_w, 2)
                    self._reset_weekly(anchor_dt)
                    self.vwap_weekly = round(pv_w / v_w, 2)
                    self._cum_pv_weekly = pv_w
                    self._cum_v_weekly = v_w
                    self._cum_pv2_weekly = pv2_w

                monthly_klines = [k for k in raw_1h if self._month_key(datetime.fromtimestamp(float(k[0]) / 1000, tz=timezone.utc)) == monthly_key]
                pv_m = sum(
                    (float(k[2]) + float(k[3]) + float(k[4])) / 3 * float(k[5])
                    for k in monthly_klines
                )
                v_m = sum(float(k[5]) for k in monthly_klines)
                pv2_m = sum(
                    ((float(k[2]) + float(k[3]) + float(k[4])) / 3) ** 2 * float(k[5])
                    for k in monthly_klines
                )
                if v_m > 0:
                    self._cum_pv_monthly = pv_m
                    self._cum_v_monthly = v_m
                    self._cum_pv2_monthly = pv2_m
                    self.vwap_monthly = round(pv_m / v_m, 2)
                    self._reset_monthly(anchor_dt)
                    self.vwap_monthly = round(pv_m / v_m, 2)
                    self._cum_pv_monthly = pv_m
                    self._cum_v_monthly = v_m
                    self._cum_pv2_monthly = pv2_m
        except Exception as exc:
            logger.warning("VWAPs semanales/mensuales no inicializados: %s", exc)

        # VWAPs diarios desde 365 klines 1D (derivamos semestral y anual)
        try:
            raw_1d = await self._fetch_with_retry(rest_client, "1d", 365)
            if raw_1d:
                anchor_dt = datetime.fromtimestamp(float(raw_1d[-1][0]) / 1000, tz=timezone.utc)
                self._semiannual_period = self._halfyear_key(anchor_dt)
                self._annual_period = anchor_dt.year
                annual = []
                semiannual = []
                for k in raw_1d:
                    k_dt = datetime.fromtimestamp(float(k[0]) / 1000, tz=timezone.utc)
                    item = {
                        "tp": (float(k[2]) + float(k[3]) + float(k[4])) / 3,
                        "volume": float(k[5]),
                        "tp_sq_v": ((float(k[2]) + float(k[3]) + float(k[4])) / 3) ** 2 * float(k[5]),
                    }
                    if k_dt.year == self._annual_period:
                        annual.append(item)
                    if self._halfyear_key(k_dt) == self._semiannual_period:
                        semiannual.append(item)
                for k in annual:
                    self._klines_annual.append(k)
                for k in semiannual:
                    self._klines_semiannual.append(k)

                self.vwap_semiannual, self._sd_semiannual = self._calc_deque_with_sd(self._klines_semiannual)
                self.vwap_annual, self._sd_annual = self._calc_deque_with_sd(self._klines_annual)
        except Exception as exc:
            logger.warning("VWAPs diarios no inicializados: %s", exc)

        if any(v is not None for v in [
            self.vwap_weekly, self.vwap_monthly, self.vwap_semiannual, self.vwap_annual,
        ]):
            self._initialized_at = datetime.now(timezone.utc)  # wall-clock-ok: legacy/live REST init helper (initialize), out of Tier 2a scope
            logger.info(
                "VWAP multiperiodo inicializado: semanal=%.2f, mensual=%.2f, "
                "semestral=%.2f, anual=%.2f",
                self.vwap_weekly or 0,
                self.vwap_monthly or 0,
                self.vwap_semiannual or 0,
                self.vwap_annual or 0,
            )
        else:
            logger.warning("VWAP multiperiodo: ningún período pudo inicializarse")

    def load_from_cached_klines(self, klines: list[dict]) -> None:
        """Inicializa VWAPs diarios (semestral/anual) desde klines cacheados en SQLite.

        Se usa como alternativa a la llamada REST cuando hay suficientes datos en caché.
        Los VWAPs semanal y mensual NO se inicializan aquí (requieren klines 1h de la API).

        Args:
            klines: Lista ordenada ASC con dicts {timestamp_ms, open, high, low, close, volume}.
        """
        if not klines:
            return
        anchor_dt = datetime.fromtimestamp(float(klines[-1]["timestamp_ms"]) / 1000, tz=timezone.utc)
        self._semiannual_period = self._halfyear_key(anchor_dt)
        self._annual_period = anchor_dt.year
        for k in klines:
            k_dt = datetime.fromtimestamp(float(k["timestamp_ms"]) / 1000, tz=timezone.utc)
            tp = (k["high"] + k["low"] + k["close"]) / 3
            vol = k["volume"]
            item = {"tp": tp, "volume": vol, "tp_sq_v": tp * tp * vol}
            if k_dt.year == self._annual_period:
                self._klines_annual.append(item)
            if self._halfyear_key(k_dt) == self._semiannual_period:
                self._klines_semiannual.append(item)

        self.vwap_semiannual, self._sd_semiannual = self._calc_deque_with_sd(self._klines_semiannual)
        self.vwap_annual, self._sd_annual = self._calc_deque_with_sd(self._klines_annual)
        if any(v is not None for v in [self.vwap_semiannual, self.vwap_annual]):
            self._initialized_at = datetime.now(timezone.utc)  # wall-clock-ok: legacy/live REST cache-load helper (load_from_cached_klines), out of Tier 2a scope
            logger.info(
                "VWAP multiperiodo cargado desde caché SQLite: semestral=%.2f, anual=%.2f",
                self.vwap_semiannual or 0,
                self.vwap_annual or 0,
            )

    @staticmethod
    async def _fetch_with_retry(
        rest_client, interval: str, limit: int
    ) -> list:
        """Fetch klines con retry y backoff exponencial."""
        last_exc: Exception | None = None
        for attempt in range(_RETRY_COUNT):
            try:
                return await rest_client.get_klines(interval=interval, limit=limit)
            except Exception as exc:
                last_exc = exc
                if attempt < _RETRY_COUNT - 1:
                    await asyncio.sleep(_RETRY_DELAY * (attempt + 1))
        raise last_exc or RuntimeError("fetch_with_retry falló")

    @staticmethod
    def _calc_deque(d: deque) -> float | None:
        """Calcula VWAP desde un deque de {tp, volume}."""
        total_pv = sum(k["tp"] * k["volume"] for k in d)
        total_v = sum(k["volume"] for k in d)
        return round(total_pv / total_v, 2) if total_v > 0 else None

    @staticmethod
    def _calc_deque_with_sd(d: deque) -> tuple[float | None, float]:
        """Calcula VWAP y desviación estándar ponderada por volumen desde un deque.

        Uses West's one-pass incremental weighted variance instead of the
        naive Σ(tp²·v)/Σv − vwap² form. At BTC price magnitude (~$95,000)
        both terms of the naive form are ~9e9 while the true variance is
        ~1e4 — float64 loses ~6 digits of precision to catastrophic
        cancellation in that subtraction (the tell was the `variance > 0
        else 0.0` clamp being hit routinely).

        Returns:
            Tupla (vwap, sd). sd es 0 si no hay suficiente datos o varianza <= 0.
        """
        total_pv = 0.0
        total_v = 0.0
        mu = 0.0
        M2 = 0.0
        W = 0.0
        for k in d:
            v = k["volume"]
            if v <= 0:
                continue
            tp = k["tp"]
            total_pv += tp * v
            total_v += v
            w_new = W + v
            delta = tp - mu
            mu += (v / w_new) * delta
            M2 += v * delta * (tp - mu)
            W = w_new
        if total_v <= 0:
            return None, 0.0
        vwap = round(total_pv / total_v, 2)
        variance = M2 / W if W > 0 else 0.0
        sd = round(variance ** 0.5, 2) if variance > 0.0 else 0.0
        return vwap, sd

    @staticmethod
    def _bootstrap_trade_M2(cum_pv2: float, cum_v: float, vwap: float) -> float:
        """One-time bootstrap of M2 from an externally-seeded Σ(p²·v)/Σv accumulator.

        Seed paths (initialize(), load_from_cached_klines(), and the Nautilus
        actor's sync _seed()) set _cum_pv2_weekly/_cum_pv2_monthly directly from
        a bounded batch of klines, bypassing update_with_trade()'s incremental
        West update entirely. This reconstructs M2 ONCE from that batch — a
        single-shot two-pass calc over ~168-720 klines, NOT accumulated over
        thousands of live trades (the actual source of the catastrophic
        cancellation this fix targets). From the next trade onward, M2 accrues
        purely via West's algorithm, so error never compounds beyond this one
        bootstrap term. The `max(0.0, ...)` guard is now just a float-noise
        guard, not a mask for systematic cancellation bias.
        """
        if cum_v <= 0:
            return 0.0
        variance = (cum_pv2 / cum_v) - (vwap ** 2)
        return max(0.0, variance) * cum_v

    @staticmethod
    def _bootstrap_if_needed(
        mu: float, M2: float, cum_pv: float, cum_v: float, cum_pv2: float,
    ) -> tuple[float, float]:
        """Lazily bootstraps West's (mu, M2) state from an externally-seeded
        Σ(p·v)/Σv, Σ(p²·v) accumulator (initialize()/load_from_cached_klines())
        the first time a trade goes through the incremental West path for this
        period. No-op (returns mu, M2 unchanged) once bootstrap already ran
        (mu/M2 != 0.0) or if nothing was seeded yet (cum_v <= 0) — mirrors the
        original inline `if mu == 0.0 and M2 == 0.0 and cum_v > 0.0:` guard.

        Uses the EXACT mean (cum_pv / cum_v), NOT the published/rounded vwap —
        see _bootstrap_trade_M2 for why the rounding error matters at BTC
        magnitude.
        """
        if mu == 0.0 and M2 == 0.0 and cum_v > 0.0:
            mu = cum_pv / cum_v
            M2 = MultiPeriodVWAPCalculator._bootstrap_trade_M2(cum_pv2, cum_v, mu)
        return mu, M2

    @staticmethod
    def _west_step(mu: float, M2: float, w: float, price: float, qty: float) -> tuple[float, float]:
        """West's incremental weighted variance step for a single trade.

        `w` is the PRE-TRADE total weight (qty accumulated before this trade).
        Op order is fixed for bit-exact fidelity: w_new = w + qty;
        delta = price - mu; mu += (qty/w_new)*delta;
        M2 += qty*delta*(price - mu) — M2 uses the UPDATED mu. No-op
        (returns mu, M2 unchanged) when w_new <= 0, mirroring the original
        inline `if w_new > 0:` guard.
        """
        w_new = w + qty
        if w_new > 0:
            delta = price - mu
            mu = mu + (qty / w_new) * delta
            M2 = M2 + qty * delta * (price - mu)
        return mu, M2

    def _check_sd_band_taps(
        self,
        vwap: float | None,
        sd: float,
        prefix: str,
        price: float,
        now_s: float,
    ) -> None:
        """Helper para verificar taps en bandas SD de un período."""
        if vwap is None or sd <= 0:
            return
        self._tap.check_tap(f"{prefix}_1sd_upper", price, vwap + sd, _VWAP_TAP_TOLERANCE, now_s)
        self._tap.check_tap(f"{prefix}_1sd_lower", price, vwap - sd, _VWAP_TAP_TOLERANCE, now_s)
        self._tap.check_tap(f"{prefix}_2sd_upper", price, vwap + 2 * sd, _VWAP_TAP_TOLERANCE, now_s)
        self._tap.check_tap(f"{prefix}_2sd_lower", price, vwap - 2 * sd, _VWAP_TAP_TOLERANCE, now_s)

    def update_with_trade(
        self, trade_price: float, trade_qty: float, trade_timestamp_ms: int = 0
    ) -> None:
        """Actualiza los VWAPs semanales y mensuales con cada trade individual.

        Args:
            trade_price: Precio del trade.
            trade_qty: Cantidad del trade.
            trade_timestamp_ms: Timestamp en milisegundos (para tap tracking).
        """
        self._current_price = trade_price
        # En backtest los trades siempre vienen con timestamp del exchange,
        # inyectado por el Actor. Si no llega y tampoco hay sim-time previo,
        # es un wiring bug — fail loud en lugar de filtrar wall-clock.
        if trade_timestamp_ms:
            now_s = trade_timestamp_ms / 1000
        elif self._last_ts_s > 0:
            now_s = self._last_ts_s
        else:
            raise MissingSimTimeError(
                "MultiPeriodVWAPCalculator.update_with_trade() requiere "
                "trade_timestamp_ms (sim-time) o un _last_ts_s previo. El "
                "Actor siempre lo inyecta — recibir 0/None en el primer "
                "trade indica un wiring bug, no una condición de runtime válida."
            )
        self._last_ts_s = now_s
        now_ms = int(now_s * 1000)
        last_taps = self._tap._last_tap_time
        tap_cooldown = 300.0
        if self._next_weekly_reset_ms and now_ms >= self._next_weekly_reset_ms:
            self._reset_weekly(datetime.fromtimestamp(now_s, tz=timezone.utc))
        if self._next_monthly_reset_ms and now_ms >= self._next_monthly_reset_ms:
            self._reset_monthly(datetime.fromtimestamp(now_s, tz=timezone.utc))

        # Weekly
        if self._weekly_start is not None:
            # Bootstrap (mu, M2) once if this period's accumulators were
            # seeded externally (initialize()/load_from_cached_klines()/
            # actor._seed()) before any trade went through this incremental
            # West path.
            self._weekly_mu, self._weekly_M2 = self._bootstrap_if_needed(
                self._weekly_mu, self._weekly_M2,
                self._cum_pv_weekly, self._cum_v_weekly, self._cum_pv2_weekly,
            )

            # West's incremental weighted variance step (must run BEFORE
            # self._cum_v_weekly is incremented below — W_new needs the
            # pre-trade W).
            self._weekly_mu, self._weekly_M2 = self._west_step(
                self._weekly_mu, self._weekly_M2, self._cum_v_weekly, trade_price, trade_qty,
            )

            self._cum_pv_weekly += trade_price * trade_qty
            self._cum_v_weekly += trade_qty
            self._cum_pv2_weekly += trade_price * trade_price * trade_qty
            if self._cum_v_weekly > 0:
                self.vwap_weekly = round(self._cum_pv_weekly / self._cum_v_weekly, 2)
            if self.vwap_weekly is not None:
                diff_w = trade_price - self.vwap_weekly
                last = last_taps.get("vwap_weekly", 0.0)
                if abs(diff_w) <= _VWAP_TAP_TOLERANCE and (now_s - last) >= tap_cooldown:
                    last_taps["vwap_weekly"] = now_s
                variance_w = self._weekly_M2 / self._cum_v_weekly if self._cum_v_weekly > 0 else 0.0
                sd_w = round(variance_w ** 0.5, 2) if variance_w > 0.0 else 0.0
                if sd_w > 0:
                    diff_w_1 = abs(diff_w - sd_w)
                    if diff_w_1 <= _VWAP_TAP_TOLERANCE and (now_s - last_taps.get("vwap_weekly_1sd_upper", 0.0)) >= tap_cooldown:
                        last_taps["vwap_weekly_1sd_upper"] = now_s
                    diff_w_1 = abs(diff_w + sd_w)
                    if diff_w_1 <= _VWAP_TAP_TOLERANCE and (now_s - last_taps.get("vwap_weekly_1sd_lower", 0.0)) >= tap_cooldown:
                        last_taps["vwap_weekly_1sd_lower"] = now_s
                    diff_w_2 = abs(diff_w - (2 * sd_w))
                    if diff_w_2 <= _VWAP_TAP_TOLERANCE and (now_s - last_taps.get("vwap_weekly_2sd_upper", 0.0)) >= tap_cooldown:
                        last_taps["vwap_weekly_2sd_upper"] = now_s
                    diff_w_2 = abs(diff_w + (2 * sd_w))
                    if diff_w_2 <= _VWAP_TAP_TOLERANCE and (now_s - last_taps.get("vwap_weekly_2sd_lower", 0.0)) >= tap_cooldown:
                        last_taps["vwap_weekly_2sd_lower"] = now_s

                # p1b-vwap-events: reclaim + slope sampling (sim-time only)
                self._weekly_reclaim.update(trade_price, self.vwap_weekly, now_s, _RECLAIM_COOLDOWN_S)
                bucket = int(now_s // _SLOPE_INTERVAL_S)
                if bucket != self._weekly_slope_last_bucket:
                    self._weekly_slope_buf.append((bucket, self.vwap_weekly))
                    self._weekly_slope_last_bucket = bucket

        # Monthly
        if self._monthly_start is not None:
            # Bootstrap (mu, M2) once — see weekly branch above for the
            # rationale.
            self._monthly_mu, self._monthly_M2 = self._bootstrap_if_needed(
                self._monthly_mu, self._monthly_M2,
                self._cum_pv_monthly, self._cum_v_monthly, self._cum_pv2_monthly,
            )

            # West's incremental weighted variance step (must run BEFORE
            # self._cum_v_monthly is incremented below — W_new needs the
            # pre-trade W).
            self._monthly_mu, self._monthly_M2 = self._west_step(
                self._monthly_mu, self._monthly_M2, self._cum_v_monthly, trade_price, trade_qty,
            )

            self._cum_pv_monthly += trade_price * trade_qty
            self._cum_v_monthly += trade_qty
            self._cum_pv2_monthly += trade_price * trade_price * trade_qty
            if self._cum_v_monthly > 0:
                self.vwap_monthly = round(self._cum_pv_monthly / self._cum_v_monthly, 2)
            if self.vwap_monthly is not None:
                diff_m = trade_price - self.vwap_monthly
                last = last_taps.get("vwap_monthly", 0.0)
                if abs(diff_m) <= _VWAP_TAP_TOLERANCE and (now_s - last) >= tap_cooldown:
                    last_taps["vwap_monthly"] = now_s
                variance_m = self._monthly_M2 / self._cum_v_monthly if self._cum_v_monthly > 0 else 0.0
                sd_m = round(variance_m ** 0.5, 2) if variance_m > 0.0 else 0.0
                if sd_m > 0:
                    diff_m_1 = abs(diff_m - sd_m)
                    if diff_m_1 <= _VWAP_TAP_TOLERANCE and (now_s - last_taps.get("vwap_monthly_1sd_upper", 0.0)) >= tap_cooldown:
                        last_taps["vwap_monthly_1sd_upper"] = now_s
                    diff_m_1 = abs(diff_m + sd_m)
                    if diff_m_1 <= _VWAP_TAP_TOLERANCE and (now_s - last_taps.get("vwap_monthly_1sd_lower", 0.0)) >= tap_cooldown:
                        last_taps["vwap_monthly_1sd_lower"] = now_s
                    diff_m_2 = abs(diff_m - (2 * sd_m))
                    if diff_m_2 <= _VWAP_TAP_TOLERANCE and (now_s - last_taps.get("vwap_monthly_2sd_upper", 0.0)) >= tap_cooldown:
                        last_taps["vwap_monthly_2sd_upper"] = now_s
                    diff_m_2 = abs(diff_m + (2 * sd_m))
                    if diff_m_2 <= _VWAP_TAP_TOLERANCE and (now_s - last_taps.get("vwap_monthly_2sd_lower", 0.0)) >= tap_cooldown:
                        last_taps["vwap_monthly_2sd_lower"] = now_s

                # p1b-vwap-events: reclaim + slope sampling (sim-time only)
                self._monthly_reclaim.update(trade_price, self.vwap_monthly, now_s, _RECLAIM_COOLDOWN_S)
                bucket_m = int(now_s // _SLOPE_INTERVAL_S)
                if bucket_m != self._monthly_slope_last_bucket:
                    self._monthly_slope_buf.append((bucket_m, self.vwap_monthly))
                    self._monthly_slope_last_bucket = bucket_m

    def on_daily_close(self, kline: dict, ts_ms: int) -> None:
        """Actualiza vwap_semiannual/vwap_annual al cierre de una vela 1D (sim-time, sync).

        Contraparte sync de `update_daily()` para el path de backtest Nautilus: en vez
        de hacer fetch REST (async, requiere datetime.now() para el rollover), recibe
        el kline 1D ya cerrado (típicamente desde un `Bar` de NautilusTrader) y aplica
        el MISMO reset por calendar-key (año / semestre UTC) que `update_daily()`.

        Args:
            kline: dict con 'high', 'low', 'close', 'volume' de la vela 1D cerrada.
            ts_ms: timestamp sim-time (ms) del cierre de la vela — NO wall-clock.

        FIDELITY NOTE (forensic-audit HIGH finding, confirmed):
        `ts_ms` is the bar's close-stamp, not the session day it represents.
        `PeriodBoundaryTracker.emit_bars` (backend_nautilus/backtest/engine_runner.py)
        stamps a closed 1D bar's ts_event with the NEW period start — i.e. a bar
        carrying the DATA for session day D is stamped (D + 1 day) 00:00 UTC, one
        full day AFTER the session it represents. The seed path
        (`aggregate_klines_1d`, backend_nautilus/data/klines_1d.py) and the REST
        path (`update_daily()` below, keyed by Binance kline OPEN time `k[0]`)
        both key by the SESSION day's own midnight instead. Deriving the calendar
        key straight from `ts_ms` therefore misclassified the LAST bar of a
        half-year/year into the NEW period one day early. Fix: subtract one full
        1D-bar duration from the close-stamp to recover the session-day midnight
        before deriving the calendar key — this exactly matches what seed/REST
        already do, so bar-path == REST-path == seed-path for classification.
        """
        now_s = ts_ms / 1000
        # Bar close also advances the sim-time clock: get_indicators() (called right
        # after this by the Actor to publish) requires _last_ts_s > 0. On a fresh
        # backtest a 1D bar can close before the first trade tick is processed.
        # NOTE: _last_ts_s intentionally uses the RAW close-stamp (now_s), NOT the
        # session-adjusted timestamp below — sim-time must advance to the bar's
        # actual close instant, only the CALENDAR KEY needs the session-day fix.
        self._last_ts_s = now_s
        tp = (kline["high"] + kline["low"] + kline["close"]) / 3
        vol = kline["volume"]
        item = {"tp": tp, "volume": vol, "tp_sq_v": tp * tp * vol}

        # Recover the SESSION day this bar's data represents (one 1D-bar duration
        # before the close-stamp) so the calendar key matches seed/REST classification.
        session_ts_ms = ts_ms - _ONE_DAY_MS
        k_dt = datetime.fromtimestamp(session_ts_ms / 1000, tz=timezone.utc)
        halfyear_key = self._halfyear_key(k_dt)
        annual_key = k_dt.year

        if self._annual_period != annual_key:
            self._klines_annual.clear()
            self._annual_period = annual_key
            self._annual_reclaim.reset()
            self._annual_slope_buf.clear()
            self._annual_slope_last_bucket = None
        if self._semiannual_period != halfyear_key:
            self._klines_semiannual.clear()
            self._semiannual_period = halfyear_key
            self._semiannual_reclaim.reset()
            self._semiannual_slope_buf.clear()
            self._semiannual_slope_last_bucket = None

        self._klines_annual.append(item)
        self._klines_semiannual.append(item)

        old_semiannual = self.vwap_semiannual
        old_annual = self.vwap_annual

        self.vwap_semiannual, self._sd_semiannual = self._calc_deque_with_sd(self._klines_semiannual)
        self.vwap_annual, self._sd_annual = self._calc_deque_with_sd(self._klines_annual)

        # Check taps for semiannual/annual if they changed significantly
        price = self._current_price
        if self.vwap_semiannual is not None and old_semiannual is not None:
            self._tap.check_tap("vwap_semiannual", price, self.vwap_semiannual, _VWAP_TAP_TOLERANCE, now_s)
            self._check_sd_band_taps(self.vwap_semiannual, self._sd_semiannual, "vwap_semiannual", price, now_s)
        if self.vwap_annual is not None and old_annual is not None:
            self._tap.check_tap("vwap_annual", price, self.vwap_annual, _VWAP_TAP_TOLERANCE, now_s)
            self._check_sd_band_taps(self.vwap_annual, self._sd_annual, "vwap_annual", price, now_s)

        # p1b-vwap-events: reclaim + slope sampling for semiannual/annual
        # (sim-time only, sampled at 1D bar-close cadence — daily bucket unit,
        # see _DAILY_SLOPE_INTERVAL_S above).
        # NOTE (forensic-audit fix): `price` here is `self._current_price`, which
        # defaults to the 0.0 sentinel until the FIRST real trade tick arrives
        # (set only in update_with_trade()). A fresh backtest/live session where
        # a 1D bar closes before any trade tick would otherwise feed a fabricated
        # price=0.0 into the reclaim tracker, seeding a phantom "BELOW" side that
        # later fires a fake reclaim on the first real (above-VWAP) price. Skip
        # the sample entirely when no genuine trade has been observed yet — never
        # fabricate a value (see the project's None-on-warmup rule).
        has_real_price = price > 0
        if self.vwap_semiannual is not None:
            if has_real_price:
                self._semiannual_reclaim.update(price, self.vwap_semiannual, now_s, _RECLAIM_COOLDOWN_DAILY_S)
            bucket_sa = int(now_s // _DAILY_SLOPE_INTERVAL_S)
            if bucket_sa != self._semiannual_slope_last_bucket:
                self._semiannual_slope_buf.append((bucket_sa, self.vwap_semiannual))
                self._semiannual_slope_last_bucket = bucket_sa
        if self.vwap_annual is not None:
            if has_real_price:
                self._annual_reclaim.update(price, self.vwap_annual, now_s, _RECLAIM_COOLDOWN_DAILY_S)
            bucket_a = int(now_s // _DAILY_SLOPE_INTERVAL_S)
            if bucket_a != self._annual_slope_last_bucket:
                self._annual_slope_buf.append((bucket_a, self.vwap_annual))
                self._annual_slope_last_bucket = bucket_a

    async def update_daily(self, rest_client) -> None:
        """Actualiza VWAPs al cierre de cada vela 1D (00:00 UTC).

        Agrega la última vela cerrada a los deques deslizantes y
        recalcula semestral/anual. Weekly/monthly rollover lo gobierna
        update_with_trade() con calendar keys en sim-time; este método no
        debe resetear acumuladores salvo que el próximo trade cruce período.
        """
        now_s = self._last_ts_s if self._last_ts_s > 0 else 0.0

        try:
            # limit=2: tomamos la penúltima (ya cerrada)
            raw = await self._fetch_with_retry(rest_client, "1d", 2)
            if raw:
                k = raw[0]
                tp = (float(k[2]) + float(k[3]) + float(k[4])) / 3
                vol = float(k[5])
                kline = {
                    "tp": tp,
                    "volume": vol,
                    "tp_sq_v": tp * tp * vol,
                }
                k_dt = datetime.fromtimestamp(float(k[0]) / 1000, tz=timezone.utc)
                halfyear_key = self._halfyear_key(k_dt)
                annual_key = k_dt.year
                if self._annual_period != annual_key:
                    self._klines_annual.clear()
                    self._annual_period = annual_key
                    self._annual_reclaim.reset()
                    self._annual_slope_buf.clear()
                    self._annual_slope_last_bucket = None
                if self._semiannual_period != halfyear_key:
                    self._klines_semiannual.clear()
                    self._semiannual_period = halfyear_key
                    self._semiannual_reclaim.reset()
                    self._semiannual_slope_buf.clear()
                    self._semiannual_slope_last_bucket = None
                self._klines_annual.append(kline)
                self._klines_semiannual.append(kline)

                old_semiannual = self.vwap_semiannual
                old_annual = self.vwap_annual

                self.vwap_semiannual, self._sd_semiannual = self._calc_deque_with_sd(self._klines_semiannual)
                self.vwap_annual, self._sd_annual = self._calc_deque_with_sd(self._klines_annual)

                # Check taps for semiannual/annual if they changed significantly
                price = self._current_price
                if self.vwap_semiannual is not None and old_semiannual is not None:
                    self._tap.check_tap("vwap_semiannual", price, self.vwap_semiannual, _VWAP_TAP_TOLERANCE, now_s)
                    self._check_sd_band_taps(self.vwap_semiannual, self._sd_semiannual, "vwap_semiannual", price, now_s)
                if self.vwap_annual is not None and old_annual is not None:
                    self._tap.check_tap("vwap_annual", price, self.vwap_annual, _VWAP_TAP_TOLERANCE, now_s)
                    self._check_sd_band_taps(self.vwap_annual, self._sd_annual, "vwap_annual", price, now_s)

                # p1b-vwap-events: reclaim + slope sampling for semiannual/annual
                # (same daily-bucket cadence as on_daily_close — see
                # _DAILY_SLOPE_INTERVAL_S above).
                # NOTE (forensic-audit fix): same fabricated-price-at-warmup guard
                # as on_daily_close() — see the NOTE there.
                # DORMANT-PATH CAVEAT (judgment-day WARNING, not fixed — see
                # _ReclaimTracker.update): unlike on_daily_close (fed by exact
                # bar-close boundaries, so consecutive daily gaps are always
                # exactly 86400s), this REST path stamps `now_s` from the
                # jittery `self._last_ts_s` (last trade sim-time). A gap
                # slightly under 86400s here would route a legitimate
                # next-day opposite cross into update()'s within-cooldown
                # invalidation branch (suppresses the new fire AND clears the
                # previous fire_side) instead of re-firing via the `>=`
                # check. Currently harmless: `update_daily()` has no
                # production caller in backend_nautilus (only tests call it;
                # the live/backtest actor uses on_daily_close exclusively).
                # MUST be revisited before wiring update_daily() into any
                # live path — e.g. decouple re-fire gating from the
                # visibility cooldown in _ReclaimTracker.
                has_real_price = price > 0
                if self.vwap_semiannual is not None:
                    if has_real_price:
                        self._semiannual_reclaim.update(price, self.vwap_semiannual, now_s, _RECLAIM_COOLDOWN_DAILY_S)
                    bucket_sa = int(now_s // _DAILY_SLOPE_INTERVAL_S)
                    if bucket_sa != self._semiannual_slope_last_bucket:
                        self._semiannual_slope_buf.append((bucket_sa, self.vwap_semiannual))
                        self._semiannual_slope_last_bucket = bucket_sa
                if self.vwap_annual is not None:
                    if has_real_price:
                        self._annual_reclaim.update(price, self.vwap_annual, now_s, _RECLAIM_COOLDOWN_DAILY_S)
                    bucket_a = int(now_s // _DAILY_SLOPE_INTERVAL_S)
                    if bucket_a != self._annual_slope_last_bucket:
                        self._annual_slope_buf.append((bucket_a, self.vwap_annual))
                        self._annual_slope_last_bucket = bucket_a
        except Exception as exc:
            logger.warning("Error actualizando VWAPs diarios: %s", exc)

    @staticmethod
    def _calc_trade_sd(M2: float, W: float) -> float:
        """Calcula SD para períodos basados en trades (West's incremental weighted variance).

        Replaces the old naive Σ(p²·v)/Σv − vwap² form (see _bootstrap_trade_M2
        for why that formula is only ever used once, at seed time).
        """
        if W <= 0:
            return 0.0
        variance = M2 / W
        return round(variance ** 0.5, 2) if variance > 0.0 else 0.0

    def get_indicators(self, current_price: float | None = None) -> dict:
        """Retorna todos los indicadores con desviaciones y posiciones.

        Args:
            current_price: Precio actual para calcular desviaciones.
                          Si None, usa el último trade recibido.
        """
        price = current_price if current_price is not None else self._current_price
        # FIDELITY: usar el sim-time del último trade procesado, NO wall-clock.
        # Sin esto, los _tap.is_active() comparaban check_tap stored en sim-time
        # vs is_active leído en wall-time, dando taps "siempre activos" o
        # "nunca activos" en backtest. Bug crítico para strategies que usen
        # vwap_*_tap como condition.
        if self._last_ts_s <= 0:
            raise MissingSimTimeError(
                "MultiPeriodVWAPCalculator.get_indicators() requiere que "
                "update_with_trade() haya sido llamado al menos una vez con "
                "sim-time válido. El Actor siempre llama update_with_trade() "
                "antes — _last_ts_s<=0 indica un wiring bug."
            )
        now_s = self._last_ts_s

        def _deviation(vwap: float | None) -> tuple[float | None, str | None]:
            if vwap is None or vwap == 0 or price == 0:
                return None, None
            dev = round((price - vwap) / vwap * 100, 4)
            pos = "ABOVE" if price > vwap else "BELOW"
            return dev, pos

        # Calcular SD para períodos basados en trades
        sd_weekly = self._calc_trade_sd(self._weekly_M2, self._cum_v_weekly)
        sd_monthly = self._calc_trade_sd(self._monthly_M2, self._cum_v_monthly)

        dev_w, pos_w = _deviation(self.vwap_weekly)
        dev_m, pos_m = _deviation(self.vwap_monthly)
        dev_s, pos_s = _deviation(self.vwap_semiannual)
        dev_a, pos_a = _deviation(self.vwap_annual)

        def _sd_bands(vwap: float | None, sd: float) -> dict:
            if vwap is None:
                return {
                    "1sd_upper": None, "1sd_lower": None,
                    "2sd_upper": None, "2sd_lower": None,
                }
            return {
                "1sd_upper": round(vwap + sd, 2),
                "1sd_lower": round(vwap - sd, 2),
                "2sd_upper": round(vwap + 2 * sd, 2),
                "2sd_lower": round(vwap - 2 * sd, 2),
            }

        bands_weekly = _sd_bands(self.vwap_weekly, sd_weekly)
        bands_monthly = _sd_bands(self.vwap_monthly, sd_monthly)
        bands_semiannual = _sd_bands(self.vwap_semiannual, self._sd_semiannual)
        bands_annual = _sd_bands(self.vwap_annual, self._sd_annual)

        return {
            # Values
            "vwap_weekly": self.vwap_weekly,
            "vwap_monthly": self.vwap_monthly,
            "vwap_semiannual": self.vwap_semiannual,
            "vwap_annual": self.vwap_annual,
            # Deviations
            "vwap_weekly_dev": dev_w,
            "vwap_monthly_dev": dev_m,
            "vwap_semiannual_dev": dev_s,
            "vwap_annual_dev": dev_a,
            # Positions
            "vwap_weekly_position": pos_w,
            "vwap_monthly_position": pos_m,
            "vwap_semiannual_position": pos_s,
            "vwap_annual_position": pos_a,
            # SD bands - weekly
            "vwap_weekly_1sd_upper": bands_weekly["1sd_upper"],
            "vwap_weekly_1sd_lower": bands_weekly["1sd_lower"],
            "vwap_weekly_2sd_upper": bands_weekly["2sd_upper"],
            "vwap_weekly_2sd_lower": bands_weekly["2sd_lower"],
            # SD bands - monthly
            "vwap_monthly_1sd_upper": bands_monthly["1sd_upper"],
            "vwap_monthly_1sd_lower": bands_monthly["1sd_lower"],
            "vwap_monthly_2sd_upper": bands_monthly["2sd_upper"],
            "vwap_monthly_2sd_lower": bands_monthly["2sd_lower"],
            # SD bands - semiannual
            "vwap_semiannual_1sd_upper": bands_semiannual["1sd_upper"],
            "vwap_semiannual_1sd_lower": bands_semiannual["1sd_lower"],
            "vwap_semiannual_2sd_upper": bands_semiannual["2sd_upper"],
            "vwap_semiannual_2sd_lower": bands_semiannual["2sd_lower"],
            # SD bands - annual
            "vwap_annual_1sd_upper": bands_annual["1sd_upper"],
            "vwap_annual_1sd_lower": bands_annual["1sd_lower"],
            "vwap_annual_2sd_upper": bands_annual["2sd_upper"],
            "vwap_annual_2sd_lower": bands_annual["2sd_lower"],
            # Tap indicators (activos si el último tap está dentro del cooldown de 300s)
            "vwap_weekly_tap": self._tap.is_active("vwap_weekly", now_s),
            "vwap_monthly_tap": self._tap.is_active("vwap_monthly", now_s),
            "vwap_semiannual_tap": self._tap.is_active("vwap_semiannual", now_s),
            "vwap_annual_tap": self._tap.is_active("vwap_annual", now_s),
            # Tap indicators - SD bands weekly
            "vwap_weekly_1sd_upper_tap": self._tap.is_active("vwap_weekly_1sd_upper", now_s),
            "vwap_weekly_1sd_lower_tap": self._tap.is_active("vwap_weekly_1sd_lower", now_s),
            "vwap_weekly_2sd_upper_tap": self._tap.is_active("vwap_weekly_2sd_upper", now_s),
            "vwap_weekly_2sd_lower_tap": self._tap.is_active("vwap_weekly_2sd_lower", now_s),
            # Tap indicators - SD bands monthly
            "vwap_monthly_1sd_upper_tap": self._tap.is_active("vwap_monthly_1sd_upper", now_s),
            "vwap_monthly_1sd_lower_tap": self._tap.is_active("vwap_monthly_1sd_lower", now_s),
            "vwap_monthly_2sd_upper_tap": self._tap.is_active("vwap_monthly_2sd_upper", now_s),
            "vwap_monthly_2sd_lower_tap": self._tap.is_active("vwap_monthly_2sd_lower", now_s),
            # Tap indicators - SD bands semiannual
            "vwap_semiannual_1sd_upper_tap": self._tap.is_active("vwap_semiannual_1sd_upper", now_s),
            "vwap_semiannual_1sd_lower_tap": self._tap.is_active("vwap_semiannual_1sd_lower", now_s),
            "vwap_semiannual_2sd_upper_tap": self._tap.is_active("vwap_semiannual_2sd_upper", now_s),
            "vwap_semiannual_2sd_lower_tap": self._tap.is_active("vwap_semiannual_2sd_lower", now_s),
            # Tap indicators - SD bands annual
            "vwap_annual_1sd_upper_tap": self._tap.is_active("vwap_annual_1sd_upper", now_s),
            "vwap_annual_1sd_lower_tap": self._tap.is_active("vwap_annual_1sd_lower", now_s),
            "vwap_annual_2sd_upper_tap": self._tap.is_active("vwap_annual_2sd_upper", now_s),
            "vwap_annual_2sd_lower_tap": self._tap.is_active("vwap_annual_2sd_lower", now_s),
            # p1b-vwap-events: reclaim / stretch / slope — weekly, monthly,
            # semiannual and annual (None on warmup — never 0.0).
            "vwap_weekly_reclaim": self._weekly_reclaim.get(now_s, _RECLAIM_COOLDOWN_S),
            "vwap_weekly_stretch": _stretch(price, self.vwap_weekly, sd_weekly),
            "vwap_weekly_slope": _slope_trend(self._weekly_slope_buf, _SLOPE_N, _SLOPE_FLAT_DEADZONE_BPS),
            "vwap_monthly_reclaim": self._monthly_reclaim.get(now_s, _RECLAIM_COOLDOWN_S),
            "vwap_monthly_stretch": _stretch(price, self.vwap_monthly, sd_monthly),
            "vwap_monthly_slope": _slope_trend(self._monthly_slope_buf, _SLOPE_N, _SLOPE_FLAT_DEADZONE_BPS),
            "vwap_semiannual_reclaim": self._semiannual_reclaim.get(now_s, _RECLAIM_COOLDOWN_DAILY_S),
            "vwap_semiannual_stretch": _stretch(price, self.vwap_semiannual, self._sd_semiannual),
            "vwap_semiannual_slope": _slope_trend(self._semiannual_slope_buf, _SLOPE_N, _SLOPE_FLAT_DEADZONE_BPS),
            "vwap_annual_reclaim": self._annual_reclaim.get(now_s, _RECLAIM_COOLDOWN_DAILY_S),
            "vwap_annual_stretch": _stretch(price, self.vwap_annual, self._sd_annual),
            "vwap_annual_slope": _slope_trend(self._annual_slope_buf, _SLOPE_N, _SLOPE_FLAT_DEADZONE_BPS),
        }
