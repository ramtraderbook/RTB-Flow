"""VWAP Multi-Período: semanal (1h), mensual (1h), semestral, anual (1D)."""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from backend_nautilus.indicators.errors import MissingSimTimeError

if TYPE_CHECKING:
    pass  # BinanceRESTClient not available in nautilus context

logger = logging.getLogger(__name__)

_RETRY_COUNT = 3
_RETRY_DELAY = 2.0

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
        self._cum_pv2_weekly: float = 0.0
        self._weekly_start: datetime | None = None

        # Acumulados VWAP mensual (actualizado por trade)
        self._cum_pv_monthly: float = 0.0
        self._cum_v_monthly: float = 0.0
        self._cum_pv2_monthly: float = 0.0
        self._monthly_start: datetime | None = None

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

    async def initialize(self, rest_client) -> None:
        """Carga datos históricos y calcula VWAPs iniciales.

        Args:
            rest_client: Cliente REST de Binance ya inicializado.
        """
        # VWAPs semanales y mensuales desde 720 klines 1h
        try:
            raw_1h = await self._fetch_with_retry(rest_client, "1h", 720)
            if raw_1h:
                # Semanal: últimas 168 velas 1h
                weekly_klines = raw_1h[-168:]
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
                    self._weekly_start = datetime.now(timezone.utc)

                # Mensual: todas las 720 velas 1h
                pv_m = sum(
                    (float(k[2]) + float(k[3]) + float(k[4])) / 3 * float(k[5])
                    for k in raw_1h
                )
                v_m = sum(float(k[5]) for k in raw_1h)
                pv2_m = sum(
                    ((float(k[2]) + float(k[3]) + float(k[4])) / 3) ** 2 * float(k[5])
                    for k in raw_1h
                )
                if v_m > 0:
                    self._cum_pv_monthly = pv_m
                    self._cum_v_monthly = v_m
                    self._cum_pv2_monthly = pv2_m
                    self.vwap_monthly = round(pv_m / v_m, 2)
                    self._monthly_start = datetime.now(timezone.utc)
        except Exception as exc:
            logger.warning("VWAPs semanales/mensuales no inicializados: %s", exc)

        # VWAPs diarios desde 365 klines 1D (derivamos semestral y anual)
        try:
            raw_1d = await self._fetch_with_retry(rest_client, "1d", 365)
            if raw_1d:
                klines = [
                    {
                        "tp": (float(k[2]) + float(k[3]) + float(k[4])) / 3,
                        "volume": float(k[5]),
                        "tp_sq_v": ((float(k[2]) + float(k[3]) + float(k[4])) / 3) ** 2 * float(k[5]),
                    }
                    for k in raw_1d
                ]
                # Poblar deques (maxlen se encarga de la ventana)
                for k in klines:
                    self._klines_annual.append(k)
                for k in klines[-180:]:
                    self._klines_semiannual.append(k)

                self.vwap_semiannual, self._sd_semiannual = self._calc_deque_with_sd(self._klines_semiannual)
                self.vwap_annual, self._sd_annual = self._calc_deque_with_sd(self._klines_annual)
        except Exception as exc:
            logger.warning("VWAPs diarios no inicializados: %s", exc)

        if any(v is not None for v in [
            self.vwap_weekly, self.vwap_monthly, self.vwap_semiannual, self.vwap_annual,
        ]):
            self._initialized_at = datetime.now(timezone.utc)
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
        for k in klines:
            tp = (k["high"] + k["low"] + k["close"]) / 3
            vol = k["volume"]
            item = {
                "tp": tp,
                "volume": vol,
                "tp_sq_v": tp * tp * vol,
            }
            self._klines_annual.append(item)
        for item in list(self._klines_annual)[-180:]:
            self._klines_semiannual.append(item)

        self.vwap_semiannual, self._sd_semiannual = self._calc_deque_with_sd(self._klines_semiannual)
        self.vwap_annual, self._sd_annual = self._calc_deque_with_sd(self._klines_annual)
        if any(v is not None for v in [self.vwap_semiannual, self.vwap_annual]):
            self._initialized_at = datetime.now(timezone.utc)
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

        Returns:
            Tupla (vwap, sd). sd es 0 si no hay suficiente datos o varianza <= 0.
        """
        total_pv = sum(k["tp"] * k["volume"] for k in d)
        total_v = sum(k["volume"] for k in d)
        if total_v <= 0:
            return None, 0.0
        vwap = round(total_pv / total_v, 2)
        total_tp_sq_v = sum(k["tp_sq_v"] for k in d)
        variance = (total_tp_sq_v / total_v) - (vwap ** 2)
        sd = round(variance ** 0.5, 2) if variance > 0 else 0.0
        return vwap, sd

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

        # Weekly
        if self._weekly_start is not None:
            self._cum_pv_weekly += trade_price * trade_qty
            self._cum_v_weekly += trade_qty
            self._cum_pv2_weekly += trade_price * trade_price * trade_qty
            if self._cum_v_weekly > 0:
                self.vwap_weekly = round(self._cum_pv_weekly / self._cum_v_weekly, 2)
            # Check taps for weekly VWAP
            if self.vwap_weekly is not None:
                self._tap.check_tap("vwap_weekly", trade_price, self.vwap_weekly, _VWAP_TAP_TOLERANCE, now_s)
                sd_w = self._calc_trade_sd(self.vwap_weekly, self._cum_pv2_weekly, self._cum_v_weekly)
                self._check_sd_band_taps(self.vwap_weekly, sd_w, "vwap_weekly", trade_price, now_s)

        # Monthly
        if self._monthly_start is not None:
            self._cum_pv_monthly += trade_price * trade_qty
            self._cum_v_monthly += trade_qty
            self._cum_pv2_monthly += trade_price * trade_price * trade_qty
            if self._cum_v_monthly > 0:
                self.vwap_monthly = round(self._cum_pv_monthly / self._cum_v_monthly, 2)
            # Check taps for monthly VWAP
            if self.vwap_monthly is not None:
                self._tap.check_tap("vwap_monthly", trade_price, self.vwap_monthly, _VWAP_TAP_TOLERANCE, now_s)
                sd_m = self._calc_trade_sd(self.vwap_monthly, self._cum_pv2_monthly, self._cum_v_monthly)
                self._check_sd_band_taps(self.vwap_monthly, sd_m, "vwap_monthly", trade_price, now_s)

    async def update_daily(self, rest_client) -> None:
        """Actualiza VWAPs al cierre de cada vela 1D (00:00 UTC).

        Agrega la última vela cerrada a los deques deslizantes y
        recalcula semestral/anual. Reinicia el acumulado semanal
        cada 7 días y mensual cada 30 días.
        """
        now_s = datetime.now(timezone.utc).timestamp()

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
        except Exception as exc:
            logger.warning("Error actualizando VWAPs diarios: %s", exc)

        # Reiniciar acumulado semanal cada 7 días
        if self._weekly_start is not None:
            elapsed_days = (datetime.now(timezone.utc) - self._weekly_start).days
            if elapsed_days >= 7:
                logger.info("Reiniciando acumulado VWAP semanal (7 días cumplidos)")
                try:
                    raw_1h = await self._fetch_with_retry(rest_client, "1h", 720)
                    if raw_1h:
                        weekly_klines = raw_1h[-168:]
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
                            self._weekly_start = datetime.now(timezone.utc)
                except Exception as exc:
                    logger.warning("Error reiniciando VWAP semanal: %s", exc)

        # Reiniciar acumulado mensual cada 30 días
        if self._monthly_start is not None:
            elapsed_days = (datetime.now(timezone.utc) - self._monthly_start).days
            if elapsed_days >= 30:
                logger.info("Reiniciando acumulado VWAP mensual (30 días cumplidos)")
                try:
                    raw_1h = await self._fetch_with_retry(rest_client, "1h", 720)
                    if raw_1h:
                        pv_m = sum(
                            (float(k[2]) + float(k[3]) + float(k[4])) / 3 * float(k[5])
                            for k in raw_1h
                        )
                        v_m = sum(float(k[5]) for k in raw_1h)
                        pv2_m = sum(
                            ((float(k[2]) + float(k[3]) + float(k[4])) / 3) ** 2 * float(k[5])
                            for k in raw_1h
                        )
                        if v_m > 0:
                            self._cum_pv_monthly = pv_m
                            self._cum_v_monthly = v_m
                            self._cum_pv2_monthly = pv2_m
                            self.vwap_monthly = round(pv_m / v_m, 2)
                            self._monthly_start = datetime.now(timezone.utc)
                except Exception as exc:
                    logger.warning("Error reiniciando VWAP mensual: %s", exc)

    @staticmethod
    def _calc_trade_sd(vwap: float | None, cum_pv2: float, cum_v: float) -> float:
        """Calcula SD para períodos basados en trades."""
        if vwap is None or cum_v <= 0:
            return 0.0
        variance = (cum_pv2 / cum_v) - (vwap ** 2)
        return round(variance ** 0.5, 2) if variance > 0 else 0.0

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
        sd_weekly = self._calc_trade_sd(self.vwap_weekly, self._cum_pv2_weekly, self._cum_v_weekly)
        sd_monthly = self._calc_trade_sd(self.vwap_monthly, self._cum_pv2_monthly, self._cum_v_monthly)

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
        }
