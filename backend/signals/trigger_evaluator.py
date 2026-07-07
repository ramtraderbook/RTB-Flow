"""TriggerEvaluator — Evalúa la capa de triggers de baja latencia.

Consume un ContextState cacheado (producido por ContextEvaluator cada cierre 4H)
y evalúa las condiciones de una estrategia usando convergencia directa.

Separación de capas:
  Context layer  → recalculado cada cierre 4H (solo Market Mode)
  Trigger layer  → evaluado cada 5s (DOM, delta 5m/15m, sat_on_bid/offer, etc.)
"""
from __future__ import annotations

import logging

from typing import Dict, List, Optional, TYPE_CHECKING

from backend.signals.context_state import ContextState
from backend.signals.freshness import FreshnessTracker, get_source_for_indicator
from backend.signals.models import (
    BacktestInvalidStrategyError,
    EvaluationResult,
    OptionalConditionsConfig,
    SignalCondition,
    Strategy,
)
from backend.utils.logger import get_logger

if TYPE_CHECKING:
    from backend.indicators.base import IndicatorRegistry

logger = get_logger("signals.trigger_evaluator")

_OPS = {
    ">": lambda a, b: a > b,
    "<": lambda a, b: a < b,
    ">=": lambda a, b: a >= b,
    "<=": lambda a, b: a <= b,
    "==": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
}


class TriggerEvaluator:
    """Evalúa la capa de triggers de baja latencia.
    Requiere un ContextState válido para operar.

    Cada llamada a evaluate_strategy():
      1. Verifica validez / staleness del contexto.
      2. Pre-filtra por permisos de contexto (market mode only).
      3. Evalúa required_conditions — ALL must be True (AND logic).
      4. Evalúa optional_conditions — at least min_required must be True (N of M logic).
      5. Calcula convergence_score = required_met AND optional_passed >= min_required.
      6. Determina señal LONG | SHORT | HOLD.
    """

    def __init__(
        self,
        registry: "IndicatorRegistry",
        freshness_tracker: Optional[FreshnessTracker] = None,
    ) -> None:
        self.registry = registry
        # None en backtest (sin datos de frescura) → todos los checks se omiten.
        self._freshness_tracker: Optional[FreshnessTracker] = freshness_tracker
        # En backtest: módulo ausente aborta (BacktestInvalidStrategyError).
        # Indicador None → False en backtest y live (paridad con live).
        self._backtest_mode: bool = False
        # Nombre del modo de backtest ('fast', 'precise', 'full') para mensajes de error.
        self._backtest_mode_str: str | None = None

    # ── Evaluación principal ───────────────────────────────────────────

    def evaluate_strategy(
        self,
        strategy: Strategy,
        context: ContextState,
        now_ms: float,
    ) -> EvaluationResult:
        """Evalúa una estrategia usando convergencia directa de indicadores.

        Retorna siempre un EvaluationResult completo — signal="HOLD" si no hay
        condiciones suficientes o el contexto está inválido.
        """
        # ── 1. Validez del contexto ────────────────────────────────────
        if not context.is_valid(now_ms):
            logger.warning(
                "Contexto expirado (evaluated_at=%.0f, valid_until=%.0f). HOLD.",
                context.evaluated_at, context.valid_until,
            )
            return self._make_hold(strategy, context, now_ms, "context_expired")

        if context.is_stale(now_ms):
            logger.warning("Contexto stale (>4h+5min sin recalcular). HOLD.")
            return self._make_hold(strategy, context, now_ms, "context_stale")

        # ── 2. Pre-filtro de contexto ──────────────────────────────────
        # Dos chequeos independientes:
        #   a) context.allows_direction() → permisos macro del ContextState
        #      (long_context_allowed / short_context_allowed).
        #   b) strategy.allowed_market_modes → el YAML puede restringir en qué
        #      modos opera la estrategia (ej: solo TRENDING_BULLISH, no RANGE).
        # Ambos deben pasar para continuar con la evaluación de triggers.
        mode_allows = (
            context.allows_direction(strategy.direction)
            and context.market_mode in strategy.allowed_market_modes
        )
        if not mode_allows:
            logger.debug(
                "[%s] contexto rechaza %s — mode=%s allowed=%s. HOLD.",
                strategy.name,
                strategy.direction,
                context.market_mode,
                strategy.allowed_market_modes,
            )
            return self._make_hold(strategy, context, now_ms, "context_not_allowed")

        # ── 3. Nivel 1: sources CRÍTICOS stale → HOLD total ──────────
        # aggTrade o depth ausentes = sin tape ni DOM = no operar.
        # Omitido en backtest (_freshness_tracker is None).
        if self._freshness_tracker is not None:
            has_critical, critical_stale = self._freshness_tracker.has_critical_stale(now_ms)
            if has_critical:
                logger.warning(
                    "[%s] Sources críticos stale %s — HOLD",
                    strategy.name, critical_stale,
                )
                return self._make_hold(
                    strategy, context, now_ms,
                    f"critical_data_stale:{','.join(critical_stale)}",
                )

        # ── 4. Evaluar required_conditions (ALL must be True) ──────────
        required_conds = strategy.required_conditions
        required_met: Dict[str, bool] = {}
        for cond in required_conds:
            result = self._evaluate_condition(cond, now_ms)
            required_met[cond.description] = result
            logger.debug(
                "[%s] required '%s' → %s",
                strategy.name, cond.description, result,
            )

        all_required_met = bool(required_met) and all(required_met.values())

        # ── 5. Evaluar optional_conditions (N of M logic) ───────────────
        optional_conds = strategy.optional_conditions
        optional_passed = 0
        optional_met: Dict[str, bool] = {}
        min_required = 0
        opt_conditions: List[SignalCondition] = []
        
        if optional_conds is not None:
            min_required = optional_conds.min_required
            opt_conditions = optional_conds.conditions
        
        for cond in opt_conditions:
            result = self._evaluate_condition(cond, now_ms)
            optional_met[cond.description] = result
            if result:
                optional_passed += 1
            logger.debug(
                "[%s] optional '%s' → %s",
                strategy.name, cond.description, result,
            )

        optional_check_passed = optional_passed >= min_required

        # ── 6. Determinar señal ────────────────────────────────────────
        signal_str = self._determine_signal(
            strategy=strategy,
            all_required_met=all_required_met,
            optional_check_passed=optional_check_passed,
            mode_allows=mode_allows,
        )

        # Calcular convergence_score para logging
        convergence_score = 1 if (all_required_met and optional_check_passed and mode_allows) else 0

        log_level = logging.DEBUG if self._backtest_mode else logging.INFO
        logger.log(
            log_level,
            "[%s] signal=%s convergence=%d required_ok=%s optional_ok=%s(%d/%d) mode=%s",
            strategy.name, signal_str, convergence_score,
            all_required_met, optional_check_passed, optional_passed, len(opt_conditions),
            context.market_mode,
        )

        # ── 7. Calcular niveles si hay señal ──────────────────────────
        price = self._get_current_price()
        entry_price = stop_price = tp_price = tp2_price = size_pct = rr = None
        if signal_str != "HOLD" and price:
            entry_price = price
            stop_price = self._calculate_stop_loss(strategy.stop_loss, price, strategy.direction)
            tp_price = self._calculate_take_profit(
                strategy.take_profit, price, stop_price, strategy.direction
            )
            if strategy.take_profit_2:
                tp2_price = self._calculate_take_profit(
                    strategy.take_profit_2, price, stop_price, strategy.direction
                )
            extra_optionals = max(0, optional_passed - min_required)
            size_pct = self._get_position_size(strategy.position_size, extra_optionals)
            if stop_price and stop_price != price and tp_price:
                rr = abs(tp_price - price) / abs(price - stop_price)

        return EvaluationResult(
            strategy_name=strategy.name,
            timestamp=now_ms,
            conditions_total=len(required_met) + len(optional_met),
            conditions_passed=sum(required_met.values()) + optional_passed,
            all_conditions_met=all_required_met and optional_check_passed,
            required_met=required_met,
            optional_met=optional_met,
            optional_passed=optional_passed,
            optional_required=min_required,
            convergence_score=convergence_score,
            market_mode=context.market_mode,
            market_mode_allows=mode_allows,
            signal=signal_str,
            reason=_build_reason(signal_str, context.market_mode),
            entry_price=entry_price,
            stop_loss_price=stop_price,
            take_profit_price=tp_price,
            take_profit_2_price=tp2_price,
            position_size_pct=size_pct,
            risk_reward_ratio=rr,
        )

    # ── Evaluación de condición individual ────────────────────────────

    def _evaluate_condition(
        self,
        condition: SignalCondition,
        now_ms: Optional[float] = None,
    ) -> bool:
        """Evalúa una condición trigger contra el registry.

        Copiado de engine.py para mantener la misma semántica: si el módulo
        no existe (depth en backtest fast/precise), retorna _backtest_mode.

        Soporta dot-notation para indicadores dict: "oi_divergence.signal"
        extrae value["signal"] antes de comparar.

        Per-condition staleness (Nivel 2):
          Si el FreshnessTracker está activo y el source del indicador es
          non-critical stale, la condición se fuerza a False en vez de evaluarse
          con datos potencialmente desactualizados. Los sources críticos
          (aggTrade, depth) ya fueron comprobados en el Nivel 1 — aquí solo
          aplica a sources no-críticos como open_interest, top_traders, etc.
        """
        # Si el módulo no existe y estamos en backtest → error estructural (abortar).
        # En live, el módulo debería existir siempre; por seguridad devuelve False.
        if self.registry.get_module(condition.module) is None:
            if self._backtest_mode:
                mode_label = self._backtest_mode_str
                if mode_label:
                    raise BacktestInvalidStrategyError(
                        f"La estrategia usa el módulo '{condition.module}' que no está activo "
                        f"en modo backtest '{mode_label}'. "
                        f"Usá modo 'full' o quitá las condiciones de {condition.module}."
                    )
                raise BacktestInvalidStrategyError(
                    f"La estrategia usa el módulo '{condition.module}' que no está activo "
                    f"en este modo de backtest. "
                    f"Usá modo 'full' o quitá las condiciones de {condition.module}."
                )
            return False

        # ── Per-condition staleness (Nivel 2) ────────────────────────────────
        # Solo aplica en live (freshness_tracker activo) y si tenemos now_ms.
        if self._freshness_tracker is not None and now_ms is not None:
            indicator_name_for_source = condition.indicator
            if condition.timeframe:
                indicator_name_for_source = f"{condition.indicator}_{condition.timeframe}"
            source = get_source_for_indicator(indicator_name_for_source)
            if not self._freshness_tracker.is_fresh(source, now_ms):
                logger.debug(
                    "Condición '%s' omitida — source '%s' stale",
                    condition.description, source,
                )
                return False

        # Separar dot-notation: "oi_divergence.signal" → base="oi_divergence", subfield="signal"
        base_name = condition.indicator
        subfield = None
        if "." in base_name:
            base_name, subfield = base_name.split(".", 1)

        indicator_name = base_name
        if condition.timeframe:
            indicator_name = f"{indicator_name}_{condition.timeframe}"

        value = self.registry.get(condition.module, indicator_name)
        if value is None:
            # Indicador None = warmup o dato faltante → False, igual en backtest y live.
            return False

        # Extraer subfield si el valor es un dict
        if subfield and isinstance(value, dict):
            value = value.get(subfield)
            if value is None:
                return False

        op_func = _OPS.get(condition.operator)
        if op_func is None:
            return False

        try:
            return bool(op_func(value, condition.value))
        except (TypeError, ValueError):
            return False

    # ── Lógica de decisión ─────────────────────────────────────────

    def _determine_signal(
        self,
        strategy: Strategy,
        all_required_met: bool,
        optional_check_passed: bool,
        mode_allows: bool,
    ) -> str:
        """Determina la señal usando convergencia directa."""
        if not mode_allows:
            return "HOLD"
        if not all_required_met:
            return "HOLD"
        if not optional_check_passed:
            return "HOLD"
        return strategy.direction

    # ── Cálculo de niveles ─────────────────────────────────────────

    def _get_current_price(self) -> Optional[float]:
        price = self.registry.get("general", "ohlcv_close")
        if price and isinstance(price, (int, float)) and price > 0:
            return float(price)
        price = self.registry.get("general", "ohlcv_4h_close")
        if price and isinstance(price, (int, float)) and price > 0:
            return float(price)
        return None

    def _calculate_stop_loss(
        self, config, price: float, direction: str
    ) -> Optional[float]:
        if config is None:
            pct = 0.5
            if direction == "LONG":
                return price * (1 - pct / 100)
            return price * (1 + pct / 100)

        # "percentage" is a documented alias of "fixed_pct" (a percent stop from
        # entry). Without it, YAMLs using type: "percentage" silently got SL=None.
        if config.type in ("fixed_pct", "pct_from_entry", "pct", "percentage"):
            pct = config.value / 100
            if direction == "LONG":
                return price * (1 - pct)
            return price * (1 + pct)

        if config.type == "below_indicator":
            if config.module and config.indicator:
                ref = self.registry.get(config.module, config.indicator)
                if ref is not None:
                    if isinstance(ref, dict):
                        ref = ref.get("price", price)
                    offset = config.offset_pct / 100
                    if direction == "LONG":
                        return float(ref) * (1 - offset)
                    return float(ref) * (1 + offset)
            # fallback si el indicador no existe
            pct = (config.value + config.offset_pct) / 100
            if direction == "LONG":
                return price * (1 - pct)
            return price * (1 + pct)

        if config.type == "atr_multiple":
            pct = config.value * 0.3 / 100
            if direction == "LONG":
                return price * (1 - pct)
            return price * (1 + pct)

        return None

    def _calculate_take_profit(
        self,
        config,
        price: float,
        stop_price: Optional[float],
        direction: str,
    ) -> Optional[float]:
        if config is None:
            return None

        if config.type == "rr_ratio":
            if stop_price is None:
                return None
            risk = abs(price - stop_price)
            if direction == "LONG":
                return price + risk * config.value
            return price - risk * config.value

        if config.type in ("fixed_pct", "percentage"):
            pct = config.value / 100
            if direction == "LONG":
                return price * (1 + pct)
            return price * (1 - pct)

        if config.type == "indicator_level":
            if config.module and config.indicator:
                ref = self.registry.get(config.module, config.indicator)
                if ref is not None:
                    if isinstance(ref, dict):
                        ref = ref.get("price", price)
                    return float(ref)
            return None

        return None

    def _get_position_size(self, config, extra_optionals: int) -> float:
        """Calcula position size según el modo configurado.

        Modo 'convergence':
            Formula: base_pct + (extra_optionals * per_extra_optional), capped at max_pct.
            Retorna un porcentaje del capital (ej: 1.5 = 1.5%).

        Modo 'fixed_usd':
            Retorna -1.0 como señal especial; el simulador lo detecta y usa
            config.fixed_usd_amount directamente.
            El porcentaje real se calcula en el simulador donde se conoce el capital actual.
        """
        if getattr(config, "sizing_mode", "convergence") == "fixed_usd":
            # Señal especial: -1.0 indica al simulador usar fixed_usd_amount
            return -1.0
        size = config.base_pct + (extra_optionals * config.per_extra_optional)
        return min(size, config.max_pct)

    # ── HOLD result ─────────────────────────────────────────────────

    def _make_hold(
        self,
        strategy: Strategy,
        context: ContextState,
        now_ms: float,
        reason: str,
    ) -> EvaluationResult:
        """Construye un EvaluationResult HOLD."""
        return EvaluationResult(
            strategy_name=strategy.name,
            timestamp=now_ms,
            conditions_total=0,
            conditions_passed=0,
            all_conditions_met=False,
            required_met={},
            optional_met={},
            optional_passed=0,
            optional_required=0,
            convergence_score=0,
            market_mode=context.market_mode,
            market_mode_allows=False,
            signal="HOLD",
            reason=f"HOLD — {reason}",
        )


def _build_reason(signal: str, market_mode: str) -> str:
    """Genera la cadena de razón para un EvaluationResult."""
    if signal == "HOLD":
        return f"HOLD — Condiciones insuficientes (modo: {market_mode})"

    return f"Trade — {signal} en modo {market_mode}"
