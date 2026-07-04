"""TDD: fidelity leak fix — native_bracket_exits default flip (ADR-0008,
BacktestConfig.native_bracket_exits: bool = True, mem #2524) must NOT leak into
the LIVE paper/testnet path.

`YAMLSignalStrategyConfig.backtest_config.native_bracket_exits` now defaults to
True. Before this fix, `YAMLSignalStrategy.__init__` resolved
`self._native_bracket_exits = bool(getattr(_bt_cfg, "native_bracket_exits", False))`
with NO live_mode guard, so a live run (config.live_mode=True) that reuses the
same BacktestConfig-shaped object (as scripts/run_live_nautilus.py does for its
`sim_config`) would inherit native_bracket_exits=True and submit native
STOP_MARKET/LIMIT bracket orders + trailing modify_order calls to the REAL
paper/testnet venue via `_submit_protective_orders` (gated only on
`_native_bracket_exits and self._sim is None` — which is true in live
`nautilus_trade_fill` mode since `_sim` is None there too).

This is a fidelity-ladder violation: native bracket exits are a BACKTEST-only
feature until the owner explicitly validates them against real paper fills.
"""
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.yaml_signal_strategy import (
    YAMLSignalStrategy,
    YAMLSignalStrategyConfig,
)


def _build_strategy(*, live_mode: bool, native_bracket_exits: bool = True) -> YAMLSignalStrategy:
    cfg = BacktestConfig(
        strategy_file="",
        initial_capital=1_000.0,
        leverage=5,
        native_bracket_exits=native_bracket_exits,
    )
    return YAMLSignalStrategy(
        YAMLSignalStrategyConfig(
            strategies_dir="backend/signals/strategies",
            registry=RegistryAdapter(),
            backtest_config=cfg,
            execution_mode="nautilus_trade_fill",
            live_mode=live_mode,
        )
    )


def test_live_mode_never_resolves_native_bracket_exits_true_even_with_config_true() -> None:
    """CRITICAL: live_mode=True must pin _native_bracket_exits to False regardless
    of BacktestConfig.native_bracket_exits (now defaults True post ADR-0008 flip).
    """
    strategy = _build_strategy(live_mode=True, native_bracket_exits=True)
    assert strategy._native_bracket_exits is False, (
        "Live path must stay on legacy bar-close exits until the owner explicitly "
        "validates native brackets against real paper/testnet fills — got "
        f"_native_bracket_exits={strategy._native_bracket_exits} with live_mode=True"
    )


def test_backtest_mode_default_true_unchanged() -> None:
    """Backtest (live_mode=False) must keep the ADR-0008 default-True behavior."""
    strategy = _build_strategy(live_mode=False, native_bracket_exits=True)
    assert strategy._native_bracket_exits is True


def test_backtest_mode_explicit_false_still_honored() -> None:
    """--legacy-bar-exits escape hatch in backtest must still work."""
    strategy = _build_strategy(live_mode=False, native_bracket_exits=False)
    assert strategy._native_bracket_exits is False
