"""Tracker de máximos y mínimos por período con detección de breakout."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from enum import Enum

from backend_nautilus.indicators.errors import MissingSimTimeError

PERIODS = ["daily", "weekly", "monthly", "quarterly", "semiannual", "annual"]

# Reference timeframes para confirmación de breakout por período
BREAKOUT_CONFIRM_TF: dict[str, str] = {
    "daily": "5m",
    "weekly": "5m",
    "monthly": "15m",
    "quarterly": "1h",
    "semiannual": "1h",
    "annual": "1h",
}

# Tolerancia de tap: 0.05% del nivel
TAP_TOLERANCE_PCT = 0.0005

# Cooldown de tap por período (segundos)
TAP_COOLDOWN_S = 300

_DAY_MS = 86_400_000


def _current_period_start(period: str, now: datetime) -> datetime:
    """Retorna el inicio del período dado en UTC.

    Args:
        period: nombre del período ('daily', 'weekly', etc.).
        now: datetime de referencia (sim-time del exchange, inyectado por el Actor en backtest y live).
    """
    if period == "daily":
        return now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "weekly":
        from datetime import timedelta
        return (now - timedelta(days=now.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
    if period == "monthly":
        return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if period == "quarterly":
        q_month = ((now.month - 1) // 3) * 3 + 1
        return now.replace(month=q_month, day=1, hour=0, minute=0, second=0, microsecond=0)
    if period == "semiannual":
        h_month = 1 if now.month <= 6 else 7
        return now.replace(month=h_month, day=1, hour=0, minute=0, second=0, microsecond=0)
    # annual
    return now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)


class _BreakoutState(Enum):
    """Estados del state machine de breakout."""
    NONE = "none"
    PENDING = "pending"                   # nivel cruzado, esperando confirmación
    FALSE_BREAKOUT_PENDING = "false_pending"  # tap pero close rechazó


class _BreakoutTracker:
    """State machine de breakout para un período+lado (high/low).

    Estados:
    - NONE: sin actividad
    - PENDING: precio cruzó el nivel, esperando cierre de barra para confirmar
    - FALSE_BREAKOUT_PENDING: el close rechazó el nivel, esperando siguiente close
    """

    def __init__(self) -> None:
        self.state: _BreakoutState = _BreakoutState.NONE
        self.reference_level: float = 0.0  # nivel al momento del cruce
        self.pending_side: str = ""         # "high" o "low"
        self.pending_period: str = ""       # período asociado
        # Confirmaciones (emitidas por on_bar_close, consumidas en get_breakout_indicators)
        self.breakout_confirmed: bool = False
        self.false_breakout_confirmed: bool = False

    def reset(self) -> None:
        """Reinicia el tracker."""
        self.state = _BreakoutState.NONE
        self.reference_level = 0.0
        self.pending_side = ""
        self.pending_period = ""
        self.breakout_confirmed = False
        self.false_breakout_confirmed = False


class _TapTracker:
    """Rastrea eventos de tap por nivel con cooldown.

    Un "tap" es el primer toque de un nivel. Después del primer toque,
    el nivel entra en cooldown antes de poder generar otro tap.
    """

    def __init__(self) -> None:
        self._last_tap_time: dict[str, float] = {}   # key → timestamp en segundos del último tap
        self._cooldowns: dict[str, int] = {}           # key → cooldown en segundos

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
        cooldown = self._cooldowns.get(key, TAP_COOLDOWN_S)
        if now_s - last < cooldown:
            return False
        self._last_tap_time[key] = now_s
        return True

    def is_active(self, key: str, now_s: float) -> bool:
        """Verifica si un tap está activo (aún dentro de la ventana de cooldown)."""
        last = self._last_tap_time.get(key, 0)
        cooldown = self._cooldowns.get(key, TAP_COOLDOWN_S)
        return (now_s - last) < cooldown and last > 0


class PriceLevelTracker:
    """Mantiene máximos y mínimos por período temporal con detección de breakout."""

    def __init__(self) -> None:
        self._high: dict[str, float] = {p: 0.0 for p in PERIODS}
        self._low: dict[str, float] = {p: math.inf for p in PERIODS}
        self._period_start: dict[str, datetime] = {}

        # Previous period's high/low (para breakout detection)
        self._prev_high: dict[str, float] = {p: 0.0 for p in PERIODS}
        self._prev_low: dict[str, float] = {p: 0.0 for p in PERIODS}
        # Issue #269: ¿el período actual se observó desde su primer día? Sólo
        # entonces su high/low pasa a "anterior" en el rollover.
        self._current_complete: dict[str, bool] = {p: False for p in PERIODS}

        self._current_price: float = 0.0

        # B7 (perf, values bit-identical): `_current_period_start()` is only
        # ever able to produce a DIFFERENT value across two ticks when the
        # UTC calendar DAY changes — every period in PERIODS (daily/weekly/
        # monthly/quarterly/semiannual/annual) rolls over exactly at a day
        # boundary (00:00 UTC of some day), never mid-day. So recomputing +
        # comparing `expected_start` for all 6 periods on EVERY tick is
        # wasted work whenever the UTC date hasn't changed since the last
        # tick — cache the last-checked UTC date and skip the whole
        # boundary-check loop unless it advanced. This changes nothing
        # about WHEN a period actually rolls (still exactly at the day
        # boundary) or what values get computed — only how often the
        # (redundant) check runs.
        self._last_checked_date = None

        # Tap tracker con cooldown
        self._tap = _TapTracker()
        for period in PERIODS:
            self._tap.register_cooldown(f"high_{period}", TAP_COOLDOWN_S)
            self._tap.register_cooldown(f"low_{period}", TAP_COOLDOWN_S)

        # Breakout trackers: dict[period_side, _BreakoutTracker]
        # ej: "daily_high", "weekly_low"
        self._breakout: dict[str, _BreakoutTracker] = {}
        for period in PERIODS:
            self._breakout[f"{period}_high"] = _BreakoutTracker()
            self._breakout[f"{period}_low"] = _BreakoutTracker()

    def initialize_from_klines(self, period: str, klines: list[dict]) -> None:
        """Inicializa high/low desde klines históricos.

        Args:
            period: Nombre del período.
            klines: Lista de dicts con 'high', 'low', 'timestamp'.
        """
        if not klines:
            return
        self._high[period] = max(k["high"] for k in klines)
        self._low[period] = min(k["low"] for k in klines)
        last_ts = klines[-1].get("timestamp", 0)
        # Invariante de SEED (no de actor-injection): klines_1d.py siempre
        # emite un timestamp positivo por kline real. Un timestamp 0/ausente
        # aquí es data de seed malformada, no un gap de wiring del Actor —
        # mismo MissingSimTimeError, distinta causa raíz.
        if not last_ts:
            raise MissingSimTimeError(
                "PriceLevelTracker.initialize_from_klines() requiere que "
                "klines[-1]['timestamp'] sea > 0. aggregate_klines_1d() "
                "siempre emite timestamps positivos — recibir 0/ausente "
                "indica klines de seed malformadas."
            )
        ref_now = datetime.fromtimestamp(last_ts / 1000, tz=timezone.utc)
        self._period_start[period] = _current_period_start(period, ref_now)

    def seed_from_daily_klines(self, klines: list[dict]) -> None:
        """Siembra TODOS los períodos desde klines diarias CERRADAS (issue #269).

        La referencia R es el día siguiente a la última kline (el día que empieza
        a replayearse o a vivirse). Para cada período, con límites calendario UTC:

        - período actual: max/min de los días cerrados dentro del período actual
          (vacío si el período empieza en R; se completa con los trades);
        - período anterior: max/min SOLO si están todos sus días; si falta alguno
          queda no disponible (nunca un rango parcial).

        El caller debe pasar únicamente días cerrados (sin la vela en formación).
        """
        if not klines:
            return
        by_day: dict[int, tuple[float, float]] = {}
        for k in klines:
            # "timestamp" (REST/aggregate_klines_1d) o "timestamp_ms" (caché SQLite legacy)
            ts = int(k.get("timestamp") or k.get("timestamp_ms") or 0)
            if ts <= 0:
                raise MissingSimTimeError(
                    "PriceLevelTracker.seed_from_daily_klines() requiere timestamps "
                    "> 0 en cada kline — recibir 0/ausente indica klines de seed malformadas."
                )
            day = ts - ts % _DAY_MS
            by_day[day] = (float(k["high"]), float(k["low"]))
        ref_ms = max(by_day) + _DAY_MS
        ref_dt = datetime.fromtimestamp(ref_ms / 1000, tz=timezone.utc)
        for period in PERIODS:
            cur_start = _current_period_start(period, ref_dt)
            cur_ms = int(cur_start.timestamp() * 1000)
            prev_start = _current_period_start(period, cur_start - timedelta(milliseconds=1))
            prev_ms = int(prev_start.timestamp() * 1000)

            cur_days = [d for d in by_day if cur_ms <= d < ref_ms]
            if cur_days:
                self._high[period] = max(by_day[d][0] for d in cur_days)
                self._low[period] = min(by_day[d][1] for d in cur_days)
            else:
                self._high[period] = 0.0
                self._low[period] = math.inf
            self._current_complete[period] = len(cur_days) == (ref_ms - cur_ms) // _DAY_MS

            prev_days = [d for d in by_day if prev_ms <= d < cur_ms]
            if prev_days and len(prev_days) == (cur_ms - prev_ms) // _DAY_MS:
                self._prev_high[period] = max(by_day[d][0] for d in prev_days)
                self._prev_low[period] = min(by_day[d][1] for d in prev_days)
            else:
                self._prev_high[period] = 0.0
                self._prev_low[period] = 0.0
            self._period_start[period] = cur_start
            self._breakout[f"{period}_high"].reset()
            self._breakout[f"{period}_low"].reset()

    def _roll_period(self, period: str, expected_start: datetime, price: float) -> None:
        """Rollover de período: el anterior se publica sólo si se observó COMPLETO.

        Completo = sembrado completo o acumulado desde su primer día, y además
        inmediatamente anterior al nuevo período (un hueco mayor a un período,
        p.ej. proceso detenido varios días, deja el anterior no disponible).
        """
        stored = self._period_start.get(period)
        immediate_prev = _current_period_start(period, expected_start - timedelta(milliseconds=1))
        observed = self._high[period] > 0 and self._low[period] != math.inf
        if stored is not None and stored == immediate_prev and self._current_complete[period] and observed:
            self._prev_high[period] = self._high[period]
            self._prev_low[period] = self._low[period]
        else:
            self._prev_high[period] = 0.0
            self._prev_low[period] = 0.0
        # El nuevo período se observa desde su inicio sólo si veníamos siguiéndolo
        # sin huecos; en el primer trade sin seed empieza a mitad de período.
        self._current_complete[period] = stored is not None and stored == immediate_prev

        self._high[period] = price
        self._low[period] = price
        self._period_start[period] = expected_start

        # Reset breakout state machine para este período
        self._breakout[f"{period}_high"].reset()
        self._breakout[f"{period}_low"].reset()

    def update(self, price: float, ts_ms: float) -> dict:
        """Actualiza con precio actual y retorna indicadores.

        Detecta taps en niveles previous high/low y activa state machine de breakout.
        """
        self._current_price = price
        # Invariante de ACTOR-INJECTION: PriceLevelsActor siempre pasa ts_ms > 0
        # desde tick.ts_event. Recibir 0/None aquí es un wiring bug del caller.
        if not ts_ms:
            raise MissingSimTimeError(
                "PriceLevelTracker.update() requiere ts_ms (sim-time) > 0. "
                "El Actor siempre lo inyecta desde tick.ts_event — recibir "
                "0/None indica un wiring bug, no una condición de runtime válida."
            )
        now = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc)
        now_s = ts_ms / 1000.0
        today = now.date()

        if today != self._last_checked_date:
            self._last_checked_date = today
            for period in PERIODS:
                # Verificar si el período cambió — only reachable when the
                # UTC date advanced (see `_last_checked_date` comment above).
                expected_start = _current_period_start(period, now)
                if self._period_start.get(period) != expected_start:
                    self._roll_period(period, expected_start, price)

        for period in PERIODS:
            if price > self._high[period]:
                self._high[period] = price
            if price < self._low[period]:
                self._low[period] = price

        # ── Tap detection y breakout level-crossing detection ─────────────
        for period in PERIODS:
            prev_h = self._prev_high[period]
            prev_l = self._prev_low[period]

            # Solo procesar si hay un nivel previo válido
            if prev_h > 0:
                # Tolerancia de tap: 0.05%
                tolerance_h = prev_h * TAP_TOLERANCE_PCT
                key_high = f"high_{period}"

                # Detectar tap en previous high
                self._tap.check_tap(key_high, price, prev_h, tolerance_h, now_s)

                # Detectar level crossing para breakout state machine (HIGH side)
                bt_high = self._breakout[f"{period}_high"]
                if bt_high.state == _BreakoutState.NONE:
                    # ¿Precio cruza por encima del previous high?
                    if price > prev_h:
                        bt_high.state = _BreakoutState.PENDING
                        bt_high.reference_level = prev_h
                        bt_high.pending_side = "high"
                        bt_high.pending_period = period

            if prev_l > 0 and prev_l != math.inf:
                tolerance_l = prev_l * TAP_TOLERANCE_PCT
                key_low = f"low_{period}"

                # Detectar tap en previous low
                self._tap.check_tap(key_low, price, prev_l, tolerance_l, now_s)

                # Detectar level crossing para breakout state machine (LOW side)
                bt_low = self._breakout[f"{period}_low"]
                if bt_low.state == _BreakoutState.NONE:
                    # ¿Precio cruza por debajo del previous low?
                    if price < prev_l:
                        bt_low.state = _BreakoutState.PENDING
                        bt_low.reference_level = prev_l
                        bt_low.pending_side = "low"
                        bt_low.pending_period = period

        return self._build_indicators()

    def on_bar_close(
        self,
        timeframe: str,
        close_price: float,
        high_price: float,
        low_price: float,
        ts_ms: float,
    ) -> dict:
        """Procesa el cierre de barra para confirmar/rechazar breakouts.

        Args:
            timeframe: timeframe de la barra cerrada (5m, 15m, 1h, etc.)
            close_price: precio de cierre de la barra
            high_price: máximo de la barra
            low_price: mínimo de la barra
            ts_ms: timestamp en ms

        Returns:
            Dict con indicadores de breakout confirmados.
        """
        result: dict[str, bool] = {}

        for period in PERIODS:
            confirm_tf = BREAKOUT_CONFIRM_TF.get(period)
            if confirm_tf is None:
                continue

            # Solo procesar si el timeframe de la barra coincide con el de confirmación
            if timeframe != confirm_tf:
                continue

            # ── HIGH breakout confirmation ───────────────────────────────
            bt_high = self._breakout[f"{period}_high"]
            if bt_high.state == _BreakoutState.PENDING:
                ref = bt_high.reference_level
                if close_price > ref:
                    # BREAKOUT CONFIRMED
                    result[f"price_high_{period}_breakout"] = True
                    bt_high.breakout_confirmed = True
                    bt_high.false_breakout_confirmed = False
                    bt_high.state = _BreakoutState.NONE
                elif close_price < ref:
                    # Close rechazó el nivel → false breakout pending
                    bt_high.state = _BreakoutState.FALSE_BREAKOUT_PENDING

            elif bt_high.state == _BreakoutState.FALSE_BREAKOUT_PENDING:
                ref = bt_high.reference_level
                if close_price < ref:
                    result[f"price_high_{period}_breakout_false"] = True
                    bt_high.false_breakout_confirmed = True
                    bt_high.breakout_confirmed = False
                bt_high.state = _BreakoutState.NONE

            # ── LOW breakout confirmation ────────────────────────────────
            bt_low = self._breakout[f"{period}_low"]
            if bt_low.state == _BreakoutState.PENDING:
                ref = bt_low.reference_level
                if close_price < ref:
                    # BREAKOUT CONFIRMED
                    result[f"price_low_{period}_breakout"] = True
                    bt_low.breakout_confirmed = True
                    bt_low.false_breakout_confirmed = False
                    bt_low.state = _BreakoutState.NONE
                elif close_price > ref:
                    bt_low.state = _BreakoutState.FALSE_BREAKOUT_PENDING

            elif bt_low.state == _BreakoutState.FALSE_BREAKOUT_PENDING:
                ref = bt_low.reference_level
                if close_price > ref:
                    result[f"price_low_{period}_breakout_false"] = True
                    bt_low.false_breakout_confirmed = True
                    bt_low.breakout_confirmed = False
                bt_low.state = _BreakoutState.NONE

        return result

    def _build_indicators(self) -> dict:
        """Construye el dict de indicadores actual."""
        result = {}
        price = self._current_price

        for period in PERIODS:
            h = self._high[period]
            lo = self._low[period]
            r = h - lo if h > 0 and lo != math.inf else 0.0

            # Indicadores existentes.
            # G-A-002: emit None (not an impossible sentinel price) while a
            # period has not been seeded/observed yet — project contract is
            # "None-on-warmup / None-on-absent-data" (see CLAUDE.md Fidelity).
            # _high inits to 0.0 (never becomes -inf in this tracker) and
            # _low inits to math.inf — guard both directions defensively.
            # NOTE: this diverges intentionally from the legacy engine's
            # backend/indicators/general/price_levels.py (separate, in-retiro
            # code path) which still emits the old 0.0/inf sentinels.
            result[f"price_high_{period}"] = h if (h > 0 and h != -math.inf) else None
            result[f"price_low_{period}"] = lo if lo != math.inf else None
            # PASS 2 fix: price_range_{period} still emitted the impossible
            # 0.0 sentinel while unseeded (h<=0 or lo==inf), the same
            # class of bug G-A-002 already fixed for price_high/price_low/
            # price_prev_high/price_prev_low above — a real range can never
            # be 0.0 the moment a period hasn't been observed yet. None-on-
            # warmup contract (CLAUDE.md Fidelity) now applies uniformly.
            result[f"price_range_{period}"] = round(r, 2) if (h > 0 and lo != math.inf) else None

            # Previous period levels (referencia para breakout)
            prev_h = self._prev_high[period]
            prev_l = self._prev_low[period]
            result[f"price_prev_high_{period}"] = prev_h if (prev_h > 0 and prev_h != -math.inf) else None
            result[f"price_prev_low_{period}"] = prev_l if (prev_l > 0 and prev_l != math.inf) else None

            # Price position pct (solo daily, weekly, monthly)
            if period in ("daily", "weekly", "monthly"):
                if r > 0 and lo != math.inf:
                    pct = (price - lo) / r * 100
                    result[f"price_position_{period}_pct"] = round(pct, 1)
                else:
                    # PASS 2 fix: explicit None when unseeded, instead of the
                    # key being silently absent — matches the None-on-warmup
                    # contract other keys in this method already follow.
                    result[f"price_position_{period}_pct"] = None

        return result

    def get_breakout_indicators(self, ts_ms: float) -> dict:
        """Retorna indicadores de tap y breakout actuales.

        Args:
            ts_ms: timestamp actual en ms.

        Returns:
            Dict con todos los indicadores de tap y breakout.
        """
        result = {}
        now_s = ts_ms / 1000.0 if ts_ms else 0.0

        for period in PERIODS:
            prev_h = self._prev_high[period]
            prev_l = self._prev_low[period]

            # TAP indicators (True si está dentro de la ventana de cooldown)
            if prev_h > 0:
                result[f"price_high_{period}_tap"] = self._tap.is_active(
                    f"high_{period}", now_s
                )
            else:
                result[f"price_high_{period}_tap"] = False

            if prev_l > 0:
                result[f"price_low_{period}_tap"] = self._tap.is_active(
                    f"low_{period}", now_s
                )
            else:
                result[f"price_low_{period}_tap"] = False

            # BREAKOUT indicators: True solo cuando confirmado por on_bar_close()
            bt_high = self._breakout[f"{period}_high"]
            bt_low = self._breakout[f"{period}_low"]

            result[f"price_high_{period}_breakout"] = bt_high.breakout_confirmed
            result[f"price_low_{period}_breakout"] = bt_low.breakout_confirmed
            result[f"price_high_{period}_breakout_false"] = bt_high.false_breakout_confirmed
            result[f"price_low_{period}_breakout_false"] = bt_low.false_breakout_confirmed

            bt_high.breakout_confirmed = False
            bt_low.breakout_confirmed = False
            bt_high.false_breakout_confirmed = False
            bt_low.false_breakout_confirmed = False

        return result

    def get_metadata(self) -> dict:
        meta = {}
        for p in PERIODS:
            meta[f"price_high_{p}"] = {"type": "float", "desc": f"Máximo del período {p}"}
            meta[f"price_low_{p}"] = {"type": "float", "desc": f"Mínimo del período {p}"}
            meta[f"price_range_{p}"] = {"type": "float", "desc": f"Rango {p}"}
            meta[f"price_prev_high_{p}"] = {
                "type": "float",
                "desc": f"Máximo del período {p} anterior (referencia breakout)",
            }
            meta[f"price_prev_low_{p}"] = {
                "type": "float",
                "desc": f"Mínimo del período {p} anterior (referencia breakout)",
            }
        for p in ("daily", "weekly", "monthly"):
            meta[f"price_position_{p}_pct"] = {
                "type": "float",
                "desc": f"Posición en rango {p} 0-100% (0=mínimo, 100=máximo)",
            }
        # Tap indicators
        for p in PERIODS:
            meta[f"price_high_{p}_tap"] = {
                "type": "bool",
                "desc": f"Precio tocó máximo {p} anterior (within {TAP_COOLDOWN_S}s cooldown)",
            }
            meta[f"price_low_{p}_tap"] = {
                "type": "bool",
                "desc": f"Precio tocó mínimo {p} anterior (within {TAP_COOLDOWN_S}s cooldown)",
            }
        # Breakout indicators
        for p in PERIODS:
            meta[f"price_high_{p}_breakout"] = {
                "type": "bool",
                "desc": f"Breakout confirmado sobre máximo {p} anterior",
            }
            meta[f"price_low_{p}_breakout"] = {
                "type": "bool",
                "desc": f"Breakout confirmado bajo mínimo {p} anterior",
            }
            meta[f"price_high_{p}_breakout_false"] = {
                "type": "bool",
                "desc": f"False breakout del máximo {p} anterior (wicks rechazadas)",
            }
            meta[f"price_low_{p}_breakout_false"] = {
                "type": "bool",
                "desc": f"False breakout del mínimo {p} anterior (wicks rechazadas)",
            }
        return meta
