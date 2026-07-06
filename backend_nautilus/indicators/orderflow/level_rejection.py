"""LevelRejectionCalculator — rechazo de precio en niveles clave del mercado.

Detecta cuando el precio toca un nivel de referencia (VPOC, VAH, VAL, VPOC desnudo,
VWAP) y confirma que hay rechazo real mediante delta shift en la ventana de observación.

Publicados al registry:
    level_rejection_long      bool   — nivel actuó como soporte (rebote alcista)
    level_rejection_short     bool   — nivel actuó como resistencia (rechazo bajista)
    level_rejection_level     float  — precio del nivel que generó el rechazo
    level_rejection_type      str    — "VPOC" | "VAH" | "VAL" | "NAKED_VPOC" | "VWAP"
    level_rejection_watching  bool   — ventana de observación activa (debug)
    level_rejection_watch_type str   — tipo de nivel siendo observado (debug)
"""
from __future__ import annotations

from typing import Optional

# ── Defaults configurables ──────────────────────────────────────────────────────
_PROXIMITY_PCT: float = 0.15   # 0.15 % ≈ $75 en $50 k BTC. Ajustar en Paso 6.
_WINDOW_S: float = 45.0        # segundos máx de observación post-toque
_MIN_DELTA: float = 30.0       # BTC de delta contrario para confirmar sin absorción
_TTL_S: float = 120.0          # segundos que el resultado se mantiene True

# Prioridad de nivel: VPOC gana si hay overlap de zonas
_LEVEL_PRIORITY: dict[str, int] = {
    "VPOC": 1,
    "VAH": 2,
    "VAL": 3,
    "NAKED_VPOC": 4,
    "VWAP": 5,
}


class LevelRejectionCalculator:
    """Detecta rechazos de precio en niveles de referencia.

    Opera en dos fases:

    1. **Apertura de ventana**: el precio entra dentro de `proximity_pct` de un nivel
       conocido (VPOC, VAH, VAL, VPOC desnudo o VWAP).

    2. **Confirmación**: dentro de `observation_window_s` segundos, se debe cumplir
       al menos UNA de las dos condiciones:
       - El micro-delta acumulado en la ventana revierte ≥ `min_delta_shift` BTC
         en dirección opuesta al approach.
       - Hay absorción pasiva activa (flag del Módulo 3.2) Y el delta es coherente.

    El resultado se publica con TTL: permanece True durante `result_ttl_s` segundos,
    luego se limpia automáticamente. Así el motor de señales lo puede evaluar igual
    que cualquier otro indicador booleano.

    Integración:
        - `set_reference_levels(levels)` → llamar en on_period_close() con niveles del footprint.
        - `set_vwap(price)` → llamar cuando el módulo general actualice el VWAP de sesión.
        - `add_trade(trade)` → llamar en process_trade() (acumula delta solo si watching).
        - `update(price, now_ts, passive_absorbed)` → llamar en _update_realtime_indicators().
        - `get_indicators()` → publicar al registry.
    """

    def __init__(
        self,
        proximity_pct: float = _PROXIMITY_PCT,
        observation_window_s: float = _WINDOW_S,
        min_delta_shift: float = _MIN_DELTA,
        result_ttl_s: float = _TTL_S,
    ) -> None:
        self._proximity_pct = proximity_pct
        self._observation_window_s = observation_window_s
        self._min_delta_shift = min_delta_shift
        self._result_ttl_s = result_ttl_s

        # Niveles de referencia — inyectados desde module.py al cierre de vela
        self._reference_levels: list[dict] = []

        # Estado de la ventana de observación activa
        self._watching: bool = False
        self._watch_start_ts: float = 0.0
        self._watch_level: float = 0.0
        self._watch_level_type: str = ""
        # "FROM_ABOVE" → precio vino de arriba → rebote esperado es alcista (LONG)
        # "FROM_BELOW" → precio vino de abajo → rechazo esperado es bajista (SHORT)
        self._watch_approach: str = ""
        self._micro_delta: float = 0.0   # delta acumulado dentro de la ventana

        # Resultado confirmado (publicado con TTL)
        self._result_long: bool = False
        self._result_short: bool = False
        self._result_level: Optional[float] = None
        self._result_type: Optional[str] = None
        self._result_ts: float = 0.0

    # ── Inyección de niveles ───────────────────────────────────────────────────

    def set_reference_levels(self, levels: list[dict]) -> None:
        """Reemplaza los niveles de referencia activos.

        Args:
            levels: lista de {"price": float, "type": "VPOC"|"VAH"|"VAL"|"NAKED_VPOC"|"VWAP"}.
                    Niveles con price ≤ 0 se ignoran.
        """
        valid = [lv for lv in levels if lv.get("price") and lv["price"] > 0]
        # Mantener VWAP si ya estaba registrado y no viene en la nueva lista
        vwap_existing = [lv for lv in self._reference_levels if lv["type"] == "VWAP"]
        vwap_incoming_types = {lv["type"] for lv in valid}
        if "VWAP" not in vwap_incoming_types:
            valid.extend(vwap_existing)
        self._reference_levels = sorted(
            valid,
            key=lambda lv: _LEVEL_PRIORITY.get(lv["type"], 99),
        )

    def set_vwap(self, price: float) -> None:
        """Actualiza o inserta el VWAP de sesión en la lista de niveles.

        Diseñado para ser llamado desde fuera del módulo orderflow (ej: main.py
        o el módulo general) cuando el VWAP de sesión se actualice.

        Args:
            price: precio del VWAP de sesión. Si 0 o negativo, elimina el nivel.
        """
        self._reference_levels = [lv for lv in self._reference_levels if lv["type"] != "VWAP"]
        if price and price > 0:
            self._reference_levels.append({"price": price, "type": "VWAP"})
            self._reference_levels.sort(key=lambda lv: _LEVEL_PRIORITY.get(lv["type"], 99))

    # ── Procesamiento de trades ────────────────────────────────────────────────

    def add_trade(self, trade: dict) -> None:
        """Acumula micro-delta en la ventana activa.

        Fuera de ventana es no-op (O(1), sin coste relevante).

        Args:
            trade: dict estándar del aggTrade stream con keys
                   "quantity" (float) e "is_buyer_maker" (bool).
        """
        if not self._watching:
            return
        qty = trade.get("quantity", 0.0)
        # is_buyer_maker=False → agresivo comprador → delta positivo
        if not trade.get("is_buyer_maker", True):
            self._micro_delta += qty
        else:
            self._micro_delta -= qty

    # ── Evaluación periódica ───────────────────────────────────────────────────

    def update(
        self,
        price: float,
        now_ts: float,
        passive_absorbed: bool = False,
    ) -> None:
        """Evalúa el estado del rechazo. Llamar cada ~5s.

        Usa `now_ts` del timestamp del exchange (no time.time()) para que funcione
        correctamente en backtest sin introducir el bug de reloj de pared.

        Args:
            price: precio actual (último trade o mark price).
            now_ts: timestamp en segundos Unix desde el exchange.
            passive_absorbed: True si el Módulo 3.2 reporta passive_absorption_active.
        """
        if not price or price <= 0 or now_ts is None or now_ts <= 0:
            return

        # ── Paso 1: expirar resultado anterior si superó TTL ───────────────────
        if (self._result_long or self._result_short) and self._result_ts > 0:
            if now_ts - self._result_ts >= self._result_ttl_s:
                self._clear_result()

        # ── Paso 2: sin ventana activa → buscar proximidad ─────────────────────
        if not self._watching:
            matched = self._find_proximity_level(price)
            if matched:
                self._open_window(price, matched, now_ts)
            return

        # ── Paso 3: ventana activa → verificar timeout ─────────────────────────
        elapsed = now_ts - self._watch_start_ts
        if elapsed > self._observation_window_s:
            self._close_window()
            # Reusar este mismo tick para buscar nueva ventana
            matched = self._find_proximity_level(price)
            if matched:
                self._open_window(price, matched, now_ts)
            return

        # ── Paso 4: dentro de ventana → verificar confirmación ─────────────────
        confirmed, direction = self._check_confirmation(passive_absorbed)
        if confirmed:
            self._confirm(direction, now_ts)

    # ── Helpers privados ───────────────────────────────────────────────────────

    def _find_proximity_level(self, price: float) -> Optional[dict]:
        """Devuelve el nivel de mayor prioridad dentro del rango de proximidad."""
        for lv in self._reference_levels:
            level_price = lv["price"]
            if level_price <= 0:
                continue
            dist_pct = abs(price - level_price) / level_price * 100
            if dist_pct <= self._proximity_pct:
                return lv
        return None

    def _open_window(self, price: float, level: dict, now_ts: float) -> None:
        self._watching = True
        self._watch_start_ts = now_ts
        self._watch_level = level["price"]
        self._watch_level_type = level["type"]
        # Precio por encima → vino de arriba → si rebota es soporte → señal LONG
        # Precio por debajo → vino de abajo → si rechaza es resistencia → señal SHORT
        self._watch_approach = "FROM_ABOVE" if price >= level["price"] else "FROM_BELOW"
        self._micro_delta = 0.0

    def _close_window(self) -> None:
        self._watching = False
        self._watch_level = 0.0
        self._watch_level_type = ""
        self._watch_approach = ""
        self._micro_delta = 0.0

    def _check_confirmation(self, passive_absorbed: bool) -> tuple[bool, str]:
        """Evalúa si hay suficiente evidencia de rechazo en la ventana activa.

        FROM_ABOVE → nivel como soporte → delta positivo esperado → señal LONG
        FROM_BELOW → nivel como resistencia → delta negativo esperado → señal SHORT
        """
        if self._watch_approach == "FROM_ABOVE":
            # Confirmación completa: delta shift suficiente
            if self._micro_delta >= self._min_delta_shift:
                return True, "LONG"
            # Confirmación suave: absorción pasiva + cualquier presión compradora
            if passive_absorbed and self._micro_delta > 0:
                return True, "LONG"

        elif self._watch_approach == "FROM_BELOW":
            if self._micro_delta <= -self._min_delta_shift:
                return True, "SHORT"
            if passive_absorbed and self._micro_delta < 0:
                return True, "SHORT"

        return False, ""

    def _confirm(self, direction: str, now_ts: float) -> None:
        self._result_long = direction == "LONG"
        self._result_short = direction == "SHORT"
        self._result_level = self._watch_level
        self._result_type = self._watch_level_type
        self._result_ts = now_ts
        self._close_window()

    def _clear_result(self) -> None:
        self._result_long = False
        self._result_short = False
        self._result_level = None
        self._result_type = None
        self._result_ts = 0.0

    # ── API pública ────────────────────────────────────────────────────────────

    def get_indicators(self) -> dict:
        """Estado actual listo para publicar al registry."""
        return {
            "level_rejection_long": self._result_long,
            "level_rejection_short": self._result_short,
            "level_rejection_level": self._result_level,
            "level_rejection_type": self._result_type,
            "level_rejection_watching": self._watching,
            "level_rejection_watch_type": self._watch_level_type if self._watching else None,
        }
