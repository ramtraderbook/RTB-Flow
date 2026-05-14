"""Tests para SignalEngine._evaluate_condition — comportamiento post-fix.

Cubre:
  1. Módulo ausente en backtest → BacktestInvalidStrategyError (NO True silencioso)
  2. Módulo ausente en live    → False (sin excepción)
  3. Indicador None en backtest → False (NO True silencioso, NO excepción)
  4. Indicador None en live    → False
  5. Caso feliz: condición cumplida → True
  6. Caso feliz: condición no cumplida → False
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import pytest

from backend.signals.engine import SignalEngine
from backend.signals.models import BacktestInvalidStrategyError, SignalCondition


# ── Fake registry mínimo ──────────────────────────────────────────────────────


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


# ── Helper ────────────────────────────────────────────────────────────────────


def _make_engine(
    *,
    modules: List[str],
    data: Optional[Dict[str, Dict[str, Any]]] = None,
    backtest_mode: bool = False,
    backtest_mode_str: Optional[str] = None,
) -> SignalEngine:
    """Construye un SignalEngine con FakeRegistry ajustado al test."""
    registry = FakeRegistry(data=data, modules=modules)
    engine = SignalEngine(registry)  # type: ignore[arg-type]
    if backtest_mode:
        engine.set_backtest_mode(True, mode_str=backtest_mode_str)
    return engine


def _make_condition(
    module: str = "general",
    indicator: str = "price",
    operator: str = ">",
    value: Any = 0,
    timeframe: Optional[str] = None,
) -> SignalCondition:
    return SignalCondition(
        module=module,
        indicator=indicator,
        operator=operator,
        value=value,
        description=f"{module}.{indicator} {operator} {value}",
        timeframe=timeframe,
    )


# ── Tests ─────────────────────────────────────────────────────────────────────


class TestModuloAusenteBacktest:
    """Módulo ausente en backtest debe abortar con BacktestInvalidStrategyError."""

    def test_raises_sin_modo_str(self) -> None:
        """Sin modo_str el mensaje es genérico pero igual lanza la excepción."""
        engine = _make_engine(modules=["general"], backtest_mode=True, backtest_mode_str=None)
        cond = _make_condition(module="depth", indicator="dom_imbalance", operator=">", value=0.5)

        with pytest.raises(BacktestInvalidStrategyError) as exc_info:
            engine._evaluate_condition(cond)

        assert "depth" in str(exc_info.value)

    def test_raises_con_modo_fast(self) -> None:
        """Con modo_str='fast' el mensaje incluye el modo."""
        engine = _make_engine(modules=["general"], backtest_mode=True, backtest_mode_str="fast")
        cond = _make_condition(module="depth", indicator="dom_imbalance", operator=">", value=0.5)

        with pytest.raises(BacktestInvalidStrategyError) as exc_info:
            engine._evaluate_condition(cond)

        msg = str(exc_info.value)
        assert "depth" in msg
        assert "fast" in msg

    def test_raises_con_modo_precise(self) -> None:
        """Con modo_str='precise' también lanza y menciona el módulo y el modo."""
        engine = _make_engine(modules=["general"], backtest_mode=True, backtest_mode_str="precise")
        cond = _make_condition(module="depth", indicator="wall_bid", operator="==", value=True)

        with pytest.raises(BacktestInvalidStrategyError):
            engine._evaluate_condition(cond)


class TestModuloAusenteLive:
    """Módulo ausente en live → False, sin excepción."""

    def test_returns_false_sin_modulo(self) -> None:
        engine = _make_engine(modules=["general"], backtest_mode=False)
        cond = _make_condition(module="depth", indicator="dom_imbalance", operator=">", value=0.5)

        result = engine._evaluate_condition(cond)

        assert result is False

    def test_no_raises_en_live(self) -> None:
        engine = _make_engine(modules=["general"], backtest_mode=False)
        cond = _make_condition(module="depth", indicator="wall_bid", operator="==", value=True)

        # No debe lanzar ninguna excepción
        engine._evaluate_condition(cond)


class TestIndicadorNone:
    """Indicador None → False en backtest y live (paridad con live)."""

    def test_indicador_none_en_backtest_es_false(self) -> None:
        """None en warmup → False, no True, no excepción."""
        data = {"general": {"price": None}}
        engine = _make_engine(modules=["general"], data=data, backtest_mode=True, backtest_mode_str="fast")
        cond = _make_condition(module="general", indicator="price", operator=">", value=0)

        result = engine._evaluate_condition(cond)

        assert result is False

    def test_indicador_none_en_live_es_false(self) -> None:
        data = {"general": {"price": None}}
        engine = _make_engine(modules=["general"], data=data, backtest_mode=False)
        cond = _make_condition(module="general", indicator="price", operator=">", value=0)

        result = engine._evaluate_condition(cond)

        assert result is False

    def test_subfield_none_en_backtest_es_false(self) -> None:
        """Subfield del dict es None → False."""
        data = {"general": {"oi_divergence": {"signal": None}}}
        engine = _make_engine(modules=["general"], data=data, backtest_mode=True, backtest_mode_str="fast")
        cond = _make_condition(module="general", indicator="oi_divergence.signal", operator="==", value="bullish")

        result = engine._evaluate_condition(cond)

        assert result is False

    def test_subfield_none_en_live_es_false(self) -> None:
        data = {"general": {"oi_divergence": {"signal": None}}}
        engine = _make_engine(modules=["general"], data=data, backtest_mode=False)
        cond = _make_condition(module="general", indicator="oi_divergence.signal", operator="==", value="bullish")

        result = engine._evaluate_condition(cond)

        assert result is False

    def test_valor_no_dict_cuando_se_espera_subfield_es_false(self) -> None:
        """Si el valor es escalar pero la condición usa dot-notation → False."""
        data = {"general": {"oi_divergence": 42.0}}
        engine = _make_engine(modules=["general"], data=data, backtest_mode=True, backtest_mode_str="fast")
        cond = _make_condition(module="general", indicator="oi_divergence.signal", operator="==", value="bullish")

        result = engine._evaluate_condition(cond)

        assert result is False


class TestCasoFeliz:
    """Condición con valor real → True o False según la comparación."""

    def test_condicion_cumplida_retorna_true(self) -> None:
        data = {"general": {"price": 95_000.0}}
        engine = _make_engine(modules=["general"], data=data)
        cond = _make_condition(module="general", indicator="price", operator=">", value=90_000.0)

        assert engine._evaluate_condition(cond) is True

    def test_condicion_no_cumplida_retorna_false(self) -> None:
        data = {"general": {"price": 80_000.0}}
        engine = _make_engine(modules=["general"], data=data)
        cond = _make_condition(module="general", indicator="price", operator=">", value=90_000.0)

        assert engine._evaluate_condition(cond) is False

    def test_condicion_bool_true(self) -> None:
        data = {"orderflow": {"absorption_active": True}}
        engine = _make_engine(modules=["orderflow"], data=data)
        cond = _make_condition(module="orderflow", indicator="absorption_active", operator="==", value=True)

        assert engine._evaluate_condition(cond) is True

    def test_condicion_con_timeframe(self) -> None:
        """El resolver concatena indicator + timeframe: price_4h."""
        data = {"general": {"price_4h": 95_000.0}}
        engine = _make_engine(modules=["general"], data=data)
        cond = _make_condition(module="general", indicator="price", operator=">", value=90_000.0, timeframe="4h")

        assert engine._evaluate_condition(cond) is True

    def test_subfield_dict_cumplido(self) -> None:
        data = {"general": {"oi_divergence": {"signal": "bullish"}}}
        engine = _make_engine(modules=["general"], data=data)
        cond = _make_condition(module="general", indicator="oi_divergence.signal", operator="==", value="bullish")

        assert engine._evaluate_condition(cond) is True
