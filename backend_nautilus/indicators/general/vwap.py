"""VWAP Multi-Período: sesión, 1M, 6M, 1Y."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone

from backend_nautilus.indicators.errors import MissingSimTimeError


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
        cooldown = self._cooldowns.get(key, 180)
        if now_s - last < cooldown:
            return False
        self._last_tap_time[key] = now_s
        return True

    def is_active(self, key: str, now_s: float) -> bool:
        """Verifica si un tap está activo (aún dentro de la ventana de cooldown)."""
        last = self._last_tap_time.get(key, 0)
        cooldown = self._cooldowns.get(key, 180)
        return (now_s - last) < cooldown and last > 0


# ─── VWAPMultiPeriod ─────────────────────────────────────────────────────────

class VWAPMultiPeriod:
    """Calcula VWAP para múltiples períodos."""

    def __init__(self) -> None:
        # Sesión intradiaria
        self._session_pv: float = 0.0
        self._session_v: float = 0.0
        self._session_pv2: float = 0.0  # Sum of price² * qty for SD calculation
        self._session_start: datetime | None = None

        # Históricos en klines diarias
        self._klines_1m: deque[dict] = deque(maxlen=30)   # 30 días
        self._klines_6m: deque[dict] = deque(maxlen=180)  # 180 días
        self._klines_1y: deque[dict] = deque(maxlen=365)  # 365 días

        # VWAPs calculados desde klines
        self._vwap_1m: float = 0.0
        self._vwap_6m: float = 0.0
        self._vwap_1y: float = 0.0

        self._current_price: float = 0.0
        # FIDELITY: reloj de referencia (sim-time del último trade). Usado por
        # get_indicators para is_active de taps en lugar de datetime.now().
        # Sin esto, en backtest los taps stored con sim-time se comparaban
        # contra wall-time → siempre/nunca activos.
        self._last_ts_s: float = 0.0

        # Tap tracker para niveles VWAP sesión
        self._tap = _VwapTapTracker()
        self._tap.register_cooldown("vwap_session", 180)
        self._tap.register_cooldown("vwap_session_1sd_upper", 180)
        self._tap.register_cooldown("vwap_session_1sd_lower", 180)
        self._tap.register_cooldown("vwap_session_2sd_upper", 180)
        self._tap.register_cooldown("vwap_session_2sd_lower", 180)

    def initialize_from_klines(self, klines: list[dict]) -> None:
        """Carga klines históricos diarios.

        Args:
            klines: Lista de dicts con 'high', 'low', 'close', 'volume'.
                    Ordenados de más antiguo a más reciente.
        """
        for k in klines:
            self._klines_1y.append(k)
        # 6M = últimos 180
        for k in list(self._klines_1y)[-180:]:
            self._klines_6m.append(k)
        # 1M = últimos 30
        for k in list(self._klines_1y)[-30:]:
            self._klines_1m.append(k)

        self._recalculate_kline_vwaps()

    def _recalculate_kline_vwaps(self) -> None:
        """Recalcula VWAPs desde klines almacenadas."""
        def calc(klines_deque: deque) -> float:
            total_pv = 0.0
            total_v = 0.0
            for k in klines_deque:
                tp = (k["high"] + k["low"] + k["close"]) / 3
                v = k["volume"]
                total_pv += tp * v
                total_v += v
            return total_pv / total_v if total_v > 0 else 0.0

        self._vwap_1m = calc(self._klines_1m)
        self._vwap_6m = calc(self._klines_6m)
        self._vwap_1y = calc(self._klines_1y)

    def _sd_session(self, vwap_session: float) -> float:
        """Calcula desviación estándar de la sesión."""
        if self._session_v <= 0 or vwap_session <= 0:
            return 0.0
        variance = (self._session_pv2 / self._session_v) - (vwap_session ** 2)
        return variance ** 0.5 if variance > 0 else 0.0

    def update_trade(self, trade: dict) -> None:
        """Actualiza VWAP de sesión con un trade."""
        ts_ms = trade.get("timestamp", 0)
        if not ts_ms:
            raise MissingSimTimeError(
                "VWAPMultiPeriod.update_trade() requiere trade['timestamp'] "
                "(sim-time). El Actor siempre lo inyecta — recibir 0/None "
                "indica un wiring bug, no una condición de runtime válida."
            )
        now = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc)
        price = trade["price"]
        qty = trade["quantity"]
        self._current_price = price

        # Reinicio diario
        if self._session_start is None or now.date() != self._session_start.date():
            self._session_pv = 0.0
            self._session_v = 0.0
            self._session_pv2 = 0.0
            self._session_start = now

        self._session_pv += price * qty
        self._session_v += qty
        self._session_pv2 += price * price * qty

        # Verificar taps después de actualizar acumuladores
        vwap_session = self._session_pv / self._session_v if self._session_v > 0 else 0.0
        now_s = ts_ms / 1000 if ts_ms else 0.0
        if now_s > 0:
            self._last_ts_s = now_s
        if vwap_session > 0:
            self._tap.check_tap("vwap_session", price, vwap_session, _VWAP_TAP_TOLERANCE, now_s)
            # SD bands
            sd = self._sd_session(vwap_session)
            if sd > 0:
                self._tap.check_tap(
                    "vwap_session_1sd_upper", price,
                    vwap_session + sd, _VWAP_TAP_TOLERANCE, now_s,
                )
                self._tap.check_tap(
                    "vwap_session_1sd_lower", price,
                    vwap_session - sd, _VWAP_TAP_TOLERANCE, now_s,
                )
                self._tap.check_tap(
                    "vwap_session_2sd_upper", price,
                    vwap_session + 2 * sd, _VWAP_TAP_TOLERANCE, now_s,
                )
                self._tap.check_tap(
                    "vwap_session_2sd_lower", price,
                    vwap_session - 2 * sd, _VWAP_TAP_TOLERANCE, now_s,
                )

    def on_daily_close(self, kline: dict) -> None:
        """Actualiza klines al cerrar la barra diaria."""
        self._klines_1y.append(kline)
        # Regenerar los deques más cortos desde el largo
        self._klines_6m = deque(list(self._klines_1y)[-180:], maxlen=180)
        self._klines_1m = deque(list(self._klines_1y)[-30:], maxlen=30)
        self._recalculate_kline_vwaps()

    def get_indicators(self) -> dict:
        """Retorna todos los indicadores VWAP."""
        vwap_session = self._session_pv / self._session_v if self._session_v > 0 else 0.0
        price = self._current_price
        # FIDELITY: usar sim-time del último trade en lugar de wall-clock.
        if self._last_ts_s <= 0:
            raise MissingSimTimeError(
                "VWAPMultiPeriod.get_indicators() requiere que update_trade() "
                "haya sido llamado al menos una vez con sim-time válido. El "
                "Actor siempre llama update_trade() antes — _last_ts_s<=0 "
                "indica un wiring bug, no una condición de runtime válida."
            )
        now_s = self._last_ts_s

        def pct_diff(vwap: float) -> float:
            """Desviación porcentual del precio vs VWAP."""
            if vwap == 0 or price == 0:
                return 0.0
            return round((price - vwap) / vwap * 100, 4)

        # Desviación estándar de sesión (bandas VWAP)
        sd = self._sd_session(vwap_session)

        return {
            "vwap_session": round(vwap_session, 2),
            "vwap_1m": round(self._vwap_1m, 2),
            "vwap_6m": round(self._vwap_6m, 2),
            "vwap_1y": round(self._vwap_1y, 2),
            "price_vs_vwap_session_pct": pct_diff(vwap_session),
            "price_vs_vwap_1m_pct": pct_diff(self._vwap_1m),
            "price_vs_vwap_6m_pct": pct_diff(self._vwap_6m),
            "price_vs_vwap_1y_pct": pct_diff(self._vwap_1y),
            "price_above_vwap_session": price > vwap_session if vwap_session > 0 else None,
            "price_above_vwap_1m": price > self._vwap_1m if self._vwap_1m > 0 else None,
            "price_above_vwap_6m": price > self._vwap_6m if self._vwap_6m > 0 else None,
            "price_above_vwap_1y": price > self._vwap_1y if self._vwap_1y > 0 else None,
            # Nuevos indicadores VWAP sesión
            "vwap_session_position": ("ABOVE" if price > vwap_session else "BELOW") if vwap_session > 0 else None,
            "vwap_session_1sd_upper": round(vwap_session + sd, 2) if vwap_session > 0 else 0.0,
            "vwap_session_1sd_lower": round(vwap_session - sd, 2) if vwap_session > 0 else 0.0,
            "vwap_session_2sd_upper": round(vwap_session + 2 * sd, 2) if vwap_session > 0 else 0.0,
            "vwap_session_2sd_lower": round(vwap_session - 2 * sd, 2) if vwap_session > 0 else 0.0,
            # Tap indicators (activos si el último tap está dentro del cooldown)
            "vwap_session_tap": self._tap.is_active("vwap_session", now_s),
            "vwap_session_1sd_upper_tap": self._tap.is_active("vwap_session_1sd_upper", now_s),
            "vwap_session_1sd_lower_tap": self._tap.is_active("vwap_session_1sd_lower", now_s),
            "vwap_session_2sd_upper_tap": self._tap.is_active("vwap_session_2sd_upper", now_s),
            "vwap_session_2sd_lower_tap": self._tap.is_active("vwap_session_2sd_lower", now_s),
        }
