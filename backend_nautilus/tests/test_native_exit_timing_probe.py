"""S3-A1 — Empirical probe: does on_position_closed fire synchronously within
close_all_positions for a BacktestEngine market order?

Design assumption (WS-C, ADR-005) — tested and DISPROVED:
    In BacktestEngine, when a strategy calls ``close_all_positions`` or
    ``submit_order`` for a full-close market order, the design assumed
    ``on_position_closed`` would fire synchronously within the same Python call
    stack BEFORE the call returned.

EMPIRICAL RESULT: ASSUMPTION IS FALSE — ASYNC DISPATCH CONFIRMED.
    NautilusTrader's BacktestEngine uses a queued message bus. When
    ``close_all_positions`` is called from within an event handler (e.g.
    ``on_trade_tick``), the SimulatedExchange queues the fill event.
    ``on_position_closed`` fires ONLY AFTER the current event handler
    (``on_trade_tick``) returns and the engine's dispatch loop processes the
    queued fill — i.e., between the current tick and the next tick.

IMPLICATION FOR IMPLEMENTATION:
    Path A (event-driven deferred clear of ``_current_position`` in
    ``on_position_closed``) is NOT safe in BacktestEngine.  Removing the
    inline ``_current_position = None`` from ``_process_exit_inline`` would
    leave ``_current_position`` non-None until after the current handler
    returns.  If a period boundary triggers ``on_bar`` (and therefore
    ``_check_exit_at_price``) before ``on_position_closed`` fires, the strategy
    would attempt a second exit on an already-submitted-for-close position.

    Path B (live_mode branch) would be architecturally inconsistent with
    CLAUDE.md's "no backtest_mode branches" rule.

DECISION REQUIRED: The orchestrator/user must decide whether to:
    1. Keep current behavior (inline clear — correct for backtest, minor live
       gap that is operationally zero-risk given synchronous BacktestEngine
       fills and same-bar compat behavior).
    2. Accept Path B (live_mode branch) as an exception to CLAUDE.md policy.
    3. Redesign: alternative approaches (entry/exit guard, sequence numbers,
       pending-fill set tracking submitted client_order_ids).

STATUS: sdd-apply BLOCKED at S3-A2. No implementation committed.

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_native_exit_timing_probe.py -v
"""
from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
_NAUTILUS_ROOT = "C:/Users/ramir/Desktop/RTB-Flow-nautilus"
for _p in [_NAUTILUS_ROOT, _PROJECT_ROOT]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import (
    AccountType,
    AggressorSide,
    OmsType,
    OrderSide,
)
from nautilus_trader.model.identifiers import TraderId, TradeId, Venue
from nautilus_trader.model.objects import Money, Price, Quantity
from nautilus_trader.trading.strategy import Strategy, StrategyConfig

from backend_nautilus.data.catalog_helpers import INSTRUMENT_ID, make_instrument


# ── Probe strategies ───────────────────────────────────────────────────────────

class _ProbeCloseAllPositions(Strategy):
    """Minimal strategy: BUY on tick 1, close_all_positions on tick 3.

    Tracks whether on_position_closed fires INSIDE the close_all_positions call
    (synchronous) or AFTER it returns (asynchronous/queued).

    Expected: position_closed_while_inside_close_all = False (ASYNC confirmed).
    """

    def __init__(self) -> None:
        super().__init__(config=StrategyConfig(strategy_id="PROBE-CLOSE-ALL"))
        self._tick_count = 0
        # Flag: True while inside close_all_positions call stack
        self._inside_close_all: bool = False
        # Set by on_position_closed — records whether it was inside close_all_positions
        self.position_closed_while_inside_close_all: bool | None = None
        self.position_closed_after_close_all: bool = False
        self.position_closed_total: int = 0

    def on_start(self) -> None:
        self.subscribe_trade_ticks(INSTRUMENT_ID)

    def on_trade_tick(self, tick: TradeTick) -> None:
        self._tick_count += 1
        if self._tick_count == 1:
            order = self.order_factory.market(
                instrument_id=INSTRUMENT_ID,
                order_side=OrderSide.BUY,
                quantity=Quantity.from_str("0.001"),
            )
            self.submit_order(order)
        elif self._tick_count == 3:
            self._inside_close_all = True
            self.close_all_positions(INSTRUMENT_ID)
            # on_position_closed has NOT fired yet (ASYNC): _inside_close_all is
            # still True here but position_closed_while_inside_close_all was NOT set
            self._inside_close_all = False

    def on_position_closed(self, event) -> None:  # type: ignore[override]
        self.position_closed_total += 1
        # _inside_close_all is False here because close_all_positions has already
        # returned and _inside_close_all was reset — confirms ASYNC dispatch.
        self.position_closed_while_inside_close_all = self._inside_close_all
        if not self._inside_close_all:
            self.position_closed_after_close_all = True


class _ProbeSubmitOrderFullClose(Strategy):
    """Secondary probe via explicit SELL market order.

    Confirms the same ASYNC dispatch property via the submit_order path.
    Expected: position_closed_while_inside_submit = False (ASYNC confirmed).
    """

    def __init__(self) -> None:
        super().__init__(config=StrategyConfig(strategy_id="PROBE-SUBMIT-SELL"))
        self._tick_count = 0
        self._inside_submit_exit: bool = False
        self.position_closed_while_inside_submit: bool | None = None
        self.position_closed_total: int = 0

    def on_start(self) -> None:
        self.subscribe_trade_ticks(INSTRUMENT_ID)

    def on_trade_tick(self, tick: TradeTick) -> None:
        self._tick_count += 1
        if self._tick_count == 1:
            order = self.order_factory.market(
                instrument_id=INSTRUMENT_ID,
                order_side=OrderSide.BUY,
                quantity=Quantity.from_str("0.001"),
            )
            self.submit_order(order)
        elif self._tick_count == 3:
            order = self.order_factory.market(
                instrument_id=INSTRUMENT_ID,
                order_side=OrderSide.SELL,
                quantity=Quantity.from_str("0.001"),
            )
            self._inside_submit_exit = True
            self.submit_order(order)
            self._inside_submit_exit = False

    def on_position_closed(self, event) -> None:  # type: ignore[override]
        self.position_closed_total += 1
        # Fires AFTER submit_order returned — _inside_submit_exit is already False
        self.position_closed_while_inside_submit = self._inside_submit_exit


# ── Engine builder ─────────────────────────────────────────────────────────────

def _build_engine(strategy: Strategy, n_ticks: int = 5) -> BacktestEngine:
    """Minimal BacktestEngine with 5 synthetic BTCUSDT ticks."""
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.00055)
    engine = BacktestEngine(
        config=BacktestEngineConfig(
            trader_id=TraderId("PROBE-001"),
            logging=LoggingConfig(log_level="ERROR"),
        )
    )
    engine.add_venue(
        venue=Venue("BINANCE"),
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        base_currency=USDT,
        starting_balances=[Money(10_000.0, USDT)],
        default_leverage=Decimal("5"),
    )
    engine.add_instrument(instrument)
    engine.add_strategy(strategy)

    ts_base = 1_700_000_000_000_000_000
    ticks = [
        TradeTick(
            instrument_id=INSTRUMENT_ID,
            price=Price.from_str("50000.0"),
            size=Quantity.from_str("1.000"),
            aggressor_side=AggressorSide.BUYER,
            trade_id=TradeId(f"T-{i:04d}"),
            ts_event=ts_base + i * 1_000_000_000,
            ts_init=ts_base + i * 1_000_000_000,
        )
        for i in range(n_ticks)
    ]
    engine.add_data(ticks)
    return engine


# ── Probe tests (S3-A1) — document ASYNC dispatch reality ─────────────────────

class TestNativeExitTimingProbe:
    """Empirical probe: BacktestEngine exit event dispatch order.

    RESULT: on_position_closed is ASYNC (queued), NOT synchronous.
    These tests document the empirical finding and PASS (GREEN).
    They gate S3-B* implementation: Path A is blocked.

    See ADR-0008 for the full decision record.
    """

    def test_close_all_positions_dispatches_on_position_closed_asynchronously(
        self,
    ) -> None:
        """close_all_positions queues the PositionClosed event — does NOT fire inline.

        NautilusTrader's BacktestEngine message bus dequeues events between ticks,
        not within the submitting handler's call stack.  When ``close_all_positions``
        is called from ``on_trade_tick`` (tick 3), ``on_position_closed`` fires
        AFTER tick 3's handler returns, during the engine's inter-tick event drain.

        IMPLICATION: Path A (deferred ``_current_position = None`` in
        ``on_position_closed``) is NOT safe.  The current inline-clear in
        ``_process_exit_inline`` is the correct and safe approach for BacktestEngine.
        """
        probe = _ProbeCloseAllPositions()
        engine = _build_engine(probe)
        engine.run()
        engine.dispose()

        # on_position_closed DID fire — but after close_all_positions returned
        assert probe.position_closed_total == 1, (
            f"Expected 1 PositionClosed event, got {probe.position_closed_total}"
        )
        # KEY FINDING: NOT synchronous — _inside_close_all was False when callback ran
        assert probe.position_closed_while_inside_close_all is False, (
            "Unexpected: on_position_closed fired INSIDE close_all_positions. "
            "NautilusTrader behavior changed — re-evaluate Path A safety."
        )
        assert probe.position_closed_after_close_all is True, (
            "on_position_closed should have fired after close_all_positions returned"
        )

    def test_submit_order_full_close_also_dispatches_asynchronously(self) -> None:
        """submit_order (full SELL) also queues PositionClosed — same ASYNC behavior.

        Confirms the queued-dispatch property is order-path-independent.  Both
        ``close_all_positions`` and explicit ``submit_order`` go through the same
        SimulatedExchange/MessageBus path with the same inter-tick dispatch model.
        """
        probe = _ProbeSubmitOrderFullClose()
        engine = _build_engine(probe)
        engine.run()
        engine.dispose()

        assert probe.position_closed_total == 1, (
            f"Expected 1 PositionClosed event, got {probe.position_closed_total}"
        )
        # KEY FINDING: NOT synchronous
        assert probe.position_closed_while_inside_submit is False, (
            "Unexpected: on_position_closed fired INSIDE submit_order. "
            "NautilusTrader behavior changed — re-evaluate Path A safety."
        )

    def test_path_a_deferred_clear_is_not_safe_in_backtest_engine(self) -> None:
        """Path A (defer _current_position = None to on_position_closed) is NOT safe.

        If we remove the inline clear from ``_process_exit_inline`` and defer it
        to ``on_position_closed``, then after ``close_all_positions`` returns
        ``_current_position`` is still non-None.  The next period boundary that
        triggers ``on_bar`` (which in ``run_replay_loop`` is called synchronously
        from within ``on_trade_tick``) would find a non-None position and attempt
        a duplicate exit on an already-submitted-for-close order.

        This test simulates that scenario: the deferred-clear flag is NOT set by
        the time close_all_positions returns — confirming Path A is unsafe.
        """

        class _PathASimulation(Strategy):
            """Simulates Path A: defers _current_position_sim clear to on_position_closed."""

            def __init__(self) -> None:
                super().__init__(config=StrategyConfig(strategy_id="PROBE-PATH-A"))
                self._tick_count = 0
                self._current_position_sim: object | None = None
                self._pending_position_close: bool = False
                # False if _current_position_sim is STILL non-None after close_all returns
                self.sim_position_cleared_by_on_closed: bool = False

            def on_start(self) -> None:
                self.subscribe_trade_ticks(INSTRUMENT_ID)

            def on_trade_tick(self, tick: TradeTick) -> None:
                self._tick_count += 1
                if self._tick_count == 1:
                    self._current_position_sim = object()
                    order = self.order_factory.market(
                        instrument_id=INSTRUMENT_ID,
                        order_side=OrderSide.BUY,
                        quantity=Quantity.from_str("0.001"),
                    )
                    self.submit_order(order)
                elif self._tick_count == 3 and self._current_position_sim is not None:
                    # Path A: do NOT clear inline, only set pending flag
                    self._pending_position_close = True
                    self.close_all_positions(INSTRUMENT_ID)
                    # Record state immediately after close_all_positions returns:
                    # If Path A were safe, _current_position_sim would be None here.
                    # It is NOT None — confirming ASYNC dispatch.
                    self.sim_position_cleared_by_on_closed = (
                        self._current_position_sim is None
                    )

            def on_position_closed(self, event) -> None:  # type: ignore[override]
                if self._pending_position_close:
                    self._current_position_sim = None
                    self._pending_position_close = False

        probe = _PathASimulation()
        engine = _build_engine(probe)
        engine.run()
        engine.dispose()

        # KEY FINDING: _current_position_sim is NOT cleared when close_all returns
        assert not probe.sim_position_cleared_by_on_closed, (
            "Unexpected: _current_position_sim WAS cleared by close_all_positions. "
            "This would mean on_position_closed fired synchronously — Path A safe. "
            "NautilusTrader behavior changed — re-evaluate implementation path."
        )
        # Confirm on_position_closed DID eventually clear the position (just late)
        assert probe._current_position_sim is None, (
            "on_position_closed never fired — position state not cleared at all"
        )
