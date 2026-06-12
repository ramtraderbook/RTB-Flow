"""TDD: BacktestConfig execution_mode defaults to nautilus_trade_fill (B1 promotion)."""
import pytest


def test_backtest_config_defaults_to_nautilus_trade_fill():
    """1.2 spec: GIVEN no explicit execution_mode, THEN defaults to nautilus_trade_fill."""
    from backend_nautilus.backtest.config import BacktestConfig

    cfg = BacktestConfig(strategy_file="dummy.yaml")
    assert cfg.execution_mode == "nautilus_trade_fill", (
        f"Expected nautilus_trade_fill as default, got {cfg.execution_mode}"
    )


def test_backtest_config_accepts_compat_fallback_explicitly():
    """Compat mode remains selectable as explicit fallback."""
    from backend_nautilus.backtest.config import BacktestConfig

    cfg = BacktestConfig(
        strategy_file="dummy.yaml", execution_mode="compat_fixed_slippage"
    )
    assert cfg.execution_mode == "compat_fixed_slippage"


def test_backtest_config_accepts_native_explicitly():
    """Native mode selectable explicitly as well."""
    from backend_nautilus.backtest.config import BacktestConfig

    cfg = BacktestConfig(
        strategy_file="dummy.yaml", execution_mode="nautilus_trade_fill"
    )
    assert cfg.execution_mode == "nautilus_trade_fill"
