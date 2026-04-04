"""Tests unitarios e de integración para PositionManager.

Cubre:
  - AccountState: drawdown_pct, update_peak, from_capital
  - PositionConfig: defaults y valores custom
  - PositionManager: can_open_position, calculate_size, set_position,
    clear_position, sync_equity, reset_daily, get_status
  - Integración con SignalEngine: set_position_manager, position_open property,
    position_strategy property, backward-compat
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional
from unittest.mock import MagicMock

import pytest

from backend.execution.position_manager import (
    AccountState,
    PositionConfig,
    PositionManager,
)
from backend.signals.exit_manager import OpenPosition
from backend.signals.models import ExitConfig, Signal, SignalType


# ── Helpers ───────────────────────────────────────────────────────────────────

def make_account(equity: float = 10_000.0) -> AccountState:
    return AccountState.from_capital(equity)


def make_config(**kwargs) -> PositionConfig:
    defaults = {
        "base_pct": 1.0,
        "per_extra_optional": 0.25,
        "max_pct": 5.0,
        "leverage": 1,
        "max_daily_loss_pct": 5.0,
        "max_drawdown_pct": 15.0,
    }
    defaults.update(kwargs)
    return PositionConfig(**defaults)


def make_pm(equity: float = 10_000.0, **config_kwargs) -> PositionManager:
    return PositionManager(
        account=make_account(equity),
        config=make_config(**config_kwargs),
    )


def make_signal(
    direction: str = "LONG",
    size_pct: float = 1.5,
    sizing_mode: str = "convergence",
    fixed_usd: Optional[float] = None,
    convergence_score: int = 2,
) -> Signal:
    """Crea un Signal mínimo para testing."""
    return Signal(
        type=SignalType.LONG if direction == "LONG" else SignalType.SHORT,
        strategy_name="test_strategy",
        timestamp=0.0,
        price=100_000.0,
        convergence_score=convergence_score,
        market_mode="TRENDING_BULLISH",
        position_size_pct=size_pct,
        sizing_mode=sizing_mode,
        fixed_usd_amount=fixed_usd,
    )


def make_open_position(
    direction: str = "LONG",
    entry: float = 100_000.0,
    sl: float = 99_500.0,
    tp1: float = 101_000.0,
    size_pct: float = 1.5,
) -> OpenPosition:
    pos = OpenPosition(
        strategy_name="test_strategy",
        direction=direction,
        entry_price=entry,
        entry_time_ms=0.0,
        initial_sl=sl,
        current_sl=sl,
        tp1_price=tp1,
        tp2_price=None,
        position_size_pct=size_pct,
    )
    pos.highest_price = entry
    pos.lowest_price = entry
    return pos


# ── AccountState Tests ────────────────────────────────────────────────────────

class TestAccountState:

    def test_from_capital_initial_values(self):
        acc = AccountState.from_capital(10_000.0)
        assert acc.equity == 10_000.0
        assert acc.balance == 10_000.0
        assert acc.peak_equity == 10_000.0
        assert acc.unrealized_pnl == 0.0
        assert acc.daily_pnl == 0.0

    def test_drawdown_pct_zero_at_peak(self):
        acc = AccountState.from_capital(10_000.0)
        assert acc.drawdown_pct == 0.0

    def test_drawdown_pct_after_loss(self):
        acc = AccountState.from_capital(10_000.0)
        acc.equity = 9_000.0  # -10%
        # drawdown = (9000 - 10000) / 10000 * 100 = -10%
        assert abs(acc.drawdown_pct - (-10.0)) < 0.01

    def test_update_peak_updates_when_higher(self):
        acc = AccountState.from_capital(10_000.0)
        acc.equity = 11_000.0
        acc.update_peak()
        assert acc.peak_equity == 11_000.0

    def test_update_peak_no_change_when_lower(self):
        acc = AccountState.from_capital(10_000.0)
        acc.equity = 9_000.0
        acc.update_peak()
        assert acc.peak_equity == 10_000.0  # no bajó


# ── PositionConfig Tests ──────────────────────────────────────────────────────

class TestPositionConfig:

    def test_default_values(self):
        cfg = PositionConfig()
        assert cfg.base_pct == 1.0
        assert cfg.max_pct == 2.5
        assert cfg.max_positions == 1
        assert cfg.leverage == 1
        assert not cfg.allow_pyramiding

    def test_custom_values(self):
        cfg = PositionConfig(base_pct=2.0, max_pct=10.0, leverage=5)
        assert cfg.base_pct == 2.0
        assert cfg.max_pct == 10.0
        assert cfg.leverage == 5


# ── PositionManager Tests ─────────────────────────────────────────────────────

class TestPositionManagerCanOpen:

    def test_can_open_no_position(self):
        pm = make_pm()
        signal = make_signal()
        ok, reason = pm.can_open_position(signal)
        assert ok is True
        assert reason == ""

    def test_cannot_open_if_position_already_open(self):
        pm = make_pm()
        pm.set_position(make_open_position())
        signal = make_signal()
        ok, reason = pm.can_open_position(signal)
        assert ok is False
        assert "ya_hay_posicion_abierta" in reason

    def test_cannot_open_daily_loss_limit(self):
        pm = make_pm(max_daily_loss_pct=5.0)
        # Simular pérdida diaria del 6% del initial equity (10_000)
        pm.account.daily_pnl = -600.0  # -6% de 10_000
        signal = make_signal()
        ok, reason = pm.can_open_position(signal)
        assert ok is False
        assert "limite_diario" in reason

    def test_can_open_daily_loss_not_exceeded(self):
        pm = make_pm(max_daily_loss_pct=5.0)
        pm.account.daily_pnl = -400.0  # -4% (bajo el límite del 5%)
        signal = make_signal()
        ok, reason = pm.can_open_position(signal)
        assert ok is True

    def test_cannot_open_max_drawdown_exceeded(self):
        pm = make_pm(equity=8_000.0, max_drawdown_pct=15.0)
        # Simular drawdown del 20% (equity bajó de 10_000 a 8_000 = -20%)
        pm.account.peak_equity = 10_000.0
        signal = make_signal()
        ok, reason = pm.can_open_position(signal)
        assert ok is False
        assert "max_drawdown" in reason


class TestPositionManagerCalculateSize:

    def test_convergence_mode_uses_signal_pct(self):
        pm = make_pm(equity=10_000.0)
        signal = make_signal(size_pct=2.0, sizing_mode="convergence")
        capital_used, notional, size_pct = pm.calculate_size(signal, 100_000.0, 3)
        # 2.0% de 10_000 = 200
        assert abs(capital_used - 200.0) < 0.01
        assert abs(notional - 200.0) < 0.01  # leverage=1
        assert abs(size_pct - 2.0) < 0.01

    def test_convergence_mode_capped_at_max_pct(self):
        pm = make_pm(equity=10_000.0, max_pct=3.0)
        signal = make_signal(size_pct=10.0)  # pide 10% pero max es 3%
        capital_used, notional, size_pct = pm.calculate_size(signal, 100_000.0, 5)
        assert size_pct <= 3.0 + 0.01  # cappado al max

    def test_fixed_usd_mode_uses_fixed_amount(self):
        pm = make_pm(equity=10_000.0)
        signal = make_signal(sizing_mode="fixed_usd", fixed_usd=500.0, size_pct=-1.0)
        capital_used, notional, size_pct = pm.calculate_size(signal, 100_000.0, 0)
        assert abs(capital_used - 500.0) < 0.01
        assert abs(notional - 500.0) < 0.01

    def test_fixed_usd_capped_at_available_balance(self):
        pm = make_pm(equity=200.0)  # equity muy pequeño
        signal = make_signal(sizing_mode="fixed_usd", fixed_usd=500.0, size_pct=-1.0)
        capital_used, notional, _ = pm.calculate_size(signal, 100_000.0, 0)
        assert capital_used <= 200.0  # no supera el balance

    def test_leverage_multiplies_notional(self):
        pm = make_pm(equity=10_000.0, leverage=5)
        signal = make_signal(size_pct=1.0)
        capital_used, notional, _ = pm.calculate_size(signal, 100_000.0, 0)
        # capital_used = 1% de 10_000 = 100. notional = 100 × 5 = 500
        assert abs(capital_used - 100.0) < 1.0
        assert abs(notional - 500.0) < 1.0

    def test_override_fixed_usd_ignores_signal_mode(self):
        pm = make_pm(equity=10_000.0, fixed_usd_amount=300.0)
        # El signal dice convergence, pero el override fuerza fixed_usd
        signal = make_signal(sizing_mode="convergence", size_pct=2.0)
        capital_used, _, _ = pm.calculate_size(
            signal, 100_000.0, 3, sizing_mode_override="fixed_usd"
        )
        assert abs(capital_used - 300.0) < 0.01

    def test_override_convergence_ignores_fixed_usd_signal(self):
        pm = make_pm(equity=10_000.0)
        # El signal dice fixed_usd, pero el override fuerza convergence
        signal = make_signal(sizing_mode="fixed_usd", fixed_usd=999.0, size_pct=2.0)
        capital_used, _, size_pct = pm.calculate_size(
            signal, 100_000.0, 3, sizing_mode_override="convergence"
        )
        # Con override convergence, usa el position_size_pct del signal = 2%
        assert abs(size_pct - 2.0) < 0.01
        assert abs(capital_used - 200.0) < 0.01  # 2% de 10_000


class TestPositionManagerLifecycle:

    def test_set_position_updates_state(self):
        pm = make_pm()
        pos = make_open_position(size_pct=1.5)
        pm.set_position(pos)
        assert pm.has_position is True
        assert pm.position_open == "LONG"
        assert pm.position_strategy == "test_strategy"

    def test_clear_position_updates_equity(self):
        pm = make_pm(equity=10_000.0)
        pos = make_open_position()
        pm.set_position(pos)

        pm.clear_position(pnl_net=150.0)

        assert pm.has_position is False
        assert pm.position_open is None
        assert abs(pm.account.equity - 10_150.0) < 0.01
        assert abs(pm.account.daily_pnl - 150.0) < 0.01

    def test_clear_position_updates_peak(self):
        pm = make_pm(equity=10_000.0)
        pm.set_position(make_open_position())
        pm.clear_position(pnl_net=500.0)
        # equity = 10_500 → supera el peak inicial (10_000)
        assert pm.account.peak_equity == 10_500.0

    def test_sync_equity(self):
        pm = make_pm(equity=10_000.0)
        pm.sync_equity(11_000.0)
        assert pm.account.equity == 11_000.0
        assert pm.account.peak_equity == 11_000.0

    def test_reset_daily(self):
        pm = make_pm()
        pm.account.daily_pnl = -250.0
        pm.reset_daily()
        assert pm.account.daily_pnl == 0.0

    def test_get_status_no_position(self):
        pm = make_pm(equity=10_000.0)
        status = pm.get_status()
        assert status["position_open"] is None
        assert status["equity"] == 10_000.0

    def test_get_status_with_position(self):
        pm = make_pm()
        pos = make_open_position(direction="SHORT", entry=95_000.0, sl=96_000.0, tp1=93_000.0)
        pm.set_position(pos)
        status = pm.get_status()
        assert status["position_open"] == "SHORT"
        assert status["position_entry"] == 95_000.0
        assert status["position_sl"] == 96_000.0


# ── Integración con SignalEngine ──────────────────────────────────────────────

class TestSignalEnginePositionManagerIntegration:
    """Tests de que SignalEngine delega correctamente al PositionManager."""

    def _make_fake_registry(self) -> Any:
        """Registry mínimo para instanciar SignalEngine."""
        class FakeReg:
            def get(self, mod, key): return None
            def get_module(self, mod): return None
            def get_all(self): return {}

        class FakeBarStats:
            def get_history(self, n=100): return []

        class FakeGeneralMod:
            bar_stats = FakeBarStats()
            def get_indicator(self, key): return None

        reg = FakeReg()
        reg._modules = {"general": FakeGeneralMod()}
        return reg

    def test_engine_has_no_pm_by_default(self):
        from backend.signals.engine import SignalEngine
        reg = self._make_fake_registry()
        engine = SignalEngine(reg)
        assert engine._position_manager is None

    def test_engine_position_open_without_pm(self):
        """Sin PositionManager, position_open lee de _current_position."""
        from backend.signals.engine import SignalEngine
        reg = self._make_fake_registry()
        engine = SignalEngine(reg)
        assert engine.position_open is None

    def test_engine_position_open_delegates_to_pm(self):
        """Con PositionManager inyectado, position_open delega al PM."""
        from backend.signals.engine import SignalEngine
        reg = self._make_fake_registry()
        engine = SignalEngine(reg)
        pm = make_pm()
        pm.set_position(make_open_position(direction="SHORT"))
        engine.set_position_manager(pm)
        assert engine.position_open == "SHORT"

    def test_engine_position_strategy_delegates_to_pm(self):
        from backend.signals.engine import SignalEngine
        reg = self._make_fake_registry()
        engine = SignalEngine(reg)
        pm = make_pm()
        pm.set_position(make_open_position())
        engine.set_position_manager(pm)
        assert engine.position_strategy == "test_strategy"

    def test_set_position_manager_none_pm(self):
        """Sin PM inyectado, getters caen al estado interno."""
        from backend.signals.engine import SignalEngine
        reg = self._make_fake_registry()
        engine = SignalEngine(reg)
        # Sin posición y sin PM
        assert engine.position_open is None
        assert engine.position_strategy is None

    def test_reset_daily_propagates_to_pm(self):
        from backend.signals.engine import SignalEngine
        reg = self._make_fake_registry()
        engine = SignalEngine(reg)
        pm = make_pm()
        pm.account.daily_pnl = -300.0
        engine.set_position_manager(pm)
        engine.reset_daily()
        assert pm.account.daily_pnl == 0.0
