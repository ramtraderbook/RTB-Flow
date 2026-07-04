from types import SimpleNamespace
from unittest.mock import Mock
from unittest.mock import PropertyMock, patch

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.models import Signal, SignalType
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy, YAMLSignalStrategyConfig


def _build_strategy() -> YAMLSignalStrategy:
    cfg = BacktestConfig(strategy_file="", initial_capital=1_000.0, leverage=5)
    return YAMLSignalStrategy(
        YAMLSignalStrategyConfig(
            strategies_dir="backend/signals/strategies",
            registry=RegistryAdapter(),
            backtest_config=cfg,
            execution_mode="nautilus_trade_fill",
        )
    )


def test_nautilus_trade_fill_submits_market_order_with_correlation():
    strat = _build_strategy()
    strat._instrument_id = "BTCUSDT-PERP.BINANCE"
    strat.submit_order = Mock()
    order = SimpleNamespace(client_order_id="CID-ENTRY")
    factory = Mock()
    factory.market.return_value = order

    sig = Signal(
        type=SignalType.LONG,
        strategy_name="s",
        timestamp=0,
        price=50_000.0,
        position_size_pct=10.0,
    )
    with patch.object(YAMLSignalStrategy, "order_factory", new_callable=PropertyMock) as of:
        of.return_value = factory
        strat._submit_native_entry(sig, price=50_000.0, now_ms=1000)

    assert strat.submit_order.called
    assert "CID-ENTRY" in strat._native_submitted_client_ids


def test_execution_mode_defaults_to_nautilus_trade_fill():
    # JD cleanup (stale test): the canonical default execution_mode has been
    # "nautilus_trade_fill" (fills from the SimulatedExchange, fidelity to
    # paper/real) for a long time — this predates the ADR-0008 native-bracket
    # default flip. "compat_fixed_slippage" is the baseline/debug mode, opt-in
    # only. This test was asserting the OLD stale default; the assertion is
    # updated to match the actual current default in BacktestConfig.
    cfg = BacktestConfig(strategy_file="")
    assert cfg.execution_mode == "nautilus_trade_fill"
