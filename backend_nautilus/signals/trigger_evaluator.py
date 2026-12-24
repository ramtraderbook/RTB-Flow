"""TriggerEvaluator — Evalúa la capa de triggers de baja latencia.

Ported from backend/signals/trigger_evaluator.py:
  - freshness_tracker is None in backtest (no live freshness tracking); a real
    FreshnessTracker in live enables the fail-safe per-condition staleness gate
    (B2/M4) — see _evaluate_condition.
  - registry type: RegistryBridge (not IndicatorRegistry).
  - Import paths: backend. → backend_nautilus.
  - _backtest_mode=True by default; _backtest_mode_str="precise" by default.

Behavior is verbatim identical when _backtest_mode=True and freshness_tracker=None,
which is the ONLY mode used in Nautilus backtest.
"""
from __future__ import annotations

from collections import deque
import logging
import math

from typing import Any, Dict, List, Optional, TYPE_CHECKING

from backend_nautilus.signals.context_state import ContextState
from backend_nautilus.signals.freshness import get_source_for_indicator
from backend_nautilus.signals.models import (
    BacktestInvalidStrategyError,
    EvaluationResult,
    MacroEntryDecision,
    OptionalConditionsConfig,
    SignalCondition,
    Strategy,
)
from backend_nautilus.utils.logger import get_logger

if TYPE_CHECKING:
    from backend_nautilus.registry.bridge import RegistryBridge

logger = get_logger("signals.trigger_evaluator")

_OPS = {
    ">": lambda a, b: a > b,
    "<": lambda a, b: a < b,
    ">=": lambda a, b: a >= b,
    "<=": lambda a, b: a <= b,
    "==": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
}

# Ordering operators — applying these to a string operand does a lexicographic
# ASCII compare ("UP" > "DOWN" → True) which silently corrupts a condition.
_ORDERING_OPS = {">", "<", ">=", "<="}

# One-time warning guard for ordering-on-string type mismatches (keyed by
# (indicator, operator)) to avoid log spam in the hot evaluation path.
_ORDERING_TYPE_WARNED: set[tuple[str, str]] = set()

# Module-level set for one-time deprecation warnings (sweep_direction BUY→UP, SELL→DOWN).
# Tracks which deprecated alias (key, legacy_value) has already been warned.
_SWEEP_ALIAS_WARNED: set[tuple[str, str]] = set()

# Canonical alias mapping: legacy → canonical
_SWEEP_ALIAS_MAP: dict[str, str] = {"BUY": "UP", "SELL": "DOWN"}

# Evaluation cadence is 5m bars; lag history contiguity is checked against it.
_5M_EVAL_MS = 300_000.0
_ONLY_AT_CLOSE_PERIOD_MS = {"1D": 86_400_000, "4h": 14_400_000}


def _is_finite_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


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
        registry: "RegistryBridge",
        freshness_tracker=None,  # FreshnessTracker | None; None in backtest
    ) -> None:
        self.registry = registry
        # None in backtest (no freshness tracking). FreshnessTracker in live mode.
        self._freshness_tracker = freshness_tracker
        # In backtest: missing module → BacktestInvalidStrategyError (FR-TE-1).
        self._backtest_mode: bool = True
        # Mode string for error messages.
        self._backtest_mode_str: str | None = "precise"
        # Per-condition lag history: id(condition) -> deque[(ts_ms, value)].
        # Updated once per 5m evaluation after evaluating (sim-time only).
        self._condition_history: dict[int, deque[tuple[float, Any]]] = {}
        # Diagnostics only (never decisions): (strategy, condition description,
        # registry key) -> True once the value_indicator operand resolved to a
        # non-None value in any evaluation of this run.
        self._comparison_operands: dict[tuple[str, str, str], bool] = {}
        self._active_strategy_name: str | None = None

    # ── Evaluación principal ───────────────────────────────────────────

    def evaluate_strategy(
        self,
        strategy: Strategy,
        context: Optional[ContextState],
        now_ms: float,
    ) -> EvaluationResult:
        """Evalúa una estrategia usando convergencia directa de indicadores.

        Retorna siempre un EvaluationResult completo — signal="HOLD" si no hay
        condiciones suficientes o el contexto está inválido.

        RHS lag history is captured exactly once per evaluate call in the
        wrapper's finally — including early returns such as a macro veto or
        live freshness HOLD — so a contiguous call sequence keeps its history.
        Position/cooldown skips (no evaluate call) still produce a gap.
        """
        eval_error: BaseException | None = None
        previous_strategy_name = getattr(self, "_active_strategy_name", None)
        self._active_strategy_name = getattr(strategy, "name", None)
        try:
            try:
                return self._evaluate_strategy_inner(strategy, context, now_ms)
            except BaseException as exc:
                eval_error = exc
                raise
            finally:
                try:
                    self._record_condition_history(strategy, now_ms)
                except BaseException as capture_exc:
                    if eval_error is not None:
                        # Capture failure must never mask the original evaluation
                        # exception that is already propagating.
                        logger.warning(
                            "[%s] RHS lag history capture failed while propagating %s: %s",
                            getattr(strategy, "name", "?"),
                            type(eval_error).__name__,
                            capture_exc,
                            exc_info=(
                                type(capture_exc),
                                capture_exc,
                                capture_exc.__traceback__,
                            ),
                        )
                    else:
                        raise
        finally:
            self._active_strategy_name = previous_strategy_name

    def entry_conditions_met(
        self,
        strategy: Strategy,
        context: Optional[ContextState],
        now_ms: float,
    ) -> bool:
        """Whether the strategy's entry conditions would yield LONG/SHORT.

        Side-effect-free pre-check used only when cooldown/daily limits guard an
        entry (B3-006): it evaluates the same context/macro/freshness and
        condition predicates without recording evaluation history or logging.
        """
        macro_enabled = getattr(strategy, "macro_entry_gate_enabled", True)
        mode_allows = True
        if macro_enabled:
            if context is None or not context.is_valid(now_ms) or context.is_stale(now_ms):
                return False
            mode_allows = (
                context.allows_direction(strategy.direction)
                and context.market_mode in strategy.allowed_market_modes
            )
        if self._freshness_tracker is not None:
            has_stale, _ = self._freshness_tracker.has_critical_stale(now_ms)
            if has_stale or self._freshness_tracker.is_in_warmup_cooldown(now_ms):
                return False
        if not mode_allows:
            return False
        for condition in strategy.required_conditions:
            if not self._evaluate_condition(condition, now_ms):
                return False
        optional = strategy.optional_conditions
        if optional is not None:
            passed = sum(
                1 for condition in optional.conditions
                if self._evaluate_condition(condition, now_ms, is_required=False)
            )
            if passed < optional.min_required:
                return False
        return True

    def _evaluate_strategy_inner(
        self,
        strategy: Strategy,
        context: Optional[ContextState],
        now_ms: float,
    ) -> EvaluationResult:
        # ?? 1. Macro entry authority ??????????????????????????????????????????
        macro_enabled = getattr(strategy, "macro_entry_gate_enabled", True)
        decision = MacroEntryDecision.ENFORCED_ALLOWED if macro_enabled else MacroEntryDecision.BYPASSED
        market_mode = ""
        mode_allows: bool | None = None
        if macro_enabled:
            if context is None:
                return self._make_hold(strategy, context, now_ms, "context_missing", MacroEntryDecision.ENFORCED_BLOCKED)
            if not context.is_valid(now_ms):
                logger.warning("Contexto expirado (evaluated_at=%.0f, valid_until=%.0f). HOLD.", context.evaluated_at, context.valid_until)
                return self._make_hold(strategy, context, now_ms, "context_expired", MacroEntryDecision.ENFORCED_BLOCKED)
            if context.is_stale(now_ms):
                logger.warning("Contexto stale (>4h+5min sin recalcular). HOLD.")
                return self._make_hold(strategy, context, now_ms, "context_stale", MacroEntryDecision.ENFORCED_BLOCKED)
            mode_allows = context.allows_direction(strategy.direction) and context.market_mode in strategy.allowed_market_modes
            if not mode_allows:
                logger.debug("[%s] contexto rechaza %s ? mode=%s allowed=%s. HOLD.", strategy.name, strategy.direction, context.market_mode, strategy.allowed_market_modes)
                return self._make_hold(strategy, context, now_ms, "context_not_allowed", MacroEntryDecision.ENFORCED_BLOCKED)
            market_mode = context.market_mode
        else:
            mode_allows = True
        # ── 3. Freshness check (live mode only) ───────────────────────
        # In backtest _freshness_tracker is None → skip entirely.
        # In live mode, if a critical source (aggTrade) is stale → HOLD immediately.
        if self._freshness_tracker is not None:
            has_stale, stale_sources = self._freshness_tracker.has_critical_stale(now_ms)
            if has_stale:
                logger.warning(
                    "[%s] Critical stale sources: %s — degrading to HOLD.",
                    strategy.name, stale_sources,
                )
                return self._make_hold(strategy, context, now_ms, "critical_stale", decision)

            # B4 (live-only): post-reconnect warm-up cool-down. A detected
            # aggTrade gap (see FreshnessTracker.touch_agg_trade_with_gap_
            # detection) arms a window during which NEW ENTRIES are blocked —
            # this method is only ever used to produce entry signals (exits
            # run through ExitManager/on_bar's exit loop, untouched by this).
            # freshness_tracker is None in backtest, so this branch never
            # executes there (byte-identical backtest output preserved).
            if self._freshness_tracker.is_in_warmup_cooldown(now_ms):
                logger.info(
                    "[%s] Warm-up cool-down active after a detected data gap "
                    "— degrading to HOLD (entries blocked).",
                    strategy.name,
                )
                return self._make_hold(strategy, context, now_ms, "warmup_cooldown_after_gap", decision)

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

        # A2: empty required_conditions is vacuously True (a legit N-of-M-only
        # strategy gates on optional_conditions instead). A strategy with NEITHER
        # required NOR optional conditions is rejected at load time (see
        # strategy_validator), so this can never fire unconditionally.
        all_required_met = all(required_met.values()) if required_met else True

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
            # A-LOW2: optional condition on an inactive module → False in backtest
            # (matching live), never aborts. Only required conditions fail-loud.
            result = self._evaluate_condition(cond, now_ms, is_required=False)
            optional_met[cond.description] = result
            if result:
                optional_passed += 1
            logger.debug(
                "[%s] optional '%s' → %s",
                strategy.name, cond.description, result,
            )

        # Capture lag basis AFTER evaluating this cycle happens in the public
        # evaluate_strategy wrapper's finally (exactly once per call).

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
            market_mode,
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
            market_mode=market_mode,
            market_mode_allows=None if decision is MacroEntryDecision.BYPASSED else mode_allows,
            macro_entry_decision=decision,
            signal=signal_str,
            reason=_build_reason(signal_str, market_mode),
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
        is_required: bool = True,
    ) -> bool:
        """Evalúa una condición trigger contra el registry (via RegistryBridge).

        Verbatim logic from master trigger_evaluator._evaluate_condition:
          - freshness_tracker None → skip per-condition staleness.
          - dot-notation, timeframe suffix, None→False all verbatim.

        A-LOW2 (backtest↔live parity for inactive modules): a condition on a module
        that isn't active for this backtest mode used to raise
        BacktestInvalidStrategyError for BOTH required AND optional conditions,
        aborting the whole backtest — but in LIVE the same condition returns False
        (never raises). That broke parity for an OPTIONAL condition (backtest
        aborted, live kept going). Now the required/optional distinction is honored:
          - REQUIRED on an inactive module → keeps the fail-loud abort (a required
            module that genuinely can't run must not be silently skipped).
          - OPTIONAL on an inactive module → returns False in backtest too, matching
            live (the optional simply counts as not-met). ``is_required`` defaults to
            True so every other caller (exit_conditions eval, tests) keeps the abort.
        """
        # Si el módulo no existe y estamos en backtest, una condición REQUIRED es un
        # error estructural (abortar); una OPTIONAL degrada a False (paridad live).
        if self.registry.get_module(condition.module) is None:
            if self._backtest_mode and is_required:
                mode_label = self._backtest_mode_str
                if mode_label:
                    raise BacktestInvalidStrategyError(
                        f"La estrategia usa el módulo '{condition.module}' que no está activo "
                        f"en modo backtest '{mode_label}'. "
                        f"Quitá las condiciones de {condition.module} o asegurate de que "
                        f"el módulo esté activo en este backtest (p.ej. 'depth' requiere data de profundidad)."
                    )
                raise BacktestInvalidStrategyError(
                    f"La estrategia usa el módulo '{condition.module}' que no está activo "
                    f"en este modo de backtest. "
                    f"Quitá las condiciones de {condition.module} o asegurate de que "
                    f"el módulo esté activo en este backtest (p.ej. 'depth' requiere data de profundidad)."
                )
            # OPTIONAL en backtest, o cualquier condición en live → False (parity).
            return False

        # ── Optional TF-close gate (only_at_close) ────────────────────────────
        only_at_close = getattr(condition, "only_at_close", None)
        if only_at_close is not None:
            period_ms = (
                _ONLY_AT_CLOSE_PERIOD_MS.get(only_at_close)
                if isinstance(only_at_close, str) else None
            )
            if period_ms is None or now_ms is None:
                return False
            try:
                now_float = float(now_ms)
            except (TypeError, ValueError):
                return False
            if (
                not math.isfinite(now_float)
                or not now_float.is_integer()
                or int(now_float) % period_ms != 0
            ):
                return False

        # ── B2 (M4): per-condition REST staleness — FAIL-SAFE, live-only ──────
        # Ported from backend/signals/trigger_evaluator.py:267-279. Backtest sets
        # freshness_tracker=None → skipped entirely (backtest behavior UNCHANGED).
        # In live, gate a condition to False only when its REST source (a) has an
        # EXPLICITLY configured staleness threshold (never one falling back to the
        # generic "default" bucket), (b) was touched at least once (a poller is
        # actually wired) AND (c) is stale. A source with no configured threshold
        # can never block — combined with the was_touched() guard this keeps OI/
        # top-trader/ob-depth conditions alive before their pollers are wired.
        if self._freshness_tracker is not None and now_ms is not None:
            indicator_for_source = condition.indicator
            if condition.timeframe:
                indicator_for_source = f"{condition.indicator}_{condition.timeframe}"
            source = get_source_for_indicator(indicator_for_source)
            if (
                self._freshness_tracker.has_threshold(source)
                and self._freshness_tracker.was_touched(source)
                and not self._freshness_tracker.is_fresh(source, now_ms)
            ):
                logger.debug(
                    "Condición '%s' omitida — source '%s' stale (live).",
                    condition.description, source,
                )
                return False
            if not self._is_value_source_fresh(condition, now_ms):
                logger.debug(
                    "Condición '%s' omitida — value_indicator source stale (live).",
                    condition.description,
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
        if subfield:
            if not isinstance(value, dict):
                # No se puede extraer un subfield de un escalar → la condición
                # dot-notation no puede evaluarse como cumplida (evita falso
                # positivo por fallthrough comparando el escalar crudo).
                return False
            value = value.get(subfield)
            if value is None:
                return False

        value_indicator = getattr(condition, "value_indicator", None)
        if value_indicator is None:
            cond_value = condition.value
        else:
            lag = getattr(condition, "value_lag_evaluations", None)
            if lag is not None:
                if now_ms is None:
                    return False
                history = self._condition_history.get(id(condition))
                if history is None or len(history) < lag:
                    return False
                captured_ts, captured_value = history[-lag]
                if float(now_ms) - captured_ts != _5M_EVAL_MS * lag:
                    return False
                if captured_value is None:
                    return False
                cond_value = captured_value
            else:
                found, current_value = self._resolve_value_indicator(condition)
                if not found or current_value is None:
                    return False
                cond_value = current_value

        # ── sweep_direction alias normalization (BUY→UP, SELL→DOWN) ─────
        if base_name == "sweep_direction":
            value, cond_value = _normalize_sweep_pair(
                indicator_name, value, cond_value
            )

        op_func = _OPS.get(condition.operator)
        if op_func is None:
            return False

        # A4: guard ordering operators against string operands. Python would do
        # a lexicographic ASCII compare (e.g. "UP" > "DOWN" → True) instead of
        # raising — a silent wrong result. Equality (==/!=) on strings is
        # intended and stays. bool is an int subclass → numeric, not blocked.
        if condition.operator in _ORDERING_OPS and (
            isinstance(value, str) or isinstance(cond_value, str)
        ):
            warn_key = (indicator_name, condition.operator)
            if warn_key not in _ORDERING_TYPE_WARNED:
                _ORDERING_TYPE_WARNED.add(warn_key)
                logger.warning(
                    "Condición '%s': operador de orden '%s' con operando string "
                    "(value=%r, cond=%r) — se rechaza (evita compare lexicográfico). False.",
                    condition.description, condition.operator, value, cond_value,
                )
            return False

        # Indicator-vs-indicator ordering must compare finite real numbers
        # (reject bool/containers/etc. fail-closed).
        if value_indicator is not None and condition.operator in _ORDERING_OPS:
            if not _is_finite_number(value) or not _is_finite_number(cond_value):
                return False

        try:
            return bool(op_func(value, cond_value))
        except (TypeError, ValueError):
            return False

    # ── Indicator-vs-indicator helpers ────────────────────────────────

    def _note_value_indicator(self, condition: SignalCondition, *, available: bool) -> None:
        """Record RHS operand availability for the end-of-run diagnostic."""
        try:
            strategy_name = getattr(self, "_active_strategy_name", None)
            if strategy_name is None:
                return
            raw = getattr(condition, "value_indicator", None)
            if not isinstance(raw, str):
                return
            base_name = raw.split(".", 1)[0]
            value_timeframe = getattr(condition, "value_timeframe", None)
            key = f"{base_name}_{value_timeframe}" if value_timeframe else base_name
            entry = (
                strategy_name,
                getattr(condition, "description", ""),
                key,
            )
            operands = getattr(self, "_comparison_operands", None)
            if not isinstance(operands, dict):
                operands = {}
                self._comparison_operands = operands
            operands[entry] = operands.get(entry, False) or available
        except Exception as exc:
            # Diagnostics must never affect a trading decision; log once.
            if not getattr(self, "_value_indicator_note_error_logged", False):
                self._value_indicator_note_error_logged = True
                try:
                    logger.warning(
                        "value_indicator availability diagnostic update failed: %s",
                        exc,
                        exc_info=True,
                    )
                except Exception:
                    pass

    def unavailable_value_indicators(self) -> list[tuple[str, str, str]]:
        """Return (strategy, condition, registry key) never available this run."""
        operands = getattr(self, "_comparison_operands", None)
        if not isinstance(operands, dict):
            return []
        return [
            entry for entry, available in operands.items()
            if not available
        ]

    def _resolve_value_indicator(self, condition: SignalCondition) -> tuple[bool, Any]:
        """Resolve condition.value_indicator (+ value_timeframe) exactly like
        indicator + timeframe, including dot-notation subfield extraction."""
        raw = getattr(condition, "value_indicator", None)
        if raw is None:
            return False, None
        base_name = raw
        subfield = None
        if "." in base_name:
            base_name, subfield = base_name.split(".", 1)
        indicator_name = base_name
        value_timeframe = getattr(condition, "value_timeframe", None)
        if value_timeframe:
            indicator_name = f"{indicator_name}_{value_timeframe}"
        resolved = self.registry.get(condition.module, indicator_name)
        if resolved is None:
            self._note_value_indicator(condition, available=False)
            return False, None
        if subfield:
            if not isinstance(resolved, dict):
                self._note_value_indicator(condition, available=False)
                return False, None
            resolved = resolved.get(subfield)
            if resolved is None:
                self._note_value_indicator(condition, available=False)
                return False, None
        self._note_value_indicator(condition, available=True)
        return True, resolved

    def _is_value_source_fresh(self, condition: SignalCondition, now_ms: float) -> bool:
        if self._freshness_tracker is None or now_ms is None:
            return True
        value_indicator = getattr(condition, "value_indicator", None)
        if value_indicator is None:
            return True
        value_timeframe = getattr(condition, "value_timeframe", None)
        name = f"{value_indicator}_{value_timeframe}" if value_timeframe else value_indicator
        source = get_source_for_indicator(name)
        return not (
            self._freshness_tracker.has_threshold(source)
            and self._freshness_tracker.was_touched(source)
            and not self._freshness_tracker.is_fresh(source, now_ms)
        )

    def _record_condition_history(self, strategy: Strategy, now_ms: float) -> None:
        """Capture current right-operand values once per 5m entry evaluation."""
        if now_ms is None:
            return
        conditions = list(strategy.required_conditions)
        if strategy.optional_conditions is not None:
            conditions.extend(strategy.optional_conditions.conditions)
        for condition in conditions:
            lag = getattr(condition, "value_lag_evaluations", None)
            if lag is None:
                continue
            if getattr(condition, "value_indicator", None) is None:
                continue
            history = self._condition_history.get(id(condition))
            if history is None or history.maxlen != lag:
                history = deque(history or (), maxlen=lag)
                self._condition_history[id(condition)] = history
            if not self._is_value_source_fresh(condition, now_ms):
                captured = None
            else:
                found, value = self._resolve_value_indicator(condition)
                captured = value if found else None
            history.append((float(now_ms), captured))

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
        """Calcula position size según el modo configurado."""
        if getattr(config, "sizing_mode", "convergence") == "fixed_usd":
            return -1.0
        size = config.base_pct + (extra_optionals * config.per_extra_optional)
        return min(size, config.max_pct)

    # ── HOLD result ─────────────────────────────────────────────────

    def _make_hold(
        self,
        strategy: Strategy,
        context: Optional[ContextState],
        now_ms: float,
        reason: str,
        decision: MacroEntryDecision = MacroEntryDecision.ENFORCED_ALLOWED,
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
            market_mode="" if decision is MacroEntryDecision.BYPASSED else (context.market_mode if context is not None else "UNKNOWN"),
            market_mode_allows=None if decision is MacroEntryDecision.BYPASSED else False,
            macro_entry_decision=decision,
            signal="HOLD",
            reason=f"HOLD — {reason}",
        )


def _build_reason(signal: str, market_mode: str) -> str:
    """Genera la cadena de razón para un EvaluationResult."""
    if signal == "HOLD":
        return f"HOLD — Condiciones insuficientes (modo: {market_mode})"

    return f"Trade — {signal} en modo {market_mode}"


def _normalize_sweep_pair(
    key: str,
    registry_value: object,
    cond_value: object,
) -> tuple[object, object]:
    """Normalize sweep_direction registry and condition values to canonical UP/DOWN.

    Registry values "BUY"/"SELL" are normalized to "UP"/"DOWN" for comparison.
    Condition values "BUY"/"SELL" are normalized and trigger a one-time deprecation
    warning (per indicator key + legacy value combination).

    Non-string values pass through unchanged.
    """
    # Normalize registry value
    norm_val = registry_value
    if isinstance(registry_value, str):
        norm_val = _SWEEP_ALIAS_MAP.get(registry_value, registry_value)

    # Normalize condition value
    norm_cond = cond_value
    if isinstance(cond_value, str) and cond_value in _SWEEP_ALIAS_MAP:
        warn_key = (key, cond_value)
        if warn_key not in _SWEEP_ALIAS_WARNED:
            _SWEEP_ALIAS_WARNED.add(warn_key)
            logging.warning(
                "sweep_direction: '%s' is deprecated, use '%s'",
                cond_value,
                _SWEEP_ALIAS_MAP[cond_value],
            )
        norm_cond = _SWEEP_ALIAS_MAP[cond_value]

    return norm_val, norm_cond
