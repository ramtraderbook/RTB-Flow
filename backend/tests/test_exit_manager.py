"""Tests unitarios y de integración para ExitManager.

Cubre:
  - SL/TP (6 tests): fix del bug crítico de precio vs niveles
  - Trailing Stop (8 tests): activación, tipos, invariante no-retroceso
  - Invalidación de contexto (3 tests): market mode change
  - Max hold y Exhaustion (3 tests): tiempo máximo, agotamiento de tape
  - Prioridad de mecanismos (3 tests): orden SL > TP > Trailing > Context > Time
  - Flujos completos (2 tests): partial exit + trailing, SL inmediato
"""
from __future__ import annotations

from typing import Any, Dict, Optional

import pytest

from backend.signals.exit_manager import ExitManager, ExitSignal, OpenPosition
from backend.signals.models import ExitConfig
from backend.signals.context_state import ContextState


# ── Helpers ───────────────────────────────────────────────────────────────────

class FakeRegistry:
    """Registry mínimo para tests — devuelve valores de un dict configurable."""

    def __init__(self, data: Optional[Dict[str, Dict[str, Any]]] = None):
        self._data: Dict[str, Dict[str, Any]] = data or {}

    def get(self, module: str, key: str) -> Any:
        return self._data.get(module, {}).get(key)

    def get_module(self, module: str) -> Any:
        return self._data.get(module)

    def set(self, module: str, key: str, value: Any) -> None:
        if module not in self._data:
            self._data[module] = {}
        self._data[module][key] = value


def make_position(
    direction: str = "LONG",
    entry: float = 100_000.0,
    sl: float = 99_500.0,
    tp1: float = 101_000.0,
    tp2: Optional[float] = 102_000.0,
    convergence_score: int = 1,
    **kwargs,
) -> OpenPosition:
    """Crea un OpenPosition con valores default razonables.

    risk = |entry - sl| = 500 (LONG default)
    R1   = entry + risk = 100_500 (activación de trailing con activation_rr=1.0)
    """
    pos = OpenPosition(
        strategy_name="test_strategy",
        direction=direction,
        entry_price=entry,
        entry_time_ms=0.0,
        initial_sl=sl,
        current_sl=sl,
        tp1_price=tp1,
        tp2_price=tp2,
        convergence_score=convergence_score,
        **kwargs,
    )
    # Inicializar watermarks en entry_price (solo si no vinieron por kwargs)
    if "highest_price" not in kwargs:
        pos.highest_price = entry
    if "lowest_price" not in kwargs:
        pos.lowest_price = entry
    return pos


def make_context(
    long_allowed: bool = True,
    short_allowed: bool = True,
    market_mode: str = "TRENDING_BULLISH",
) -> ContextState:
    """ContextState sano por defecto — permite dirección según parámetros."""
    ctx = ContextState()
    ctx.long_context_allowed = long_allowed
    ctx.short_context_allowed = short_allowed
    ctx.market_mode = market_mode
    return ctx


def make_manager(registry: Optional[FakeRegistry] = None) -> ExitManager:
    return ExitManager(registry or FakeRegistry())


# ── 1. Stop Loss y Take Profit ────────────────────────────────────────────────

class TestStopLossAndTakeProfit:
    """Tests del fix crítico: price vs SL/TP no se monitoreaba en live."""

    def test_sl_hit_long(self):
        """LONG: precio cae exactamente al SL → stop_loss, 100% close."""
        manager = make_manager()
        pos = make_position()
        ctx = make_context()

        result = manager.check_exit(pos, 99_500.0, ctx, 0.0)

        assert result is not None
        assert result.reason == "stop_loss"
        assert result.close_pct == 100.0
        assert result.exit_price == 99_500.0

    def test_sl_hit_short(self):
        """SHORT: precio sube al SL → stop_loss."""
        manager = make_manager()
        # SHORT: entry=100_000, sl=100_500 (arriba), tp1=99_000, tp2=98_000
        pos = make_position(
            direction="SHORT",
            entry=100_000.0,
            sl=100_500.0,
            tp1=99_000.0,
            tp2=98_000.0,
        )
        ctx = make_context()

        result = manager.check_exit(pos, 100_500.0, ctx, 0.0)

        assert result is not None
        assert result.reason == "stop_loss"
        assert result.close_pct == 100.0

    def test_sl_not_hit(self):
        """Precio entre SL y TP → sin señal de salida."""
        manager = make_manager()
        # sl=99_500, tp1=101_000: precio 99_600 ∈ (99_500, 101_000)
        pos = make_position()
        ctx = make_context()

        result = manager.check_exit(pos, 99_600.0, ctx, 0.0)

        assert result is None

    def test_tp1_hit_partial(self):
        """Precio alcanza TP1 → take_profit_1 con close_pct=50 del ExitConfig."""
        manager = make_manager()
        config = ExitConfig(tp1_close_pct=50.0)
        pos = make_position(tp1=101_000.0, tp2=102_000.0, exit_config=config)
        ctx = make_context()

        result = manager.check_exit(pos, 101_000.0, ctx, 0.0)

        assert result is not None
        assert result.reason == "take_profit_1"
        assert result.close_pct == 50.0
        assert result.exit_price == 101_000.0

    def test_tp2_hit_after_tp1(self):
        """tp1_hit=True, precio alcanza TP2 → take_profit_2, 100% close."""
        manager = make_manager()
        # tp1_hit=True: TP1 ya ejecutado, buscamos TP2
        pos = make_position(tp1=101_000.0, tp2=102_000.0, tp1_hit=True)
        ctx = make_context()

        result = manager.check_exit(pos, 102_000.0, ctx, 0.0)

        assert result is not None
        assert result.reason == "take_profit_2"
        assert result.close_pct == 100.0
        assert result.exit_price == 102_000.0

    def test_tp2_skipped_if_none(self):
        """tp1_hit=True pero tp2_price=None → no genera señal TP2."""
        manager = make_manager()
        pos = make_position(tp1=101_000.0, tp2=None, tp1_hit=True)
        ctx = make_context()

        # Precio sobre donde estaría TP2: ninguna condición aplica
        result = manager.check_exit(pos, 102_000.0, ctx, 0.0)

        assert result is None


# ── 2. Trailing Stop ──────────────────────────────────────────────────────────

class TestTrailingStop:
    """Tests del sistema de trailing stop — activación, tipos e invariante."""

    def test_trailing_inactive_below_activation(self):
        """Profit < activation_rr → trailing no se activa, SL sin cambio."""
        config = ExitConfig(
            trailing_enabled=True,
            trailing_type="percentage",
            trailing_activation_rr=1.0,  # requiere 1R = 500 pts
            trailing_pct=0.3,
        )
        manager = make_manager()
        pos = make_position(tp1=102_000.0, tp2=103_000.0, exit_config=config)
        ctx = make_context()

        # rr = (100_400 - 100_000) / 500 = 0.8 < 1.0 → no activar
        result = manager.check_exit(pos, 100_400.0, ctx, 0.0)

        assert result is None
        assert pos.trailing_activated is False
        assert pos.current_sl == 99_500.0  # SL no se movió

    def test_trailing_breakeven_activated(self):
        """Profit exactamente = activation_rr, type=breakeven → SL sube a entry_price."""
        config = ExitConfig(
            trailing_enabled=True,
            trailing_type="breakeven",
            trailing_activation_rr=1.0,
        )
        manager = make_manager()
        pos = make_position(tp1=102_000.0, tp2=103_000.0, exit_config=config)
        ctx = make_context()

        # rr = (100_500 - 100_000) / 500 = 1.0 → activar
        # _trail_breakeven: new_sl = max(100_000, 99_500) = 100_000
        result = manager.check_exit(pos, 100_500.0, ctx, 0.0)

        assert pos.trailing_activated is True
        assert pos.current_sl == 100_000.0  # SL en break-even exacto
        assert result is None  # precio 100_500 > SL 100_000, posición abierta

    def test_trailing_percentage_advances(self):
        """Precio sube → trailing percentage mueve SL hacia arriba."""
        config = ExitConfig(
            trailing_enabled=True,
            trailing_type="percentage",
            trailing_activation_rr=1.0,
            trailing_pct=0.3,
        )
        manager = make_manager()
        pos = make_position(tp1=102_000.0, tp2=103_000.0, exit_config=config)
        ctx = make_context()

        # rr = (100_600 - 100_000) / 500 = 1.2 → activar
        # highest=100_600, new_sl = 100_600 * (1 - 0.003) = 100_298.2
        result = manager.check_exit(pos, 100_600.0, ctx, 0.0)

        assert result is None
        assert pos.trailing_activated is True
        assert pos.current_sl > 99_500.0
        expected_sl = 100_600.0 * (1 - 0.003)
        assert abs(pos.current_sl - expected_sl) < 0.01

    def test_trailing_percentage_never_retracts(self):
        """SL nunca retrocede aunque el precio baje — invariante crítica."""
        config = ExitConfig(
            trailing_enabled=True,
            trailing_type="percentage",
            trailing_activation_rr=1.0,
            trailing_pct=0.3,
        )
        manager = make_manager()
        pos = make_position(tp1=102_000.0, tp2=103_000.0, exit_config=config)
        ctx = make_context()

        # Paso 1: precio sube a 100_700 → SL avanza
        manager.check_exit(pos, 100_700.0, ctx, 0.0)
        sl_after_high = pos.current_sl
        assert sl_after_high > 99_500.0

        # Paso 2: precio baja a 100_500 (por encima del SL — no cierra)
        result = manager.check_exit(pos, 100_500.0, ctx, 0.0)

        assert result is None
        # SL no retrocedió
        assert pos.current_sl == sl_after_high

    def test_trailing_structure_vpoc(self):
        """VPOC 5m disponible → SL se mueve al VPOC menos offset."""
        reg = FakeRegistry({"orderflow": {"footprint_vpoc_5m": 100_300.0}})
        manager = ExitManager(reg)
        config = ExitConfig(
            trailing_enabled=True,
            trailing_type="structure",
            trailing_activation_rr=1.0,
            trailing_use_vpoc=True,
            trailing_offset_pct=0.05,  # offset = 0.05/100 * 100_000 = 50
        )
        pos = make_position(tp1=102_000.0, tp2=103_000.0, exit_config=config)
        ctx = make_context()

        # price=100_600: rr=1.2 → activar
        # VPOC=100_300, offset_amount=50 → adjusted=100_250
        # Filtro LONG: 100_250 > sl(99_500) ✓, 100_250 > entry(100_000) ✓, 100_250 < price(100_600) ✓
        result = manager.check_exit(pos, 100_600.0, ctx, 0.0)

        assert result is None  # precio > nuevo SL, posición sigue abierta
        assert pos.trailing_activated is True
        assert abs(pos.current_sl - 100_250.0) < 1.0

    def test_trailing_structure_fallback_to_pct(self):
        """Sin VPOC ni VWAP disponibles → trailing structure degrada a percentage."""
        reg = FakeRegistry()  # registry vacío, sin indicadores
        manager = ExitManager(reg)
        config = ExitConfig(
            trailing_enabled=True,
            trailing_type="structure",
            trailing_activation_rr=1.0,
            trailing_use_vpoc=True,
            trailing_pct=0.3,  # usado en el fallback
        )
        pos = make_position(tp1=102_000.0, tp2=103_000.0, exit_config=config)
        ctx = make_context()

        manager.check_exit(pos, 100_600.0, ctx, 0.0)

        # Fallback: new_sl = 100_600 * (1 - 0.003) = 100_298.2
        expected_sl = 100_600.0 * (1 - 0.003)
        assert abs(pos.current_sl - expected_sl) < 0.5

    def test_trailing_hit_generates_signal(self):
        """Trailing SL golpeado tras actualización → ExitSignal trailing_stop."""
        manager = make_manager()
        config = ExitConfig(
            trailing_enabled=True,
            trailing_type="percentage",
            trailing_activation_rr=1.0,
            trailing_pct=0.3,
        )
        # Setup: trailing ya activado previamente, SL en 100_100
        pos = make_position(tp1=102_000.0, tp2=103_000.0, exit_config=config)
        pos.trailing_activated = True
        pos.current_sl = 100_100.0
        pos.highest_price = 101_600.0  # watermark alto — fuerza SL a subir

        ctx = make_context()

        # Mecanismo #1: 101_000 > 100_100 → no SL fijo hit
        # _update_trailing: watermark=101_600 (101_000 < 101_600 → no cambia)
        # _trail_percentage: new_sl = 101_600 * (1-0.003) = 101_116.8 > 100_100 → sube
        # Mecanismo #4 re-check: 101_000 < 101_116.8 → trailing_stop!
        result = manager.check_exit(pos, 101_000.0, ctx, 0.0)

        assert result is not None
        assert result.reason == "trailing_stop"
        assert result.close_pct == 100.0

    def test_trailing_offset_applied(self):
        """El offset de seguridad se calcula como % del entry_price, no del nivel."""
        reg = FakeRegistry({"orderflow": {"footprint_vpoc_5m": 100_400.0}})
        manager = ExitManager(reg)
        config = ExitConfig(
            trailing_enabled=True,
            trailing_type="structure",
            trailing_activation_rr=1.0,
            trailing_use_vpoc=True,
            trailing_offset_pct=0.1,  # offset_amount = 0.1/100 * 100_000 = 100
        )
        pos = make_position(tp1=102_000.0, tp2=103_000.0, exit_config=config)
        ctx = make_context()

        # VPOC=100_400, offset=100 → adjusted=100_300
        # Filtro: 100_300 > sl(99_500) ✓, > entry(100_000) ✓, < price(100_700) ✓
        manager.check_exit(pos, 100_700.0, ctx, 0.0)

        expected_sl = 100_400.0 - (0.1 / 100 * 100_000.0)  # = 100_300.0
        assert abs(pos.current_sl - expected_sl) < 0.01


# ── 3. Invalidación de Contexto ───────────────────────────────────────────────

class TestContextInvalidation:
    """Tests de salida por cambio del contexto macro 4H."""

    def test_context_invalidation_long_not_allowed(self):
        """Contexto LONG no permitido → ExitSignal context_invalidation."""
        config = ExitConfig(exit_on_context_invalidation=True)
        manager = make_manager()
        pos = make_position(exit_config=config)
        ctx = make_context(long_allowed=False)  # LONG no permitido

        result = manager.check_exit(pos, 100_200.0, ctx, 0.0)

        assert result is not None
        assert result.reason == "context_invalidation"
        assert result.close_pct == 100.0

    def test_context_invalidation_short_not_allowed(self):
        """SHORT no permitido → ExitSignal context_invalidation."""
        config = ExitConfig(exit_on_context_invalidation=True)
        manager = make_manager()
        # Para SHORT: entry=100_000, SL encima del entry (100_500), TP debajo (99_000).
        # Precio de prueba 99_800: no toca SL (99_800 < 100_500), no toca TP (99_800 > 99_000).
        # Solo queda context_invalidation como mecanismo activo.
        pos = make_position(direction="SHORT", sl=100_500.0, tp1=99_000.0, tp2=98_000.0, exit_config=config)
        ctx = make_context(short_allowed=False)  # SHORT no permitido

        result = manager.check_exit(pos, 99_800.0, ctx, 0.0)

        assert result is not None
        assert result.reason == "context_invalidation"

    def test_context_invalidation_disabled(self):
        """exit_on_context_invalidation=False → no sale aunque contexto sea inválido."""
        config = ExitConfig(exit_on_context_invalidation=False)
        manager = make_manager()
        pos = make_position(exit_config=config)
        ctx = make_context(long_allowed=False)  # LONG no permitido

        result = manager.check_exit(pos, 100_200.0, ctx, 0.0)

        assert result is None


# ── 4. Max Hold Time y Exhaustion ─────────────────────────────────────────────

class TestMaxHoldAndExhaustion:
    """Tests de salidas basadas en tiempo y señales de tape (Módulo 3.2)."""

    def test_max_hold_exceeded(self):
        """Posición mantenida > max_hold_seconds → ExitSignal max_hold_time."""
        config = ExitConfig(max_hold_seconds=3_600)
        manager = make_manager()
        pos = make_position(exit_config=config)  # entry_time_ms=0

        # now_ms=3_601_000 → 3601s > 3600s
        result = manager.check_exit(pos, 100_200.0, make_context(), 3_601_000.0)

        assert result is not None
        assert result.reason == "max_hold_time"
        assert result.close_pct == 100.0

    def test_max_hold_disabled(self):
        """max_hold_seconds=0 (default) → nunca sale por tiempo."""
        config = ExitConfig(max_hold_seconds=0)
        manager = make_manager()
        pos = make_position(exit_config=config)

        # 99_000 segundos: absurdo pero no debe disparar
        result = manager.check_exit(pos, 100_200.0, make_context(), 99_000_000.0)

        assert result is None

    def test_exhaustion_only_in_profit(self):
        """exit_on_exhaustion: dispara si en profit; silencioso si en pérdida."""
        reg = FakeRegistry({"depth": {"exhaustion_signal": "ABOVE"}})
        manager = ExitManager(reg)
        config = ExitConfig(exit_on_exhaustion=True)
        ctx = make_context()

        # En profit (price > entry) → debe disparar
        pos_profit = make_position(exit_config=config)
        result_profit = manager.check_exit(pos_profit, 100_200.0, ctx, 0.0)

        assert result_profit is not None
        assert result_profit.reason == "tape_exhaustion"

        # En pérdida (price < entry) → NO debe disparar
        pos_loss = make_position(exit_config=config)
        result_loss = manager.check_exit(pos_loss, 99_800.0, ctx, 0.0)

        assert result_loss is None


# ── 5. Prioridad de Mecanismos ────────────────────────────────────────────────

class TestPriority:
    """Verificar orden de evaluación: SL(1) > TP1(2) > TP2(3) > Trail(4) > Ctx(5) > Time(6) > Exh(7)."""

    def test_sl_priority_over_everything(self):
        """SL hit + contexto inválido → reason=stop_loss (mecanismo #1 gana)."""
        config = ExitConfig(exit_on_context_invalidation=True)
        manager = make_manager()
        pos = make_position(exit_config=config)
        ctx = make_context(long_allowed=False)  # contexto también inválido

        result = manager.check_exit(pos, 99_500.0, ctx, 0.0)

        assert result is not None
        assert result.reason == "stop_loss"

    def test_tp1_before_trailing(self):
        """TP1 hit + trailing activado → reason=take_profit_1 (mecanismo #2 vs #4)."""
        config = ExitConfig(
            trailing_enabled=True,
            trailing_type="breakeven",
            trailing_activation_rr=1.0,
            tp1_close_pct=50.0,
        )
        manager = make_manager()
        pos = make_position(tp1=101_000.0, tp2=102_000.0, exit_config=config)
        pos.trailing_activated = True
        pos.current_sl = 100_000.0  # trailing ya en breakeven
        ctx = make_context()

        # precio = TP1 = 101_000 → mecanismo #2 (TP1) se evalúa antes que #4 (trailing)
        result = manager.check_exit(pos, 101_000.0, ctx, 0.0)

        assert result is not None
        assert result.reason == "take_profit_1"

    def test_context_before_max_hold(self):
        """Contexto inválido + max hold superado → reason=context_invalidation (#5 vs #6)."""
        config = ExitConfig(
            exit_on_context_invalidation=True,
            max_hold_seconds=3_600,
        )
        manager = make_manager()
        pos = make_position(exit_config=config)
        ctx = make_context(long_allowed=False)  # contexto inválido

        # Ambas condiciones activas: context (#5) se evalúa antes que max_hold (#6)
        result = manager.check_exit(pos, 100_200.0, ctx, 3_601_000.0)

        assert result is not None
        assert result.reason == "context_invalidation"


# ── 6. Flujos Completos ───────────────────────────────────────────────────────

class TestFullFlow:
    """Tests de ciclo de vida completo de una posición."""

    def test_full_flow_partial_then_trailing(self):
        """TP1 parcial → trailing activado → trailing SL hit → cierre total."""
        config = ExitConfig(
            trailing_enabled=True,
            trailing_type="percentage",
            trailing_activation_rr=1.0,
            trailing_pct=0.3,
            tp1_close_pct=50.0,
        )
        manager = make_manager()
        pos = make_position(
            entry=100_000.0,
            sl=99_500.0,
            tp1=101_000.0,
            tp2=103_000.0,
            exit_config=config,
        )
        ctx = make_context()

        # ── Paso 1: precio alcanza TP1 ─────────────────────────────────────────
        sig1 = manager.check_exit(pos, 101_000.0, ctx, 0.0)

        assert sig1 is not None
        assert sig1.reason == "take_profit_1"
        assert sig1.close_pct == 50.0

        # ── Simular _process_exit de engine.py (partial close) ─────────────────
        pos.tp1_hit = True
        pos.remaining_pct = 50.0

        # ── Paso 2: precio subió más; simular watermark alto ───────────────────
        pos.highest_price = 101_600.0

        # ── Paso 3: precio baja; trailing SL debe golpear ─────────────────────
        # mecanismo #1: current_sl=99_500 < 101_000 → no fijo
        # _update_trailing: watermark queda 101_600 (101_000 < 101_600)
        # _trail_percentage: new_sl = 101_600*(1-0.003) = 101_116.8 > 99_500 → sube
        # mecanismo #4 re-check: 101_000 < 101_116.8 → trailing_stop
        sig2 = manager.check_exit(pos, 101_000.0, ctx, 0.0)

        assert sig2 is not None
        assert sig2.reason == "trailing_stop"
        assert sig2.close_pct == 100.0
        # remaining_pct sigue en 50 aquí — engine.py lo reduce al procesar sig2
        assert pos.remaining_pct == 50.0

    def test_full_flow_sl_hit_immediately(self):
        """Precio cae por debajo del SL en el primer check → cierre total inmediato."""
        manager = make_manager()
        pos = make_position(
            entry=100_000.0,
            sl=99_400.0,
            tp1=101_000.0,
            tp2=102_000.0,
        )
        ctx = make_context()

        # 99_350 < SL 99_400 → stop_loss inmediato
        result = manager.check_exit(pos, 99_350.0, ctx, 0.0)

        assert result is not None
        assert result.reason == "stop_loss"
        assert result.close_pct == 100.0
        assert result.exit_price == 99_400.0  # precio del SL, no del tick
        assert result.pnl_pct < 0  # pérdida
