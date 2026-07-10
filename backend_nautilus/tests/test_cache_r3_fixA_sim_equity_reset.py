"""JD-A-R3-001 (WARNING, confirmed) — the warmup-matched fresh lane's boundary
reset (``_reset_strategy_trade_state_at_boundary``, added for JD-A-003)
cleared the strategy's own trade-state attributes at ``date_from`` but left
``strategy._sim`` (the compat-lane ``TradeSimulator``) untouched.

In compat mode, ``TradeSimulator.capital``/``peak_equity``/
``current_drawdown_pct`` mutate on every fill and survive past ``date_from``
when the warmup window books a trade — while the cache-eval lane's simulator
always starts fresh at ``config.initial_capital``. Since
``TradeSimulator.open_trade`` refuses to open a position when
``self.capital <= 0`` (or the sized notional falls below the minimum), a
capital-shrunk fresh sim can refuse an entry the cache lane still emits —
a false divergence in ``compare_entry_times``.

This test proves the RED->GREEN contract at the ``TradeSimulator`` level
directly: a losing warmup trade drains capital to (near) zero, an entry
signal is emitted right at ``date_from``, and after the boundary reset the
sim must be able to admit it again (byte-identical to a freshly constructed
sim), exactly mirroring the cache lane's cold start.
"""
from __future__ import annotations

from backend_nautilus.backtest.cache_verify import (
    _reset_strategy_trade_state_at_boundary,
)
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.simulator import TradeSimulator


class _FakeStrategyWithSim:
    """Minimal stand-in exposing the trade-state attributes the reset
    touches, plus a real ``TradeSimulator`` instance under ``_sim``."""

    def __init__(self, sim: TradeSimulator) -> None:
        self._current_position = None
        self._pending_native_exit = None
        self._pending_native_entry = None
        self._native_open_trade = None
        self._daily_count: dict = {}
        self._last_day: int = -1
        self._last_signal_time: dict = {}
        self._sim = sim


def _make_config(**overrides) -> BacktestConfig:
    defaults = dict(
        strategy_file="dummy.yaml",
        initial_capital=500.0,
        execution_mode="compat_fixed_slippage",
    )
    defaults.update(overrides)
    return BacktestConfig(**defaults)


class TestSimEquityStateResetAtBoundary:
    def test_capital_restored_to_initial_after_warmup_drawdown(self):
        config = _make_config(initial_capital=500.0)
        sim = TradeSimulator(config)

        # Simulate a warmup-window loss draining capital far below initial.
        sim.capital = 5.0
        sim.peak_equity = 500.0
        sim.current_drawdown_pct = -99.0
        sim.trade_counter = 3
        sim.trade_history.append(object())  # sentinel warmup trade record
        sim.equity_curve.append({"equity": 5.0, "peak": 500.0, "drawdown_pct": -99.0})

        strat = _FakeStrategyWithSim(sim)

        _reset_strategy_trade_state_at_boundary(strat, date_from="2026-03-10")

        assert strat._sim.capital == config.initial_capital
        assert strat._sim.peak_equity == config.initial_capital
        assert strat._sim.current_drawdown_pct == 0.0
        assert strat._sim.trade_counter == 0
        assert strat._sim.trade_history == []
        assert strat._sim.equity_curve == []

    def test_shrunk_capital_would_refuse_entry_but_reset_admits_it(self):
        """The behavioral regression this fix closes: a capital-shrunk sim
        refuses to open a position (``self.capital <= 0`` guard inside
        ``TradeSimulator._open_position``, reached via the public
        ``on_signal`` entrypoint), while a freshly-reset sim (matching the
        cache lane's cold start) admits the SAME signal.

        JD-R4 FIX 5 (strengthened, was capital<=0 proxy only): drives the
        REAL admit/refuse decision through ``TradeSimulator.on_signal`` (the
        actual entry-signal entrypoint the strategy calls) instead of only
        asserting the ``capital <= 0`` value as a proxy for "would refuse" —
        proves the simulator itself, not just its state, behaves as
        expected on both sides of the reset."""
        from backend_nautilus.signals.models import Signal, SignalType

        config = _make_config(initial_capital=500.0, leverage=5)
        sim = TradeSimulator(config)
        sim.capital = 0.0  # warmup trade wiped out capital
        strat = _FakeStrategyWithSim(sim)

        signal = Signal(
            type=SignalType.LONG,
            strategy_name="test_strategy",
            timestamp=1_000.0,
            price=50_000.0,
            position_size_pct=100.0,
            sizing_mode="convergence",
        )

        assert strat._sim.capital <= 0  # pre-reset: entry would be refused
        pre_reset_trade = strat._sim.on_signal(signal, 50_000.0, 1_000.0)
        assert pre_reset_trade is None, (
            "a capital-wiped sim must REFUSE the entry (real on_signal call, "
            "not a proxy assertion on .capital)"
        )

        _reset_strategy_trade_state_at_boundary(strat, date_from="2026-03-10")

        assert strat._sim.capital == config.initial_capital
        assert strat._sim.capital > 0  # post-reset: entry admission restored

        post_reset_trade = strat._sim.on_signal(signal, 50_000.0, 2_000.0)
        assert post_reset_trade is not None, (
            "the SAME signal must be ADMITTED after the reset restores "
            "capital to config.initial_capital — real on_signal call"
        )
        assert post_reset_trade.direction == "LONG"

    def test_no_sim_attribute_is_a_noop_for_the_sim_reset(self):
        """Native-lane strategies (``_sim is None``) must not error."""

        class _FakeNativeStrategy:
            def __init__(self) -> None:
                self._current_position = None
                self._pending_native_exit = None
                self._pending_native_entry = None
                self._native_open_trade = None
                self._daily_count: dict = {}
                self._last_day: int = -1
                self._last_signal_time: dict = {}
                self._sim = None

        strat = _FakeNativeStrategy()
        _reset_strategy_trade_state_at_boundary(strat, date_from="2026-03-10")
        assert strat._sim is None
