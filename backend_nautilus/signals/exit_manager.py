"""exit_manager.py — Modelos de posición abierta, señales de salida y gestor de salidas.

Extiende los modelos existentes en models.py sin duplicarlos:
  - ``OpenPosition`` reemplaza los primitivos ``position_open`` / ``position_strategy``
    de engine.py, agregando entry_price, SL activo, TP1/TP2, trailing state, etc.
  - ``ExitSignal`` describe una señal de cierre (razón, precio, % a cerrar).
  - ``ExitConfig`` agrupa la configuración NUEVA de salidas (trailing, partial, contexto,
    time-based). NO duplica StopLossConfig ni TakeProfitConfig — los niveles SL/TP
    se leen del ``Signal`` emitido por el motor.
  - ``ExitManager`` evalúa 6 mecanismos de salida en orden de prioridad y retorna
    un ``ExitSignal`` o None (mantener posición).

Dependencias de models.py:
  - ``Signal`` (para ``from_signal``)
  - ``SignalType`` (para interpretar la dirección)

Nota sobre exit_conditions del YAML:
  El ExitManager NO reemplaza _check_exit_conditions() de engine.py. Los mecanismos
  son complementarios: engine llama a ExitManager primero (SL/TP/trailing/contexto),
  y si no hay ExitSignal, evalúa las exit_conditions del YAML como hasta ahora.

Ported from backend/signals/exit_manager.py:
  - Dropped FreshnessTracker import (always None in backtest).
  - Import paths: backend. → backend_nautilus.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, List, Optional

from backend_nautilus.signals.models import ExitConfig
from backend_nautilus.utils.logger import get_logger

if TYPE_CHECKING:
    from backend_nautilus.signals.models import Signal
    from backend_nautilus.signals.context_state import ContextState
    from backend_nautilus.registry.bridge import RegistryBridge

logger = get_logger("signals.exit_manager")


# ── Señal de cierre ────────────────────────────────────────────────────────────

@dataclass
class ExitSignal:
    """Describe una señal de cierre de posición generada por el ExitManager.

    Diferente de ``Signal`` de models.py (que describe apertura): esta clase
    sólo se usa internamente para comunicar la decisión de salida.
    """

    reason: str
    # Razones disponibles:
    #   "stop_loss"             → precio tocó el SL actual (fijo o trailing)
    #   "trailing_stop"         → precio tocó el trailing stop activado
    #   "take_profit_1"         → precio alcanzó TP1 (puede ser cierre parcial)
    #   "take_profit_2"         → precio alcanzó TP2 (cierre del remanente)
    #   "context_invalidation"  → contexto 4H se invalidó mientras posición abierta
    #   "max_hold_time"         → se superó max_hold_seconds
    #   "tape_exhaustion"       → agotamiento detectado por Módulo 3.2
    #   "exit_condition"        → condición del YAML de exit_conditions se cumplió

    exit_price: float
    # Precio al que se ejecutaría la salida (puede ser el SL, TP, o precio actual).

    close_pct: float = 100.0
    # Porcentaje de la posición a cerrar:
    #   100.0 = cierre total
    #   50.0  = cierre parcial (ej: tp1_close_pct)

    details: str = ""
    # Descripción legible de la razón (para logs y UI).

    pnl_pct: float = 0.0
    # PnL estimado en % sobre el capital usado en esta posición.
    # Calculado como indicativo — el valor definitivo lo calcula el simulador/ejecutor.


# ── Estado de posición abierta ─────────────────────────────────────────────────

@dataclass
class OpenPosition:
    """Estado completo de una posición abierta.

    Reemplaza los primitivos ``position_open: str`` y ``position_strategy: str``
    de engine.py. Contiene todo lo necesario para monitorear SL/TP, trailing
    y partial exits durante el ciclo de vida de la posición.
    """

    strategy_name: str
    direction: str
    # "LONG" | "SHORT"

    entry_price: float
    entry_time_ms: float

    initial_sl: float
    # SL original al abrir. No cambia durante la posición — sirve para calcular R.
    current_sl: float
    # SL activo. Puede moverse si el trailing está activado.

    tp1_price: float
    # Precio objetivo de TP1. Al alcanzarlo se cierra tp1_close_pct de la posición.
    tp2_price: Optional[float] = None
    # Precio objetivo de TP2. Si es None, no hay segundo objetivo.

    position_size_pct: float = 100.0
    # Porcentaje del capital asignado a esta posición (viene de Signal.position_size_pct).

    convergence_score: int = 0

    # ── Trailing state ────────────────────────────────────────────────────────
    trailing_activated: bool = False
    # True cuando el precio ha superado trailing_activation_rr × R.
    highest_price: float = 0.0
    # Para LONG: precio máximo alcanzado desde la apertura (referencia trailing).
    lowest_price: float = field(default_factory=lambda: float("inf"))
    # Para SHORT: precio mínimo alcanzado desde la apertura (referencia trailing).

    # ── Partial close tracking ────────────────────────────────────────────────
    tp1_hit: bool = False
    # True cuando TP1 ya fue alcanzado y se ejecutó el cierre parcial.
    remaining_pct: float = 100.0
    # Porcentaje de la posición original que sigue abierta.
    # Empieza en 100.0. Después de un cierre parcial en TP1 pasa a (100 - tp1_close_pct).

    # ── Config ────────────────────────────────────────────────────────────────
    exit_config: Optional[ExitConfig] = None
    # Configuración de salidas para esta posición. Si None, solo se usan SL/TP fijos
    # y las exit_conditions del YAML.

    # ── Macro regime restriction (A1: context_invalidation) ─────────────────────
    allowed_market_modes: List[str] = field(default_factory=list)
    # Los market modes 4H bajo los cuales la ESTRATEGIA que abrió esta posición
    # permite operar (copiado de Strategy.allowed_market_modes en from_signal).
    # Lo usa _check_context_invalidation: si el modo 4H actual cae FUERA de este
    # set (y es un modo real, no UNKNOWN), la red de seguridad macro cierra la
    # posición. Set VACÍO = sin restricción = context_invalidation nunca cierra
    # por modo (nada contra qué invalidar). Un set con los 4 modos equivale a
    # "sin restricción" en la práctica (todo modo real está adentro).

    # ── Propiedades derivadas ─────────────────────────────────────────────────

    @property
    def risk_r(self) -> float:
        """Tamaño del riesgo inicial (R) en valor absoluto del precio."""
        return abs(self.entry_price - self.initial_sl)

    def calc_rr(self, current_price: float) -> float:
        """Calcula el R:R actual respecto al SL original."""
        if self.risk_r == 0:
            return 0.0
        if self.direction == "LONG":
            return (current_price - self.entry_price) / self.risk_r
        return (self.entry_price - current_price) / self.risk_r

    def calc_pnl_pct(self, current_price: float) -> float:
        """Calcula el PnL estimado en % sobre el capital asignado."""
        if self.entry_price == 0:
            return 0.0
        if self.direction == "LONG":
            return (current_price - self.entry_price) / self.entry_price * 100
        return (self.entry_price - current_price) / self.entry_price * 100

    def update_extremes(self, price: float) -> None:
        """Actualiza highest_price / lowest_price con el precio actual.

        Llamar en cada tick de precio para mantener el estado de trailing.
        """
        if price > self.highest_price:
            self.highest_price = price
        if price < self.lowest_price:
            self.lowest_price = price

    # ── Constructor desde Signal ───────────────────────────────────────────────

    @classmethod
    def from_signal(
        cls,
        signal: "Signal",
        exit_config: Optional[ExitConfig] = None,
        allowed_market_modes: Optional[List[str]] = None,
    ) -> "OpenPosition":
        """Crea un OpenPosition a partir de un Signal emitido por el motor.

        Notas sobre campos de Signal (definidos en models.py):
          - ``signal.type``            → SignalType enum; usar ``.value`` para str
          - ``signal.entry_price``     → Optional[float]; fallback a signal.price
          - ``signal.stop_loss``       → Optional[float]; 0.0 si no hay SL configurado
          - ``signal.take_profit``     → Optional[float]; 0.0 si no hay TP
          - ``signal.take_profit_2``   → Optional[float]; puede ser None
          - ``signal.position_size_pct`` → Optional[float]; fallback a 100.0

        ``allowed_market_modes`` (A1): los modos 4H permitidos por la estrategia
        que emitió la señal. El caller (yaml_signal_strategy) lo pasa desde
        ``strategy.allowed_market_modes`` para que la red de seguridad macro
        (_check_context_invalidation) sepa contra qué set invalidar. None/omitido
        → set vacío = sin restricción (context_invalidation nunca cierra por modo).
        """
        direction = signal.type.value  # "LONG" | "SHORT"
        entry = signal.entry_price if signal.entry_price is not None else signal.price
        sl = signal.stop_loss if signal.stop_loss is not None else 0.0
        tp1 = signal.take_profit if signal.take_profit is not None else 0.0
        size_pct = signal.position_size_pct if signal.position_size_pct is not None else 100.0

        pos = cls(
            strategy_name=signal.strategy_name,
            direction=direction,
            entry_price=entry,
            entry_time_ms=signal.timestamp,
            initial_sl=sl,
            current_sl=sl,
            tp1_price=tp1,
            tp2_price=signal.take_profit_2,
            position_size_pct=size_pct,
            convergence_score=signal.convergence_score,
            exit_config=exit_config,
            allowed_market_modes=list(allowed_market_modes) if allowed_market_modes else [],
        )

        # Inicializar extremes con el precio de entrada
        pos.highest_price = entry
        pos.lowest_price = entry

        return pos


# ── Gestor de salidas ──────────────────────────────────────────────────────────

class ExitManager:
    """Evalúa 6 mecanismos de salida en orden de prioridad.

    Stateless: todo el estado mutable vive en ``OpenPosition``.
    El ExitManager solo lee el registry para indicadores de confluencia
    (exhaustion, VPOC para structure trailing).

    Orden de evaluación:
      1. Stop Loss fijo / trailing ya activado  (protección de capital — máxima prioridad)
      2. Take Profit 1  (cierre parcial si tp1_close_pct < 100)
      3. Take Profit 2  (cierra el remanente tras TP1)
      4. Trailing stop  (actualiza el SL y verifica si fue golpeado)
      5. Invalidación de contexto 4H
      6. Max hold time
      7. Tape exhaustion (solo si en profit)
    """

    def __init__(
        self,
        registry: "RegistryBridge",
        freshness_tracker=None,
    ) -> None:
        self.registry = registry
        # None en backtest — todos los checks de frescura se omiten.
        self._freshness_tracker = freshness_tracker
        self._backtest_mode: bool = False

    def _info(self, msg: str, *args) -> None:
        (logger.debug if self._backtest_mode else logger.info)(msg, *args)

    def _warning(self, msg: str, *args) -> None:
        (logger.debug if self._backtest_mode else logger.warning)(msg, *args)

    # ── Método principal ───────────────────────────────────────────────────────

    def check_exit(
        self,
        position: OpenPosition,
        current_price: float,
        context: "ContextState",
        now_ms: float,
        price_levels_owned_externally: bool = False,
        skip_condition_exits: bool = False,
    ) -> Optional[ExitSignal]:
        """Evalúa todas las condiciones de salida y retorna la primera que dispara.

        Retorna ``None`` si ninguna condición se cumple (mantener posición).
        La llamada es idempotente — no muta ``position`` excepto en
        ``_update_trailing()`` donde actualiza el SL móvil y los watermarks.

        ``price_levels_owned_externally`` (Opción A / bracket mode): cuando True, los
        chequeos de NIVEL DE PRECIO (SL, TP1, TP2, trailing) se SALTEAN porque el
        SimulatedExchange los resuelve intrabar vía órdenes nativas. Solo se evalúan
        las condiciones independientes del nivel (context_invalidation, max_hold,
        exhaustion). El trailing por nivel queda pendiente de portar a modify nativo
        (Phase 4), por eso también se saltea aquí.

        ``skip_condition_exits`` (C2 — compat directional-bias fix): cuando True, los
        chequeos price-INDEPENDIENTES (context_invalidation, max_hold, exhaustion) se
        SALTEAN, dejando SOLO los price-DEPENDIENTES (SL/TP/trailing). Lo usa el poll
        compat de barra (yaml_signal_strategy) en los pasos seg_low/seg_high para que
        un exit disparado por tiempo/estado NO se contabilice al precio EXTREMO de la
        barra (un max_hold en el seg_low bookearía al LOW → sesgo direccional). Esas
        condiciones se evalúan una sola vez en el paso seg_close (precio neutro),
        igual que el carril nativo. Ortogonal a ``price_levels_owned_externally``.
        """
        config = position.exit_config or ExitConfig()
        _ft = self._freshness_tracker  # alias local para brevedad

        # ── 0. FRESHNESS GATE — precio fresco es la base de SL/TP/trailing ────
        # Si aggTrade está stale no podemos confiar en current_price para comparar
        # contra niveles de SL/TP → solo permitimos context_invalidation (que
        # depende del ContextState, ya calculado al cierre de vela 4H).
        _price_fresh = _ft is None or _ft.is_fresh("aggTrade", now_ms)
        if not _price_fresh:
            self._warning(
                "[%s] aggTrade stale — precio no confiable. Solo context invalidation + max_hold.",
                position.strategy_name,
            )
            # Under a stale aggTrade stream current_price cannot be trusted for any
            # PRICE-based exit (SL/TP/trailing/exhaustion), so none of those run here.
            # But two exits are price-INDEPENDENT and must still fire, otherwise a
            # stale stream (e.g. a WS reconnect) could trap a live position open
            # indefinitely — in live-native the ExitManager is the ONLY exit path:
            #   1. context_invalidation (macro 4H, computed at bar close) — priority
            #   2. max_hold_time (purely time-based on sim-time now_ms)
            #
            # NOTE: this branch does NOT consult `skip_condition_exits` (the C2 debias
            # flag, #212). That is deliberate and unreachable-by-construction: the
            # seg-sweep that sets `skip_condition_exits=True` runs only in the BACKTEST
            # compat/cache lanes where `_ft is None` (so `_price_fresh` is always True
            # and this branch is never entered), and LIVE never uses the seg-sweep
            # (`skip_condition_exits` stays its default False). If a future change ever
            # wires a live-style freshness tracker into the backtest seg-sweep, honor
            # `skip_condition_exits` here too. See docs/ADR/ADR-0009 "Known limitations".
            # Keep context_invalidation macro-priority FIRST, then max_hold. Same
            # sim-time source (now_ms) — no wall-clock introduced.
            if config.exit_on_context_invalidation:
                ctx_exit = self._check_context_invalidation(
                    position, current_price, context, config, now_ms
                )
                if ctx_exit:
                    return ctx_exit
            return self._check_max_hold(position, current_price, config, now_ms)

        # ── 1. STOP LOSS — prioridad máxima, protección de capital ────────────
        # FIX CRÍTICO: engine.py nunca comparaba precio vs SL en live.
        # Este es el primer chequeo en cada evaluación de 5s.
        if (not price_levels_owned_externally and position.current_sl
                and self._is_sl_hit(position, current_price)):
            pnl = self._calc_pnl_pct(position, position.current_sl)
            # FIX G (exit-reason label parity): un SL que el trailing DESPLAZÓ, al ser
            # tocado, es económicamente un trailing_stop — no el SL original. El step 4
            # (y el carril nativo de breach) ya lo etiquetan "trailing_stop"; este step 1
            # corre PRIMERO, así que sin esto un SL trailing-raised bookeaba "stop_loss"
            # y los breakdowns de WR por-razón divergían backtest↔live. Solo label —
            # exit_price/close_pct/pnl no cambian.
            _sl_was_trailing_raised = (
                position.trailing_activated
                and position.current_sl != position.initial_sl
            )
            reason = "trailing_stop" if _sl_was_trailing_raised else "stop_loss"
            self._info(
                "[%s] %s hit — dir=%s price=%.2f sl=%.2f pnl=%.2f%%",
                position.strategy_name,
                "Trailing SL" if _sl_was_trailing_raised else "SL",
                position.direction,
                current_price, position.current_sl, pnl,
            )
            return ExitSignal(
                reason=reason,
                exit_price=position.current_sl,
                close_pct=100.0,
                pnl_pct=pnl,
                details=f"{'Trailing SL' if _sl_was_trailing_raised else 'SL'} hit at {position.current_sl:.2f}",
            )

        # ── 2. TAKE PROFIT 1 ──────────────────────────────────────────────────
        if not price_levels_owned_externally and not position.tp1_hit and position.tp1_price:
            if self._is_tp_hit(position, current_price, position.tp1_price):
                close_pct = config.tp1_close_pct
                pnl = self._calc_pnl_pct(position, position.tp1_price)
                self._info(
                    "[%s] TP1 hit — dir=%s price=%.2f tp1=%.2f close=%.0f%% pnl=%.2f%%",
                    position.strategy_name, position.direction,
                    current_price, position.tp1_price, close_pct, pnl,
                )
                return ExitSignal(
                    reason="take_profit_1",
                    exit_price=position.tp1_price,
                    close_pct=close_pct,
                    pnl_pct=pnl,
                    details=f"TP1 at {position.tp1_price:.2f} ({close_pct:.0f}% close)",
                )

        # ── 3. TAKE PROFIT 2 — solo si TP1 ya fue ejecutado ──────────────────
        if not price_levels_owned_externally and position.tp1_hit and position.tp2_price:
            if self._is_tp_hit(position, current_price, position.tp2_price):
                pnl = self._calc_pnl_pct(position, position.tp2_price)
                self._info(
                    "[%s] TP2 hit — dir=%s price=%.2f tp2=%.2f pnl=%.2f%%",
                    position.strategy_name, position.direction,
                    current_price, position.tp2_price, pnl,
                )
                return ExitSignal(
                    reason="take_profit_2",
                    exit_price=position.tp2_price,
                    close_pct=100.0,
                    pnl_pct=pnl,
                    details=f"TP2 at {position.tp2_price:.2f} (cierre total del remanente)",
                )

        # ── 4. TRAILING STOP — actualizar watermarks, desplazar SL, verificar ─
        if config.trailing_enabled and not price_levels_owned_externally:
            # Price freshness (aggTrade) is already guaranteed by the step 0 gate.
            # Breakeven and percentage trailing are price-only — they run regardless
            # of depth freshness. Structure trailing (which reads VPOC/VWAP from the
            # registry) defers internally when depth is stale (see _update_trailing).
            self._update_trailing(position, current_price, config, now_ms)
            # Re-chequear SL contra el nivel actual (puede estar activado de ticks
            # anteriores aunque no se haya movido este ciclo)
            if position.trailing_activated and self._is_sl_hit(position, current_price):
                pnl = self._calc_pnl_pct(position, position.current_sl)
                self._info(
                    "[%s] Trailing SL hit — dir=%s price=%.2f trailing_sl=%.2f pnl=%.2f%%",
                    position.strategy_name, position.direction,
                    current_price, position.current_sl, pnl,
                )
                return ExitSignal(
                    reason="trailing_stop",
                    exit_price=position.current_sl,
                    close_pct=100.0,
                    pnl_pct=pnl,
                    details=f"Trailing SL hit at {position.current_sl:.2f}",
                )

        # ── 5. INVALIDACIÓN DE CONTEXTO ───────────────────────────────────────
        # C2: price-INDEPENDENT — skipped on the compat bar poll's seg_low/seg_high
        # passes so a state-triggered exit books at seg_close, not the bar extreme.
        if not skip_condition_exits and config.exit_on_context_invalidation:
            ctx_exit = self._check_context_invalidation(
                position, current_price, context, config, now_ms
            )
            if ctx_exit:
                return ctx_exit

        # ── 6. MAX HOLD TIME ──────────────────────────────────────────────────
        # Shared helper (_check_max_hold) — identical logic to the step-0 stale
        # branch so the two never diverge. C2: price-INDEPENDENT — see step 5.
        if not skip_condition_exits:
            max_hold_exit = self._check_max_hold(position, current_price, config, now_ms)
            if max_hold_exit:
                return max_hold_exit

        # ── 7. TAPE EXHAUSTION — solo si estamos en profit y depth es fresco ───
        # FIDELITY (PR3-3.2, INTENTIONAL — do NOT "un-invert" this gate): the
        # tape-exhaustion exit depends on M3.2 depth, which is SCREENING-only
        # and NOT fidelity-validated for paper/real. So a depth-based exit only
        # fires when depth is *provably fresh*: `_ft is not None AND is_fresh`.
        #   • backtest → `_ft is None` → depth treated as UNAVAILABLE → skip
        #     (asserted by test_paper_unattended_ac.TestExitManagerStaleDepth::
        #     test_freshness_tracker_none_treated_as_depth_unavailable). Not
        #     firing a depth exit in backtest is the conservative, fidelity-safe
        #     choice — a backtest must not book profits from a depth exit that
        #     would not reliably reproduce in live.
        #   • live → tracker present but "depth" is never touch()ed yet (pending
        #     P1.3 depth-live plumbing) → is_fresh() False → also skipped.
        # Consequence: `exit_on_exhaustion: true` is a no-op until depth-live
        # freshness is wired (P1.3). This is by design, not a bug.
        if not skip_condition_exits and config.exit_on_exhaustion:
            _depth_fresh_ex = _ft is not None and _ft.is_fresh("depth", now_ms)
            if not _depth_fresh_ex:
                logger.debug(
                    "[%s] Tape exhaustion omitida — source 'depth' stale or unavailable",
                    position.strategy_name,
                )
            elif self._check_tape_exhaustion(position, current_price):
                pnl = self._calc_pnl_pct(position, current_price)
                self._info(
                    "[%s] Tape exhaustion — dir=%s price=%.2f pnl=%.2f%%",
                    position.strategy_name, position.direction, current_price, pnl,
                )
                return ExitSignal(
                    reason="tape_exhaustion",
                    exit_price=current_price,
                    close_pct=100.0,
                    pnl_pct=pnl,
                    details="Exhaustion detectado por Módulo 3.2 (en profit)",
                )

        return None  # Mantener posición

    # ── Max hold time (time-based, price-independent) ─────────────────────────

    def _check_max_hold(
        self,
        position: OpenPosition,
        current_price: float,
        config: ExitConfig,
        now_ms: float,
    ) -> Optional[ExitSignal]:
        """Evalúa la salida por max_hold_time, que es PURAMENTE temporal.

        Depende sólo de sim-time (``now_ms``) y ``position.entry_time_ms`` — NO
        necesita precio fresco. Por eso puede dispararse incluso bajo un aggTrade
        stale (rama step-0): la estimación de PnL usa el último ``current_price``
        conocido (que PUEDE estar stale bajo esa rama), pero el TRIGGER en sí es
        puramente temporal, así que un market exit por tiempo sigue siendo correcto.

        Factorizado para que la rama stale (step 0) y el step 6 compartan la MISMA
        lógica y no puedan divergir. Sim-time únicamente — nunca wall-clock.
        """
        if config.max_hold_seconds <= 0:
            return None
        hold_s = (now_ms - position.entry_time_ms) / 1000
        if hold_s < config.max_hold_seconds:
            return None
        pnl = self._calc_pnl_pct(position, current_price)
        self._info(
            "[%s] Max hold time — held %.0fs (max %ds) pnl=%.2f%%",
            position.strategy_name, hold_s, config.max_hold_seconds, pnl,
        )
        return ExitSignal(
            reason="max_hold_time",
            exit_price=current_price,
            close_pct=100.0,
            pnl_pct=pnl,
            details=f"Held {hold_s:.0f}s (max: {config.max_hold_seconds}s)",
        )

    # ── Helpers de comparación precio/nivel ───────────────────────────────────

    def _is_sl_hit(self, position: OpenPosition, price: float) -> bool:
        """Retorna True si el precio cruzó el SL actual."""
        if position.direction == "LONG":
            return price <= position.current_sl
        return price >= position.current_sl

    def _is_tp_hit(
        self, position: OpenPosition, price: float, tp_level: float
    ) -> bool:
        """Retorna True si el precio alcanzó el nivel de TP dado."""
        if position.direction == "LONG":
            return price >= tp_level
        return price <= tp_level

    def _calc_pnl_pct(self, position: OpenPosition, exit_price: float) -> float:
        """Calcula el PnL estimado en % sobre el precio de entrada."""
        if position.entry_price == 0:
            return 0.0
        if position.direction == "LONG":
            return (exit_price - position.entry_price) / position.entry_price * 100
        return (position.entry_price - exit_price) / position.entry_price * 100

    def _current_rr(
        self, position: OpenPosition, price: float, risk: float
    ) -> float:
        """Calcula el R:R actual respecto al riesgo inicial."""
        if risk == 0:
            return 0.0
        if position.direction == "LONG":
            return (price - position.entry_price) / risk
        return (position.entry_price - price) / risk

    # ── Invalidación de contexto ──────────────────────────────────────────────

    def _check_context_invalidation(
        self,
        position: OpenPosition,
        current_price: float,
        context: "ContextState",
        config: ExitConfig,
        now_ms: float,
    ) -> Optional[ExitSignal]:
        """Cerrar si el régimen macro 4H ya no permite la dirección de esta posición.

        BEHAVIORAL CHANGE (A1, context-invalidation-noop-fix): antes esto usaba
        ``context.allows_direction(direction)``, cuyo permiso lo calcula
        ``ContextState.compute_permissions`` con los CUATRO market modes
        (context_evaluator._DEFAULT_ALLOWED_MODES). Como todo modo REAL cae dentro
        de ese set, ``allows_direction`` devolvía True para cualquier régimen real
        y el chequeo NUNCA disparaba: ``exit_config.context_invalidation`` era una
        red de seguridad macro documentada pero MUERTA (no-op). Ahora se compara
        contra el ``allowed_market_modes`` de la PROPIA estrategia (persistido en
        la posición al abrir): si el modo 4H actual es un modo real FUERA de ese
        set, se cierra la posición.

        Consecuencia (owner al tanto): las posiciones ahora SÍ cierran ante un flip
        de régimen → el PnL/WR del backtest CAMBIA → hay que re-screenear las
        estrategias afectadas.

        Invariante REAL de seguridad (FIX 3 — corrección de docstring): NO existe
        un centinela "warmup = UNKNOWN". ``MarketModeClassifier`` siembra
        ``current_mode = RANGE`` y DEVUELVE RANGE (un modo real, no UNKNOWN) durante
        el warmup (< 6 barras de 4h). Lo que realmente protege el warmup es la
        SIMETRÍA DEL ENTRY-GATE: una posición sólo puede ABRIRSE en un modo que la
        estrategia permite (trigger_evaluator filtra ``context.market_mode in
        strategy.allowed_market_modes`` en la entrada). Entonces un warmup que se
        presenta como RANGE sólo puede tener una posición abierta si la estrategia
        PERMITE RANGE — y RANGE es entonces un modo permitido real → no se cierra.
        El guard ``UNKNOWN/None`` de abajo es defensa-en-profundidad inofensiva
        (nunca dispara contra un valor de warmup real), no el mecanismo de warmup.

        Una estrategia sin restricción de ``allowed_market_modes`` (set vacío) nunca
        se invalida por modo — no hay nada contra qué invalidar.
        """
        allowed = position.allowed_market_modes
        if not allowed:
            # Sin restricción persistida → nada contra qué invalidar (preserva el
            # comportamiento previo para estrategias sin restricción de modo).
            return None

        # FIX F (context stale/invalid trust guard): fail-SAFE. Nunca cerrar una
        # posición sobre un régimen 4H NO CONFIABLE — si el ContextState está stale
        # (evaluated_at antiguo) o inválido (valid_until vencido/nunca seteado), el
        # modo cacheado puede estar desactualizado. Un context_invalidation basado en
        # un régimen viejo cerraría una posición por un modo que ya no es real →
        # devolver None y dejar que SL/TP/max_hold protejan. Un context recién
        # evaluado (context_evaluator.evaluate) siempre trae ambos timestamps.
        if context.is_stale(now_ms) or not context.is_valid(now_ms):
            return None

        mode = context.market_mode
        # Defensa-en-profundidad (no es el mecanismo de warmup — ver docstring):
        # nunca cerrar con un modo vacío o UNKNOWN. El clasificador real jamás
        # devuelve UNKNOWN (siembra RANGE), así que esto sólo cubre un placeholder
        # de ContextState nunca evaluado.
        if not mode or mode == "UNKNOWN":
            return None

        if mode not in allowed:
            pnl = self._calc_pnl_pct(position, current_price)
            reason = (
                f"Modo mercado={mode} fuera de allowed_market_modes={allowed} "
                f"para {position.direction}"
            )
            self._info(
                "[%s] Context invalidation — %s pnl=%.2f%%",
                position.strategy_name, reason, pnl,
            )
            return ExitSignal(
                reason="context_invalidation",
                exit_price=current_price,
                close_pct=100.0,
                pnl_pct=pnl,
                details=reason,
            )

        return None

    # ── Tape exhaustion ───────────────────────────────────────────────────────

    def _check_tape_exhaustion(
        self, position: OpenPosition, current_price: float
    ) -> bool:
        """Retorna True si hay agotamiento del tape en la dirección del trade y estamos en profit.

        ``exhaustion_signal`` (Módulo 3.2) retorna: "ABOVE" | "BELOW" | "BOTH" | "NONE".
          LONG → salir si exhaustion in {"ABOVE", "BOTH"} (agotamiento en movimiento alcista)
          SHORT → salir si exhaustion in {"BELOW", "BOTH"} (agotamiento en movimiento bajista)

        Solo se activa si la posición está en profit — si estamos en pérdida,
        el SL fijo es quien protege.
        """
        exhaustion = self.registry.get("depth", "exhaustion_signal")
        if not exhaustion or exhaustion == "NONE":
            return False

        in_profit = (
            current_price > position.entry_price
            if position.direction == "LONG"
            else current_price < position.entry_price
        )
        if not in_profit:
            return False

        if position.direction == "LONG":
            return exhaustion in ("ABOVE", "BOTH")
        return exhaustion in ("BELOW", "BOTH")

    # ── Trailing stop ─────────────────────────────────────────────────────────

    def update_trailing_level(
        self, position: OpenPosition, current_price: float, now_ms: float
    ) -> None:
        """Recompute the trailing stop level (watermark + shift ``current_sl``) WITHOUT
        evaluating an exit — for Option A bracket mode, where the native SL order owns
        the trigger and the strategy only needs the updated level to MODIFY that order.
        No-op when trailing is disabled. The "never retreats" invariant lives in
        ``_update_trailing``; callers pass the bar's favorable extreme (LONG high /
        SHORT low) so the watermark captures the full bar range at bar-close cadence."""
        config = position.exit_config or ExitConfig()
        if config.trailing_enabled:
            self._update_trailing(position, current_price, config, now_ms)

    def _update_trailing(
        self,
        position: OpenPosition,
        current_price: float,
        config: ExitConfig,
        now_ms: float,
    ) -> None:
        """Actualiza watermarks de precio y desplaza el SL si el trailing está activo.

        Invariante: ``position.current_sl`` NUNCA retrocede.
          LONG  → current_sl solo puede subir (o mantenerse)
          SHORT → current_sl solo puede bajar (o mantenerse)
        """
        # Actualizar high/low watermark
        if position.direction == "LONG":
            if current_price > position.highest_price:
                position.highest_price = current_price
        else:
            if current_price < position.lowest_price:
                position.lowest_price = current_price

        # ¿Activar trailing? — verificar si alcanzamos trailing_activation_rr × R
        risk = abs(position.entry_price - position.initial_sl)
        if risk == 0:
            return

        current_rr = self._current_rr(position, current_price, risk)
        if current_rr < config.trailing_activation_rr:
            # No hemos alcanzado el umbral de activación todavía
            logger.debug(
                "[%s] Trailing no activado — RR actual %.2f (requiere %.2f)",
                position.strategy_name, current_rr, config.trailing_activation_rr,
            )
            return

        if not position.trailing_activated:
            position.trailing_activated = True
            self._info(
                "[%s] Trailing activado — RR=%.2f tipo=%s",
                position.strategy_name, current_rr, config.trailing_type,
            )

        # Delegar al sub-método según tipo
        if config.trailing_type == "breakeven":
            self._trail_breakeven(position)
        elif config.trailing_type == "percentage":
            self._trail_percentage(position, current_price, config)
        elif config.trailing_type == "structure":
            # Structure trailing reads VPOC/VWAP from the registry (orderflow
            # and general modules — M3.1/M3.0), NOT from depth (M3.2). Gating
            # on depth freshness is incorrect: VPOC/VWAP are populated by
            # orderflow/general actors which are fully ported to Nautilus.
            # Price freshness is already guaranteed by the step-0 aggTrade
            # gate in check_exit.  _trail_structure has its own internal
            # fallback (no candidates → percentage trailing), so we always
            # attempt structure trailing and let the registry decide via the
            # built-in fallback path when values are absent.
            self._trail_structure(position, current_price, config)

    def _trail_breakeven(self, position: OpenPosition) -> None:
        """Mueve el SL al precio de entrada (break-even).

        Solo aplica si el SL actual está aún por debajo del entry (LONG)
        o por encima (SHORT) — garantiza que no retrocede.
        """
        old_sl = position.current_sl
        entry = position.entry_price
        if position.direction == "LONG":
            new_sl = max(entry, position.current_sl)
        else:
            new_sl = min(entry, position.current_sl)

        if new_sl != position.current_sl:
            logger.debug(
                "[%s] Break-even SL: %.2f → %.2f",
                position.strategy_name, position.current_sl, new_sl,
            )
            position.current_sl = new_sl

        # Invariante: SL nunca retrocede
        if position.direction == "LONG":
            assert position.current_sl >= old_sl, (
                f"[{position.strategy_name}] _trail_breakeven: SL retrocedió! "
                f"{old_sl:.2f} → {position.current_sl:.2f}"
            )
        else:
            assert position.current_sl <= old_sl, (
                f"[{position.strategy_name}] _trail_breakeven: SL retrocedió! "
                f"{old_sl:.2f} → {position.current_sl:.2f}"
            )

    def _trail_percentage(
        self, position: OpenPosition, current_price: float, config: ExitConfig
    ) -> None:
        """Mueve el SL a un % fijo por debajo del watermark (LONG) o por encima (SHORT).

        El SL se calcula sobre el máximo/mínimo alcanzado, no sobre el precio actual.
        Esto evita mover el SL hacia atrás en correcciones pequeñas.
        """
        old_sl = position.current_sl
        pct = config.trailing_pct / 100

        if position.direction == "LONG":
            new_sl = position.highest_price * (1 - pct)
            # Invariante: no puede bajar
            new_sl = max(new_sl, position.current_sl)
        else:
            new_sl = position.lowest_price * (1 + pct)
            # Invariante: no puede subir
            new_sl = min(new_sl, position.current_sl)

        if new_sl != position.current_sl:
            logger.debug(
                "[%s] Trailing %% SL: %.2f → %.2f (watermark=%.2f pct=%.2f%%)",
                position.strategy_name, position.current_sl, new_sl,
                position.highest_price if position.direction == "LONG" else position.lowest_price,
                config.trailing_pct,
            )
            position.current_sl = new_sl

        # Invariante: SL nunca retrocede
        if position.direction == "LONG":
            assert position.current_sl >= old_sl, (
                f"[{position.strategy_name}] _trail_percentage: SL retrocedió! "
                f"{old_sl:.2f} → {position.current_sl:.2f}"
            )
        else:
            assert position.current_sl <= old_sl, (
                f"[{position.strategy_name}] _trail_percentage: SL retrocedió! "
                f"{old_sl:.2f} → {position.current_sl:.2f}"
            )

    def _trail_structure(
        self, position: OpenPosition, current_price: float, config: ExitConfig
    ) -> None:
        """Trailing basado en niveles de estructura del mercado (VPOC footprint, VWAP).

        Algoritmo:
        1. Recopila candidatos: footprint_vpoc_5m, footprint_vpoc_15m, vwap_session.
        2. Aplica offset de seguridad por candidato.
        3. Filtra: solo niveles que MEJOREN el SL actual y estén entre entry y current_price.
        4. Elige el más conservador (max para LONG, min para SHORT).
        5. Si no hay candidatos válidos → fallback a _trail_percentage.

        Nota: swing detection no implementada — bar_stats_5m_history no existe en el
        registry (solo bar_stats_4h_history). Solo VPOC/VWAP disponibles (Opción A).
        """
        old_sl = position.current_sl

        # ── 1. Recopilar candidatos ──────────────────────────────────────────────
        candidates: list[tuple[str, float]] = []  # (nombre, precio_raw)

        if config.trailing_use_vpoc:
            for tf_key in ("5m", "15m"):
                vpoc = self.registry.get("orderflow", f"footprint_vpoc_{tf_key}")
                if vpoc is not None:
                    try:
                        candidates.append((f"VPOC_{tf_key}", float(vpoc)))
                    except (TypeError, ValueError):
                        pass

        vwap = self.registry.get("general", "vwap_session")
        if vwap is not None:
            try:
                candidates.append(("VWAP_session", float(vwap)))
            except (TypeError, ValueError):
                pass

        if not candidates:
            logger.debug(
                "[%s] Structure trailing: sin candidatos disponibles — fallback a %%",
                position.strategy_name,
            )
            self._trail_percentage(position, current_price, config)
            return

        # ── 2+3. Aplicar offset y filtrar candidatos válidos ─────────────────────
        # El offset se calcula como % del entry_price para ser consistente
        offset_amount = (config.trailing_offset_pct / 100) * position.entry_price

        valid: list[tuple[str, float, float]] = []  # (nombre, raw, ajustado)
        for name, raw_level in candidates:
            if position.direction == "LONG":
                adjusted = raw_level - offset_amount
                # Debe mejorar el SL actual Y estar entre entry y current_price
                if (adjusted > position.current_sl
                        and adjusted > position.entry_price
                        and adjusted < current_price):
                    valid.append((name, raw_level, adjusted))
            else:  # SHORT
                adjusted = raw_level + offset_amount
                # Debe mejorar el SL actual Y estar entre current_price y entry
                if (adjusted < position.current_sl
                        and adjusted < position.entry_price
                        and adjusted > current_price):
                    valid.append((name, raw_level, adjusted))

        if not valid:
            logger.debug(
                "[%s] Structure trailing: ningún candidato pasa filtros — fallback a %%"
                " (candidatos: %s)",
                position.strategy_name,
                [(n, f"{r:.2f}") for n, r in candidates],
            )
            self._trail_percentage(position, current_price, config)
            # _trail_percentage ya valida su propia invariante
            return

        # ── 4. Elegir el más conservador ─────────────────────────────────────────
        if position.direction == "LONG":
            best_name, best_raw, best_level = max(valid, key=lambda x: x[2])
        else:
            best_name, best_raw, best_level = min(valid, key=lambda x: x[2])

        # ── 5. Actualizar SL ─────────────────────────────────────────────────────
        if best_level != position.current_sl:
            self._info(
                "[%s] Structure SL (%s): %.2f → %.2f (raw=%.2f offset=%.2f)",
                position.strategy_name, best_name,
                old_sl, best_level, best_raw, offset_amount,
            )
            position.current_sl = best_level

        # Invariante: SL nunca retrocede
        if position.direction == "LONG":
            assert position.current_sl >= old_sl, (
                f"[{position.strategy_name}] _trail_structure: SL retrocedió! "
                f"{old_sl:.2f} → {position.current_sl:.2f}"
            )
        else:
            assert position.current_sl <= old_sl, (
                f"[{position.strategy_name}] _trail_structure: SL retrocedió! "
                f"{old_sl:.2f} → {position.current_sl:.2f}"
            )
