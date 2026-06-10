"""Unit tests for ExecutionGate + assert_testnet_safe (SDD-4 / WU 4.5).

All tests run in CI without any network access.
RED phase: written before execution_gate.py exists.
"""
from __future__ import annotations

import sys
import unittest
from unittest.mock import MagicMock, patch


# ---------------------------------------------------------------------------
# Phase 1 / Phase 2 — ExecutionGate unit tests
# ---------------------------------------------------------------------------

class TestExecutionGateDisabled:
    """enabled=False blocks everything."""

    def test_disabled_gate_blocks_entry(self) -> None:
        from backend_nautilus.live.execution_gate import ExecutionGate
        gate = ExecutionGate(
            enabled=False,
            dry_run=True,
            max_position_usdt=500.0,
            max_daily_loss_usdt=50.0,
        )
        result = gate.allow_entry(
            symbol="BTCUSDT-PERP.BINANCE",
            notional_usdt=100.0,
            leverage=5,
            current_equity=500.0,
        )
        assert result is False

    def test_disabled_gate_blocks_exit(self) -> None:
        from backend_nautilus.live.execution_gate import ExecutionGate
        gate = ExecutionGate(
            enabled=False,
            dry_run=True,
            max_position_usdt=500.0,
            max_daily_loss_usdt=50.0,
        )
        result = gate.allow_exit(symbol="BTCUSDT-PERP.BINANCE")
        assert result is False


class TestExecutionGateDryRun:
    """enabled=True, dry_run=True — logs intent but still blocks submission."""

    def test_dry_run_blocks_entry_logs_intent(self, capsys) -> None:
        import logging
        from backend_nautilus.live.execution_gate import ExecutionGate

        gate = ExecutionGate(
            enabled=True,
            dry_run=True,
            max_position_usdt=500.0,
            max_daily_loss_usdt=50.0,
            session_start_equity=500.0,
        )
        with patch("backend_nautilus.live.execution_gate._log") as mock_log:
            result = gate.allow_entry(
                symbol="BTCUSDT-PERP.BINANCE",
                notional_usdt=100.0,
                leverage=5,
                current_equity=500.0,
            )
        assert result is False
        # Verify warning was emitted
        mock_log.warning.assert_called()
        warning_args = mock_log.warning.call_args
        # Check that symbol/dry_run info appears in the log args
        msg = str(warning_args)
        assert "dry_run" in msg.lower() or "BTCUSDT" in msg


class TestExecutionGateEnabledLive:
    """enabled=True, dry_run=False — all caps OK → allows entry."""

    def test_enabled_live_gate_allows_entry(self) -> None:
        from backend_nautilus.live.execution_gate import ExecutionGate
        gate = ExecutionGate(
            enabled=True,
            dry_run=False,
            max_position_usdt=500.0,
            max_daily_loss_usdt=50.0,
            session_start_equity=500.0,
        )
        result = gate.allow_entry(
            symbol="BTCUSDT-PERP.BINANCE",
            notional_usdt=100.0,
            leverage=5,
            current_equity=500.0,
        )
        assert result is True


class TestExecutionGatePositionCap:

    def test_position_cap_blocks_over_notional(self) -> None:
        from backend_nautilus.live.execution_gate import ExecutionGate
        gate = ExecutionGate(
            enabled=True,
            dry_run=False,
            max_position_usdt=500.0,
            max_daily_loss_usdt=50.0,
            session_start_equity=500.0,
        )
        result = gate.allow_entry(
            symbol="BTCUSDT-PERP.BINANCE",
            notional_usdt=600.0,
            leverage=5,
            current_equity=500.0,
        )
        assert result is False


class TestExecutionGateKillSwitch:

    def test_kill_switch_latches_on_daily_loss(self) -> None:
        from backend_nautilus.live.execution_gate import ExecutionGate
        gate = ExecutionGate(
            enabled=True,
            dry_run=False,
            max_position_usdt=500.0,
            max_daily_loss_usdt=50.0,
            session_start_equity=500.0,
        )
        # Loss of 51 USDT should trip kill switch
        result = gate.allow_entry(
            symbol="BTCUSDT-PERP.BINANCE",
            notional_usdt=100.0,
            leverage=5,
            current_equity=449.0,  # 500 - 449 = 51 >= 50
        )
        assert result is False
        assert gate.enabled is False
        assert gate._tripped is True
        # Subsequent calls also blocked
        result2 = gate.allow_entry(
            symbol="BTCUSDT-PERP.BINANCE",
            notional_usdt=100.0,
            leverage=5,
            current_equity=449.0,
        )
        assert result2 is False

    def test_exit_allowed_after_kill_switch(self) -> None:
        from backend_nautilus.live.execution_gate import ExecutionGate
        gate = ExecutionGate(
            enabled=True,
            dry_run=False,
            max_position_usdt=500.0,
            max_daily_loss_usdt=50.0,
            session_start_equity=500.0,
        )
        # Trip the kill switch
        gate.allow_entry(
            symbol="BTCUSDT-PERP.BINANCE",
            notional_usdt=100.0,
            leverage=5,
            current_equity=449.0,
        )
        assert gate._tripped is True
        # Exit must still be allowed to flatten the position
        result = gate.allow_exit(symbol="BTCUSDT-PERP.BINANCE")
        assert result is True


class TestExecutionGateWhitelist:

    def test_symbol_not_in_whitelist_blocks(self) -> None:
        from backend_nautilus.live.execution_gate import ExecutionGate
        gate = ExecutionGate(
            enabled=True,
            dry_run=False,
            max_position_usdt=500.0,
            max_daily_loss_usdt=50.0,
            session_start_equity=500.0,
        )
        result = gate.allow_entry(
            symbol="ETHUSDT-PERP.BINANCE",
            notional_usdt=100.0,
            leverage=5,
            current_equity=500.0,
        )
        assert result is False


class TestExecutionGateLeverage:

    def test_leverage_exceeds_max_blocks(self) -> None:
        from backend_nautilus.live.execution_gate import ExecutionGate
        gate = ExecutionGate(
            enabled=True,
            dry_run=False,
            max_position_usdt=500.0,
            max_daily_loss_usdt=50.0,
            session_start_equity=500.0,
            max_leverage=5,
        )
        result = gate.allow_entry(
            symbol="BTCUSDT-PERP.BINANCE",
            notional_usdt=100.0,
            leverage=10,
            current_equity=500.0,
        )
        assert result is False


class TestAssertTestnetSafe:

    def test_assert_testnet_safe_passes_testnet(self) -> None:
        """Should not raise or exit when environment is TESTNET."""
        # Import the real BinanceEnvironment if available; otherwise use a stub.
        try:
            from nautilus_trader.adapters.binance.common.enums import BinanceEnvironment
            testnet_env = BinanceEnvironment.TESTNET
        except ImportError:
            # Fallback stub for CI environments without full Nautilus install
            from enum import Enum
            class BinanceEnvironment(Enum):
                TESTNET = "testnet"
                LIVE = "live"
            testnet_env = BinanceEnvironment.TESTNET

        from backend_nautilus.live.execution_gate import assert_testnet_safe
        # Must not raise and must not call sys.exit
        try:
            assert_testnet_safe(testnet_env)
        except SystemExit:
            raise AssertionError("assert_testnet_safe should NOT exit on TESTNET")

    def test_assert_testnet_safe_exits_on_live(self) -> None:
        """Should call sys.exit(2) when environment is mainnet/LIVE."""
        try:
            from nautilus_trader.adapters.binance.common.enums import BinanceEnvironment
            live_env = BinanceEnvironment.LIVE
        except ImportError:
            from enum import Enum
            class BinanceEnvironment(Enum):
                TESTNET = "testnet"
                LIVE = "live"
            live_env = BinanceEnvironment.LIVE

        from backend_nautilus.live.execution_gate import assert_testnet_safe

        with patch("sys.exit") as mock_exit:
            assert_testnet_safe(live_env)
        mock_exit.assert_called_once_with(2)

    def test_assert_testnet_safe_exits_on_none_with_clear_message(self) -> None:
        """Should call sys.exit(2) with an explicit import-failure message when
        environment is None (S2 fix — avoid cryptic 'resolved to NONE' message)."""
        from backend_nautilus.live.execution_gate import assert_testnet_safe

        with patch("sys.exit") as mock_exit, \
             patch("backend_nautilus.live.execution_gate._log") as mock_log:
            assert_testnet_safe(None)

        mock_exit.assert_called_once_with(2)
        # Confirm the error message mentions the likely cause explicitly.
        error_call_args = str(mock_log.error.call_args)
        assert "nautilus_trader" in error_call_args or "import" in error_call_args.lower()


# ---------------------------------------------------------------------------
# Phase 3 — Strategy seam integration test (appended per tasks 3.1)
# ---------------------------------------------------------------------------

class TestSeamGateBlocksEntry:
    """ExecutionGate injected into YAMLSignalStrategyConfig blocks submit_order."""

    def test_seam_gate_false_does_not_call_submit_order(self) -> None:
        """When gate.enabled=False, _submit_native_entry must NOT call submit_order."""
        from backend_nautilus.live.execution_gate import ExecutionGate
        from backend_nautilus.signals.yaml_signal_strategy import (
            YAMLSignalStrategy,
            YAMLSignalStrategyConfig,
        )
        from backend_nautilus.registry.adapter import RegistryAdapter
        from backend_nautilus.signals.models import Signal, SignalType
        from backend_nautilus.signals.exit_manager import OpenPosition

        gate = ExecutionGate(
            enabled=False,
            dry_run=True,
            max_position_usdt=500.0,
            max_daily_loss_usdt=50.0,
        )
        strategies_dir = (
            "C:/Users/ramir/Desktop/RTB-Flow-v1.0/backend/signals/strategies"
        )
        cfg = YAMLSignalStrategyConfig(
            strategies_dir=strategies_dir,
            registry=RegistryAdapter(),
            execution_mode="nautilus_trade_fill",
            execution_gate=gate,
        )
        strategy = YAMLSignalStrategy(cfg)

        # Set required attributes that _submit_native_entry needs.
        # order_factory is NOT needed because the gate blocks before order creation.
        strategy._current_position = OpenPosition(
            direction="LONG",
            entry_price=50000.0,
            entry_time_ms=0.0,
            strategy_name="test",
            position_size_pct=1.0,
            initial_sl=49000.0,
            current_sl=49000.0,
            tp1_price=51000.0,
        )
        strategy._native_current_equity = 500.0
        strategy._pending_native_entry = None

        sig = Signal(
            type=SignalType.LONG,
            strategy_name="test_strategy",
            timestamp=0.0,
            price=50000.0,
            convergence_score=3,
            market_mode="TRENDING_BULLISH",
            position_size_pct=1.0,
        )
        result = strategy._submit_native_entry(sig, price=50000.0, now_ms=0.0)

        # Gate blocked: result must be False and position lock must be released
        assert result is False
        assert strategy._current_position is None


# ---------------------------------------------------------------------------
# Phase 3 — Exit seam integration test (appended per verify W2)
# ---------------------------------------------------------------------------

class TestSeamGateBlocksExit:
    """ExecutionGate injected into YAMLSignalStrategyConfig blocks close_all_positions
    and submit_order on the exit path when allow_exit returns False."""

    def test_seam_gate_blocks_exit_does_not_close_positions(self) -> None:
        """When gate.enabled=False, _submit_native_exit must NOT call
        close_all_positions or submit_order."""
        from unittest.mock import MagicMock

        from backend_nautilus.live.execution_gate import ExecutionGate
        from backend_nautilus.signals.yaml_signal_strategy import (
            YAMLSignalStrategy,
            YAMLSignalStrategyConfig,
        )
        from backend_nautilus.registry.adapter import RegistryAdapter
        from backend_nautilus.signals.exit_manager import ExitSignal, OpenPosition

        gate = ExecutionGate(
            enabled=False,
            dry_run=True,
            max_position_usdt=500.0,
            max_daily_loss_usdt=50.0,
        )
        strategies_dir = (
            "C:/Users/ramir/Desktop/RTB-Flow-v1.0/backend/signals/strategies"
        )
        cfg = YAMLSignalStrategyConfig(
            strategies_dir=strategies_dir,
            registry=RegistryAdapter(),
            execution_mode="nautilus_trade_fill",
            execution_gate=gate,
        )
        strategy = YAMLSignalStrategy(cfg)

        # Set up an open position so _submit_native_exit has state to act on.
        strategy._current_position = OpenPosition(
            direction="LONG",
            entry_price=50000.0,
            entry_time_ms=0.0,
            strategy_name="test",
            position_size_pct=1.0,
            initial_sl=49000.0,
            current_sl=49000.0,
            tp1_price=51000.0,
        )

        # Mock the two submission sites that must NOT be called.
        strategy.close_all_positions = MagicMock()
        strategy.submit_order = MagicMock()

        exit_sig = ExitSignal(
            reason="stop_loss",
            exit_price=49000.0,
            close_pct=100.0,
        )
        strategy._submit_native_exit(exit_sig, price=49000.0, now_ms=0.0)

        # Gate blocked: neither submission site may have been called.
        strategy.close_all_positions.assert_not_called()
        strategy.submit_order.assert_not_called()
