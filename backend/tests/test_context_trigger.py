"""Tests para TriggerEvaluator con el nuevo sistema de convergencia directa."""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

import pytest

from backend.signals.context_state import ContextState
from backend.signals.trigger_evaluator import TriggerEvaluator
from backend.signals.models import (
    EvaluationResult,
    MarketMode,
    OptionalConditionsConfig,
    PositionSizeConfig,
    SignalCondition,
    SignalType,
    StopLossConfig,
    Strategy,
    TakeProfitConfig,
)


# ── Fakes compartidos ──────────────────────────────────────────────────────────

class FakeRegistry:
    """Registry mínimo para tests: soporta get(), set() y get_module()."""

    def __init__(
        self,
        data: Optional[Dict[str, Dict[str, Any]]] = None,
        modules: Optional[List[str]] = None,
    ) -> None:
        self._data: Dict[str, Dict[str, Any]] = data or {}
        self._modules: set = set(modules) if modules is not None else set(self._data.keys())

    def get(self, module: str, key: str) -> Any:
        return self._data.get(module, {}).get(key)

    def get_module(self, module: str) -> Any:
        return self if module in self._modules else None

    def set(self, module: str, key: str, value: Any) -> None:
        if module not in self._data:
            self._data[module] = {}
        self._data[module][key] = value


# ── Helpers de construcción ────────────────────────────────────────────────────

_NOW_MS = 1_000_000_000_000.0  # timestamp fijo para tests


def _make_context(
    market_mode: str = "TRENDING_BULLISH",
    long_allowed: bool = True,
    short_allowed: bool = True,
    now_ms: float = _NOW_MS,
    valid_offset_ms: float = 60_000.0,
) -> ContextState:
    """Construye un ContextState válido con permisos de dirección."""
    ctx = ContextState(
        evaluated_at=now_ms - 1_000,
        valid_until=now_ms + valid_offset_ms,
        market_mode=market_mode,
        long_context_allowed=long_allowed,
        short_context_allowed=short_allowed,
    )
    return ctx


def _make_strategy(
    direction: str = "LONG",
    required_conditions: Optional[List[SignalCondition]] = None,
    optional_conditions: Optional[List[SignalCondition]] = None,
    min_optional: int = 1,
    allowed_modes: Optional[List[str]] = None,
    stop_loss: Optional[StopLossConfig] = None,
    take_profit: Optional[TakeProfitConfig] = None,
) -> Strategy:
    """Construye una Strategy mínima para tests."""
    opt_config: Optional[OptionalConditionsConfig] = None
    if optional_conditions is not None:
        opt_config = OptionalConditionsConfig(
            min_required=min_optional,
            conditions=optional_conditions,
        )
    return Strategy(
        name="Test_Strategy",
        version="1.0",
        description="Estrategia de test",
        direction=direction,
        required_conditions=required_conditions or [],
        optional_conditions=opt_config,
        stop_loss=stop_loss,
        take_profit=take_profit,
        allowed_market_modes=allowed_modes or [
            "TRENDING_BULLISH", "TRENDING_BEARISH", "RANGE", "TRANSITION"
        ],
    )


def _evaluator(registry: Optional[FakeRegistry] = None) -> TriggerEvaluator:
    """Construye un TriggerEvaluator para tests."""
    return TriggerEvaluator(
        registry=registry or FakeRegistry(),
    )


def _cond(
    indicator: str,
    module: str = "orderflow",
    timeframe: Optional[str] = None,
    operator: str = "==",
    value: Any = True,
    description: Optional[str] = None,
) -> SignalCondition:
    """Construye un SignalCondition con defaults razonables."""
    return SignalCondition(
        module=module,
        indicator=indicator,
        timeframe=timeframe,
        operator=operator,
        value=value,
        description=description or f"{indicator}_{timeframe or 'no_tf'}",
    )


# ── Tests de TriggerEvaluator ──────────────────────────────────────────────────

class TestTriggerEvaluator:

    def test_hold_when_context_expired(self):
        """Contexto expirado (valid_until en el pasado) → HOLD con reason context_expired."""
        now = _NOW_MS
        ctx = ContextState(
            evaluated_at=now - 20_000,
            valid_until=now - 1_000,  # expiró hace 1s
        )
        result = _evaluator().evaluate_strategy(_make_strategy(), ctx, now)

        assert result.signal == "HOLD"
        assert "context_expired" in result.reason

    def test_hold_when_context_stale(self):
        """Contexto stale (>4h+5min sin recalcular) → HOLD aunque valid_until esté en el futuro."""
        now = _NOW_MS
        stale_ms = 4 * 3600 * 1000 + 300_000 + 5_000  # supera el límite por 5s
        ctx = ContextState(
            evaluated_at=now - stale_ms,
            valid_until=now + 10_000_000,  # valid_until futuro pero evaluado hace mucho
            market_mode="RANGE",
        )
        result = _evaluator().evaluate_strategy(_make_strategy(), ctx, now)

        assert result.signal == "HOLD"
        assert "context_stale" in result.reason

    def test_hold_when_direction_not_allowed(self):
        """Contexto no permite LONG → HOLD sin evaluar triggers."""
        now = _NOW_MS
        ctx = _make_context(long_allowed=False, now_ms=now)

        result = _evaluator().evaluate_strategy(
            _make_strategy(direction="LONG"), ctx, now
        )

        assert result.signal == "HOLD"
        assert "context_not_allowed" in result.reason

    def test_signal_when_required_conditions_met(self):
        """Todas las required conditions activas → señal LONG."""
        now = _NOW_MS
        reg = FakeRegistry(
            data={
                "orderflow": {
                    "sat_on_bid": True,
                    "delta_accum_24bars_4h": 999.0,
                },
            },
            modules=["orderflow"],
        )

        cond1 = _cond("sat_on_bid", value=True, description="Sat on bid")
        cond2 = _cond("delta_accum_24bars", "orderflow", "4h", ">", 0, "Delta 4H positivo")

        strategy = _make_strategy(
            direction="LONG",
            required_conditions=[cond1, cond2],
        )
        ctx = _make_context(now_ms=now)

        result = _evaluator(reg).evaluate_strategy(strategy, ctx, now)

        assert result.signal == "LONG"
        assert result.all_conditions_met is True
        assert result.convergence_score == 1

    def test_hold_when_required_condition_fails(self):
        """Una required condition falla → HOLD."""
        now = _NOW_MS
        reg = FakeRegistry(
            data={
                "orderflow": {
                    "sat_on_bid": False,  # falla
                    "delta_accum_24bars_4h": 999.0,
                },
            },
            modules=["orderflow"],
        )

        cond1 = _cond("sat_on_bid", value=True, description="Sat on bid")
        cond2 = _cond("delta_accum_24bars", "orderflow", "4h", ">", 0, "Delta 4H positivo")

        strategy = _make_strategy(
            direction="LONG",
            required_conditions=[cond1, cond2],
        )
        ctx = _make_context(now_ms=now)

        result = _evaluator(reg).evaluate_strategy(strategy, ctx, now)

        assert result.signal == "HOLD"
        assert result.all_conditions_met is False

    def test_optional_conditions_min_required(self):
        """Optional conditions: min_required debe cumplirse para señal."""
        now = _NOW_MS
        reg = FakeRegistry(
            data={
                "orderflow": {
                    "sat_on_bid": True,
                    "absorption": False,
                },
            },
            modules=["orderflow"],
        )

        req = _cond("sat_on_bid", value=True, description="Required condition")
        opt1 = _cond("sat_on_bid", value=True, description="Optional 1")
        opt2 = _cond("absorption", value=True, description="Optional 2 - fails")

        strategy = _make_strategy(
            direction="LONG",
            required_conditions=[req],
            optional_conditions=[opt1, opt2],
            min_optional=1,
        )
        ctx = _make_context(now_ms=now)

        result = _evaluator(reg).evaluate_strategy(strategy, ctx, now)

        # 1 optional passed (opt1), min_required=1 → OK
        assert result.signal == "LONG"
        assert result.optional_passed == 1
        assert result.optional_required == 1

    def test_hold_when_optional_below_min_required(self):
        """Optional conditions: menos que min_required → HOLD."""
        now = _NOW_MS
        reg = FakeRegistry(
            data={
                "orderflow": {
                    "sat_on_bid": True,
                    "absorption": False,
                },
            },
            modules=["orderflow"],
        )

        req = _cond("sat_on_bid", value=True, description="Required condition")
        opt1 = _cond("sat_on_bid", value=True, description="Optional 1")
        opt2 = _cond("absorption", value=True, description="Optional 2 - fails")

        strategy = _make_strategy(
            direction="LONG",
            required_conditions=[req],
            optional_conditions=[opt1, opt2],
            min_optional=2,  # requiere 2, solo 1 pasa
        )
        ctx = _make_context(now_ms=now)

        result = _evaluator(reg).evaluate_strategy(strategy, ctx, now)

        assert result.signal == "HOLD"
        assert result.optional_passed == 1
        assert result.optional_required == 2

    def test_market_mode_filtering(self):
        """Market mode diferente al permitido → HOLD."""
        now = _NOW_MS
        reg = FakeRegistry(
            data={
                "orderflow": {
                    "sat_on_bid": True,
                },
            },
            modules=["orderflow"],
        )

        cond = _cond("sat_on_bid", value=True, description="Sat on bid")

        # Estrategia solo permite TRENDING_BULLISH
        strategy = _make_strategy(
            direction="LONG",
            required_conditions=[cond],
            allowed_modes=["TRENDING_BULLISH"],
        )
        # Pero contexto está en RANGE
        ctx = _make_context(market_mode="RANGE", now_ms=now)

        result = _evaluator(reg).evaluate_strategy(strategy, ctx, now)

        assert result.signal == "HOLD"
        assert result.market_mode_allows is False

    def test_convergence_score_reflects_optionals(self):
        """Convergence score es 1 cuando hay señal válida."""
        now = _NOW_MS
        reg = FakeRegistry(
            data={
                "orderflow": {
                    "sat_on_bid": True,
                },
                "general": {
                    "ohlcv_close": 50_000.0,
                },
            },
            modules=["orderflow", "general"],
        )

        req = _cond("sat_on_bid", value=True, description="Required")
        opt1 = _cond("sat_on_bid", value=True, description="Optional 1")
        opt2 = _cond("sat_on_bid", value=True, description="Optional 2")

        strategy = _make_strategy(
            direction="LONG",
            required_conditions=[req],
            optional_conditions=[opt1, opt2],
            min_optional=1,
        )
        ctx = _make_context(now_ms=now)

        result = _evaluator(reg).evaluate_strategy(strategy, ctx, now)

        assert result.signal == "LONG"
        assert result.convergence_score == 1
        assert result.required_met["Required"] is True
        assert result.optional_passed == 2

    def test_evaluation_result_has_required_met_dict(self):
        """EvaluationResult.required_met es un dict con descriptions como keys."""
        now = _NOW_MS
        reg = FakeRegistry(
            data={
                "orderflow": {
                    "sat_on_bid": True,
                },
            },
            modules=["orderflow"],
        )

        cond1 = _cond("sat_on_bid", value=True, description="Sat on bid condition")
        cond2 = _cond("sat_on_bid", value=True, description="Another condition")

        strategy = _make_strategy(
            direction="LONG",
            required_conditions=[cond1, cond2],
        )
        ctx = _make_context(now_ms=now)

        result = _evaluator(reg).evaluate_strategy(strategy, ctx, now)

        assert "Sat on bid condition" in result.required_met
        assert "Another condition" in result.required_met
        assert result.required_met["Sat on bid condition"] is True
        assert result.required_met["Another condition"] is True

    def test_evaluation_result_has_optional_met_dict(self):
        """EvaluationResult.optional_met es un dict con descriptions como keys."""
        now = _NOW_MS
        reg = FakeRegistry(
            data={
                "orderflow": {
                    "sat_on_bid": True,
                },
            },
            modules=["orderflow"],
        )

        req = _cond("sat_on_bid", value=True, description="Required")
        opt1 = _cond("sat_on_bid", value=True, description="Optional sat")

        strategy = _make_strategy(
            direction="LONG",
            required_conditions=[req],
            optional_conditions=[opt1],
            min_optional=1,
        )
        ctx = _make_context(now_ms=now)

        result = _evaluator(reg).evaluate_strategy(strategy, ctx, now)

        assert "Optional sat" in result.optional_met
        assert result.optional_met["Optional sat"] is True


# ── Tests de posición sizing basada en convergencia ─────────────────────────────

class TestPositionSizing:

    def test_base_size_with_minimal_optionals(self):
        """Position size base cuando se cumple mínimo de opcionales."""
        now = _NOW_MS
        reg = FakeRegistry(
            data={
                "orderflow": {
                    "sat_on_bid": True,
                },
                "general": {
                    "ohlcv_close": 50_000.0,
                },
            },
            modules=["orderflow", "general"],
        )

        req = _cond("sat_on_bid", value=True, description="Required")
        opt1 = _cond("sat_on_bid", value=True, description="Optional 1")

        pos_size = PositionSizeConfig(base_pct=1.0, per_extra_optional=0.25, max_pct=2.5)
        strategy = _make_strategy(
            direction="LONG",
            required_conditions=[req],
            optional_conditions=[opt1],
            min_optional=1,
        )
        strategy.position_size = pos_size
        ctx = _make_context(now_ms=now)

        result = _evaluator(reg).evaluate_strategy(strategy, ctx, now)

        assert result.signal == "LONG"
        assert result.position_size_pct == 1.0  # base_pct

    def test_increased_size_with_extra_optionals(self):
        """Position size aumenta con opcionales extras cumplidos."""
        now = _NOW_MS
        reg = FakeRegistry(
            data={
                "orderflow": {
                    "sat_on_bid": True,
                    "delta_5m": 100.0,
                },
                "general": {
                    "ohlcv_close": 50_000.0,
                },
            },
            modules=["orderflow", "general"],
        )

        req = _cond("sat_on_bid", value=True, description="Required")
        opt1 = _cond("sat_on_bid", value=True, description="Optional 1")
        # delta_5m tiene valor 100.0 → comparar con > 0 (no == True que sería == 1)
        opt2 = _cond("delta_5m", module="orderflow", operator=">", value=0, description="Optional 2")

        pos_size = PositionSizeConfig(base_pct=1.0, per_extra_optional=0.25, max_pct=2.5)
        strategy = _make_strategy(
            direction="LONG",
            required_conditions=[req],
            optional_conditions=[opt1, opt2],
            min_optional=1,
        )
        strategy.position_size = pos_size
        ctx = _make_context(now_ms=now)

        result = _evaluator(reg).evaluate_strategy(strategy, ctx, now)

        assert result.signal == "LONG"
        # 2 optionals passed, min=1, extra=1 → 1.0 + 1*0.25 = 1.25
        assert result.position_size_pct == 1.25

    def test_size_capped_at_max(self):
        """Position size no excede max_pct."""
        now = _NOW_MS
        reg = FakeRegistry(
            data={
                "orderflow": {
                    "sat_on_bid": True,
                    "delta_5m": 100.0,
                    "absorption": True,
                },
                "general": {
                    "ohlcv_close": 50_000.0,
                },
            },
            modules=["orderflow", "general"],
        )

        req = _cond("sat_on_bid", value=True, description="Required")
        opt1 = _cond("sat_on_bid", value=True, description="Optional 1")
        # delta_5m tiene valor 100.0 → comparar con > 0 (no == True que sería == 1)
        opt2 = _cond("delta_5m", module="orderflow", operator=">", value=0, description="Optional 2")
        opt3 = _cond("absorption", value=True, description="Optional 3")

        pos_size = PositionSizeConfig(base_pct=1.0, per_extra_optional=0.5, max_pct=2.0)
        strategy = _make_strategy(
            direction="LONG",
            required_conditions=[req],
            optional_conditions=[opt1, opt2, opt3],
            min_optional=1,
        )
        strategy.position_size = pos_size
        ctx = _make_context(now_ms=now)

        result = _evaluator(reg).evaluate_strategy(strategy, ctx, now)

        assert result.signal == "LONG"
        # 3 optionals passed, min=1, extra=2 → 1.0 + 2*0.5 = 2.0
        # but max_pct = 2.0
        assert result.position_size_pct == 2.0


# ── Tests de edge cases ───────────────────────────────────────────────────────

class TestEdgeCases:

    def test_empty_required_conditions(self):
        """Sin required conditions → HOLD (no hay trigger base)."""
        now = _NOW_MS
        ctx = _make_context(now_ms=now)

        result = _evaluator().evaluate_strategy(_make_strategy(), ctx, now)

        assert result.signal == "HOLD"

    def test_indicator_not_in_registry(self):
        """Indicador no existe → condición falla (returns False)."""
        now = _NOW_MS
        reg = FakeRegistry(
            data={
                "orderflow": {
                    "sat_on_bid": True,
                },
            },
            modules=["orderflow"],
        )

        cond = _cond("non_existent_indicator", value=True, description="Not exists")

        strategy = _make_strategy(
            direction="LONG",
            required_conditions=[cond],
        )
        ctx = _make_context(now_ms=now)

        result = _evaluator(reg).evaluate_strategy(strategy, ctx, now)

        assert result.signal == "HOLD"

    def test_module_not_in_registry(self):
        """Módulo no existe → condición falla."""
        now = _NOW_MS
        reg = FakeRegistry(data={}, modules=[])  # registry vacío

        cond = _cond("sat_on_bid", module="orderflow", value=True, description="Not exists")

        strategy = _make_strategy(
            direction="LONG",
            required_conditions=[cond],
        )
        ctx = _make_context(now_ms=now)

        result = _evaluator(reg).evaluate_strategy(strategy, ctx, now)

        assert result.signal == "HOLD"

    def test_optional_conditions_none(self):
        """Sin optional conditions → solo requiere required."""
        now = _NOW_MS
        reg = FakeRegistry(
            data={
                "orderflow": {
                    "sat_on_bid": True,
                },
            },
            modules=["orderflow"],
        )

        req = _cond("sat_on_bid", value=True, description="Required")

        strategy = _make_strategy(
            direction="LONG",
            required_conditions=[req],
            optional_conditions=None,  # sin opcionales
            min_optional=0,
        )
        ctx = _make_context(now_ms=now)

        result = _evaluator(reg).evaluate_strategy(strategy, ctx, now)

        assert result.signal == "LONG"
        assert result.optional_passed == 0
        assert result.optional_required == 0

    def test_short_direction(self):
        """SHORT direction funciona igual que LONG."""
        now = _NOW_MS
        reg = FakeRegistry(
            data={
                "orderflow": {
                    "sat_on_ask": True,
                },
            },
            modules=["orderflow"],
        )

        req = _cond("sat_on_ask", value=True, description="Required for short")

        strategy = _make_strategy(
            direction="SHORT",
            required_conditions=[req],
        )
        ctx = _make_context(market_mode="TRENDING_BEARISH", now_ms=now)

        result = _evaluator(reg).evaluate_strategy(strategy, ctx, now)

        assert result.signal == "SHORT"
        assert result.all_conditions_met is True
