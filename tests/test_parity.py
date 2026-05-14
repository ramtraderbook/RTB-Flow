import asyncio
from typing import Any, Sequence

import pytest

from backend.indicators.base import BaseIndicatorModule, IndicatorRegistry
from backend.signals.context_state import ContextState
from backend.signals.engine import SignalEngine
from backend.signals.models import BacktestInvalidStrategyError, SignalCondition, SignalType, Strategy


class StubIndicatorModule(BaseIndicatorModule):
    """Pequeño stub para alimentar indicadores en tests."""

    def __init__(self, module_name: str) -> None:
        super().__init__(module_name)

    async def initialize(self) -> None:
        return None

    def get_metadata(self) -> dict[str, dict]:
        return {}

    def set_value(self, name: str, value: Any) -> None:
        self._set(name, value)


def _make_context(now_ms: float) -> ContextState:
    context = ContextState()
    context.evaluated_at = max(0.0, now_ms - 1_000.0)
    context.valid_until = now_ms + 60_000.0
    context.market_mode = "TRENDING_BULLISH"
    context.long_context_allowed = True
    context.short_context_allowed = True
    return context


async def _evaluate_with_context(engine: SignalEngine, now_ms: float):
    context = _make_context(now_ms)
    engine._context = context
    engine.current_market_mode = context.market_mode
    engine._last_evaluation = now_ms
    engine._freshness_was_stale = False
    engine._current_position = None
    return await engine.evaluate(timestamp_ms=now_ms)


def _build_engine(required_conditions: Sequence[SignalCondition]) -> SignalEngine:
    registry = IndicatorRegistry()
    general = StubIndicatorModule("general")
    general.set_value("ohlcv_close", 1_234.5)
    registry.register_module(general)

    engine = SignalEngine(registry)
    engine.signal_logger.log_signal = lambda signal: None
    strategy = Strategy(
        name="parity_test",
        version="0.1",
        description="Parity smoke test strategy",
        direction="LONG",
        required_conditions=list(required_conditions),
        allowed_market_modes=[
            "TRENDING_BULLISH",
            "TRENDING_BEARISH",
            "RANGE",
            "TRANSITION",
        ],
    )
    engine.add_strategy(strategy)
    return engine


def _price_positive_condition() -> SignalCondition:
    return SignalCondition(
        module="general",
        indicator="ohlcv_close",
        operator=">",
        value=0,
        description="Precio positivo",
    )


def test_freshness_stale_blocks_live_not_backtest() -> None:
    engine = _build_engine([_price_positive_condition()])
    now_ms = 1_000_000.0

    live_signals = asyncio.run(_evaluate_with_context(engine, now_ms))
    assert not live_signals, "Live mode should HOLD when aggTrade/depth never touched."

    engine._backtest_mode = True
    engine.trigger_evaluator._backtest_mode = True
    engine.trigger_evaluator._freshness_tracker = None
    engine.exit_manager._freshness_tracker = None

    backtest_signals = asyncio.run(_evaluate_with_context(engine, now_ms + 1_000.0))
    assert len(backtest_signals) == 1
    assert backtest_signals[0].type == SignalType.LONG


def test_same_signals_backtest_vs_live_sim() -> None:
    condition = _price_positive_condition()
    now_ms = 1_000_000.0

    engine_live = _build_engine([condition])
    engine_live.touch_source("aggTrade", now_ms)
    engine_live.touch_source("depth", now_ms)
    live_signals = asyncio.run(_evaluate_with_context(engine_live, now_ms))

    engine_backtest = _build_engine([_price_positive_condition()])
    engine_backtest._backtest_mode = True
    engine_backtest.trigger_evaluator._backtest_mode = True
    engine_backtest.trigger_evaluator._freshness_tracker = None
    engine_backtest.exit_manager._freshness_tracker = None
    engine_backtest.touch_source("aggTrade", now_ms)
    engine_backtest.touch_source("depth", now_ms)
    backtest_signals = asyncio.run(_evaluate_with_context(engine_backtest, now_ms))

    assert len(live_signals) == len(backtest_signals) == 1
    assert live_signals[0].type == backtest_signals[0].type == SignalType.LONG


def test_depth_absent_aborts_backtest() -> None:
    """Módulo ausente en backtest → BacktestInvalidStrategyError (no señal silenciosa).

    Comportamiento anterior (incorrecto): depth ausente era "neutral" en backtest (True),
    lo que producía señales LONG fantasma sin datos de profundidad.
    Comportamiento correcto: abortar con excepción clara para que el caller
    sepa que la estrategia es incompatible con el modo de backtest activo.
    """
    depth_condition = SignalCondition(
        module="depth",
        indicator="dom_imbalance_pct",
        operator=">",
        value=0,
        description="depth module required",
    )
    now_ms = 1_000_000.0

    # En live: depth ausente → False (condición no cumplida), sin excepción.
    engine_live = _build_engine([depth_condition])
    engine_live.touch_source("aggTrade", now_ms)
    engine_live.touch_source("depth", now_ms)
    live_signals = asyncio.run(_evaluate_with_context(engine_live, now_ms))
    assert live_signals == []

    # En backtest: depth ausente → BacktestInvalidStrategyError (abortar, no silenciar).
    engine_backtest = _build_engine([depth_condition])
    engine_backtest._backtest_mode = True
    engine_backtest.trigger_evaluator._backtest_mode = True
    engine_backtest.trigger_evaluator._freshness_tracker = None
    engine_backtest.exit_manager._freshness_tracker = None
    engine_backtest.touch_source("aggTrade", now_ms)
    engine_backtest.touch_source("depth", now_ms)

    with pytest.raises(BacktestInvalidStrategyError) as exc_info:
        asyncio.run(_evaluate_with_context(engine_backtest, now_ms))

    assert "depth" in str(exc_info.value)
