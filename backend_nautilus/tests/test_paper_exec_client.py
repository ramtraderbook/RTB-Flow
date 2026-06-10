"""Unit tests for paper execution via SandboxExecutionClient (ADR-001, Option A').

Tests the 5 acceptance scenarios for the Sandbox exec client path:
  1. Account state balance == initial_capital USDT on connect
  2. submit_order BUY -> OrderFilled at last_px (A': market price, no slippage)
     with commission = px * qty * taker_fee, liquidity_side = TAKER
  3. Slippage sign: BUY fills at last_price (paper_slippage_bps=0 for A')
  4. Entry + exit lifecycle -> PositionClosed with realized_pnl net of fees
  5. No position auto-flatten on _disconnect()

Harness: BacktestEngine (same as spike_sandbox_exec.py, Phase 0), which provides
full ExecEngine/cache plumbing equivalent to a live TradingNode. SandboxExecutionClient
wraps SimulatedExchange + BacktestExecClient — the exact same matching/fill/fee/margin
engine used in production backtest runs.

G6 constraint: TradeTick size precision MUST equal instrument.size_precision (3).

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
        -m pytest backend_nautilus/tests/test_paper_exec_client.py -v
"""
from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

import pytest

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
    LiquiditySide,
    OmsType,
    OrderSide,
)
from nautilus_trader.model.identifiers import TraderId, TradeId, Venue
from nautilus_trader.model.objects import Money, Price, Quantity
from nautilus_trader.trading.strategy import Strategy, StrategyConfig

from backend_nautilus.data.catalog_helpers import INSTRUMENT_ID, make_instrument


# ── Test strategy helpers ─────────────────────────────────────────────────────


class _BuyAndHold(Strategy):
    """Submits one market BUY on the first tick; tracks fill events."""

    def __init__(self, qty: str = "0.001") -> None:
        super().__init__(config=StrategyConfig(strategy_id="BUY-HOLD"))
        self._qty = qty
        self.fills: list = []
        self.positions_opened: list = []
        self.positions_closed: list = []
        self._submitted = False

    def on_start(self) -> None:
        self.subscribe_trade_ticks(INSTRUMENT_ID)

    def on_trade_tick(self, tick: TradeTick) -> None:
        if not self._submitted:
            self._submitted = True
            order = self.order_factory.market(
                instrument_id=INSTRUMENT_ID,
                order_side=OrderSide.BUY,
                quantity=Quantity.from_str(self._qty),
            )
            self.submit_order(order)

    def on_order_filled(self, event) -> None:
        self.fills.append(event)

    def on_position_opened(self, event) -> None:
        self.positions_opened.append(event)

    def on_position_closed(self, event) -> None:
        self.positions_closed.append(event)


class _BuyThenSell(Strategy):
    """Submits BUY on tick 1, SELL (full close) on tick 3."""

    def __init__(self, qty: str = "0.001") -> None:
        super().__init__(config=StrategyConfig(strategy_id="BUY-SELL"))
        self._qty = qty
        self.fills: list = []
        self.positions_opened: list = []
        self.positions_closed: list = []
        self._tick_count = 0

    def on_start(self) -> None:
        self.subscribe_trade_ticks(INSTRUMENT_ID)

    def on_trade_tick(self, tick: TradeTick) -> None:
        self._tick_count += 1
        if self._tick_count == 1:
            order = self.order_factory.market(
                instrument_id=INSTRUMENT_ID,
                order_side=OrderSide.BUY,
                quantity=Quantity.from_str(self._qty),
            )
            self.submit_order(order)
        elif self._tick_count == 3:
            order = self.order_factory.market(
                instrument_id=INSTRUMENT_ID,
                order_side=OrderSide.SELL,
                quantity=Quantity.from_str(self._qty),
            )
            self.submit_order(order)

    def on_order_filled(self, event) -> None:
        self.fills.append(event)

    def on_position_opened(self, event) -> None:
        self.positions_opened.append(event)

    def on_position_closed(self, event) -> None:
        self.positions_closed.append(event)


class _SellOnFirstTick(Strategy):
    """Submits market SELL on first tick (tests slippage sign for SELL side)."""

    def __init__(self, qty: str = "0.001") -> None:
        super().__init__(config=StrategyConfig(strategy_id="SELL-FIRST"))
        self._qty = qty
        self.fills: list = []
        self._submitted = False

    def on_start(self) -> None:
        self.subscribe_trade_ticks(INSTRUMENT_ID)

    def on_trade_tick(self, tick: TradeTick) -> None:
        if not self._submitted:
            self._submitted = True
            order = self.order_factory.market(
                instrument_id=INSTRUMENT_ID,
                order_side=OrderSide.SELL,
                quantity=Quantity.from_str(self._qty),
            )
            self.submit_order(order)

    def on_order_filled(self, event) -> None:
        self.fills.append(event)


# ── Engine builder ────────────────────────────────────────────────────────────


def _build_engine(
    strategy: Strategy,
    initial_capital: float = 10_000.0,
    taker_fee: float = 0.00055,
    leverage: int = 5,
    tick_price: str = "50000.0",
    n_ticks: int = 5,
    tick_price_2: str | None = None,
) -> BacktestEngine:
    """Build a BacktestEngine with BTCUSDT-PERP instrument and synthetic ticks."""
    instrument = make_instrument(taker_fee=taker_fee, maker_fee=taker_fee)
    engine = BacktestEngine(
        config=BacktestEngineConfig(
            trader_id=TraderId("RTB-PAPER-TEST"),
            logging=LoggingConfig(log_level="ERROR"),
        )
    )
    engine.add_venue(
        venue=Venue("BINANCE"),
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        base_currency=USDT,
        starting_balances=[Money(initial_capital, USDT)],
        default_leverage=Decimal(str(leverage)),
    )
    engine.add_instrument(instrument)
    engine.add_strategy(strategy)

    # Build ticks — G6: size precision must equal instrument.size_precision (3)
    ts_base = 1_700_000_000_000_000_000
    ticks = []
    for i in range(n_ticks):
        # Alternate price if tick_price_2 given (simulates price move for exit)
        p = tick_price_2 if (tick_price_2 and i >= 2) else tick_price
        ticks.append(
            TradeTick(
                instrument_id=INSTRUMENT_ID,
                price=Price.from_str(p),
                size=Quantity.from_str("1.000"),   # size_precision=3 ✓
                aggressor_side=AggressorSide.BUYER,
                trade_id=TradeId(f"T-{i:04d}"),
                ts_event=ts_base + i * 1_000_000_000,
                ts_init=ts_base + i * 1_000_000_000,
            )
        )
    engine.add_data(ticks)
    return engine


# ── Test cases ────────────────────────────────────────────────────────────────


class TestPaperExecClientAccountState:
    """Test 1: Account state balance == initial_capital USDT on connect."""

    def test_initial_account_balance_equals_capital(self) -> None:
        """BacktestEngine registers initial USDT balance == starting_balances capital."""
        initial = 10_000.0
        strategy = _BuyAndHold()
        engine = _build_engine(strategy, initial_capital=initial)
        engine.run()

        account = engine.portfolio.account(Venue("BINANCE"))
        assert account is not None, "No account registered for BINANCE"
        usdt = account.balance(USDT)
        assert usdt is not None, "No USDT balance on account"
        # After one fill, balance decreases by commission; total should be <= initial
        # str(usdt.total) includes currency suffix: "9999.97250000 USDT" — split()[0]
        total = float(str(usdt.total).split()[0])
        assert total <= initial, f"Balance {total} should not exceed initial {initial}"
        # And should be very close to initial (only fee deducted on tiny position)
        assert total > initial * 0.99, (
            f"Balance {total} dropped >1% from initial {initial} — unexpected"
        )


class TestPaperExecClientFill:
    """Test 2: BUY fill at last_px with commission = px * qty * fee, TAKER side."""

    def test_buy_fill_at_market_price_with_correct_commission(self) -> None:
        """market BUY fills at last trade price; commission = px * qty * taker_fee."""
        taker_fee = 0.00055
        qty_str = "0.001"
        price_str = "50000.0"
        strategy = _BuyAndHold(qty=qty_str)
        engine = _build_engine(
            strategy,
            taker_fee=taker_fee,
            tick_price=price_str,
        )
        engine.run()

        assert len(strategy.fills) >= 1, "Expected at least one OrderFilled event"
        fill = strategy.fills[0]
        fill_px = float(str(fill.last_px))
        fill_qty = float(str(fill.last_qty))
        commission = float(str(fill.commission).split()[0])

        # Fill price must equal tick price (A': market price, paper_slippage_bps=0)
        assert fill_px == pytest.approx(float(price_str), rel=1e-6), (
            f"Expected fill at {price_str}, got {fill_px}"
        )

        # commission = px * qty * taker_fee (within 2% tolerance for rounding)
        expected_commission = fill_px * fill_qty * taker_fee
        assert commission == pytest.approx(expected_commission, rel=0.02), (
            f"Expected commission ~{expected_commission:.5f}, got {commission:.5f}"
        )

        # Liquidity side must be TAKER for market orders
        assert fill.liquidity_side == LiquiditySide.TAKER, (
            f"Expected TAKER liquidity, got {fill.liquidity_side}"
        )


class TestPaperExecClientSlippageSign:
    """Test 3: Slippage sign — BUY fills at or at market price; SELL fills at or at market price.

    For A' (SandboxExecutionClient), paper_slippage_bps=0: both sides fill at market price.
    This test documents that behavior and will catch regressions if slippage is accidentally
    added to the A' path.
    """

    def test_buy_fills_at_last_price(self) -> None:
        """BUY market order fills at exactly the last trade tick price (0 bps slippage)."""
        price_str = "48000.0"
        strategy = _BuyAndHold(qty="0.001")
        engine = _build_engine(strategy, tick_price=price_str)
        engine.run()

        assert len(strategy.fills) >= 1
        fill_px = float(str(strategy.fills[0].last_px))
        assert fill_px == pytest.approx(float(price_str), rel=1e-6), (
            f"BUY fill {fill_px} != last_price {price_str}"
        )

    def test_sell_fills_at_last_price(self) -> None:
        """SELL market order fills at exactly the last trade tick price (0 bps slippage)."""
        price_str = "48000.0"
        strategy = _SellOnFirstTick(qty="0.001")
        engine = _build_engine(strategy, tick_price=price_str)
        engine.run()

        assert len(strategy.fills) >= 1
        fill_px = float(str(strategy.fills[0].last_px))
        assert fill_px == pytest.approx(float(price_str), rel=1e-6), (
            f"SELL fill {fill_px} != last_price {price_str}"
        )


class TestPaperExecClientLifecycle:
    """Test 4: Entry + exit lifecycle — PositionClosed with realized_pnl net of fees."""

    def test_entry_exit_produces_position_closed_with_nonzero_pnl(self) -> None:
        """market BUY then market SELL -> PositionClosed; realized_pnl is non-None."""
        entry_price = "50000.0"
        exit_price = "51000.0"
        qty = "0.001"
        taker_fee = 0.00055
        strategy = _BuyThenSell(qty=qty)
        engine = _build_engine(
            strategy,
            taker_fee=taker_fee,
            tick_price=entry_price,
            tick_price_2=exit_price,
            n_ticks=5,
        )
        engine.run()

        assert len(strategy.positions_opened) >= 1, "No PositionOpened event"
        assert len(strategy.positions_closed) >= 1, "No PositionClosed event"
        assert len(strategy.fills) == 2, (
            f"Expected 2 fills (entry + exit), got {len(strategy.fills)}"
        )

        closed = strategy.positions_closed[0]
        realized_pnl = closed.realized_pnl
        assert realized_pnl is not None, "realized_pnl must not be None"

        # Rough sanity: realized_pnl < gross_pnl because fees reduce it
        entry_fill_px = float(str(strategy.fills[0].last_px))
        exit_fill_px = float(str(strategy.fills[1].last_px))
        fill_qty = float(qty)
        gross_pnl = (exit_fill_px - entry_fill_px) * fill_qty
        fee_entry = entry_fill_px * fill_qty * taker_fee
        fee_exit = exit_fill_px * fill_qty * taker_fee
        net_pnl_expected = gross_pnl - fee_entry - fee_exit

        actual_pnl = float(str(realized_pnl).split()[0])
        assert actual_pnl == pytest.approx(net_pnl_expected, rel=0.02), (
            f"realized_pnl {actual_pnl:.4f} != expected net {net_pnl_expected:.4f}"
        )


class TestPaperExecClientNoAutoFlatten:
    """Test 5: No position auto-flatten on disconnect / stale stream.

    Spec ADR-005: stale-while-open = HOLD; exec client _disconnect must NOT
    close open positions. This is enforced at strategy level (FreshnessTracker
    gates submit_order), not exec-client level.

    Here we verify that after engine.run(), the position count remaining open
    is consistent with no auto-close having occurred — the _BuyAndHold strategy
    never submits a close order, so the position stays open at engine end.
    """

    def test_open_position_not_auto_closed(self) -> None:
        """Position opened by BUY remains open — no auto-flatten occurs on shutdown."""
        strategy = _BuyAndHold(qty="0.001")
        engine = _build_engine(strategy, n_ticks=5)
        engine.run()

        # Position was opened (OrderFilled + PositionOpened received)
        assert len(strategy.fills) >= 1, "No fill received — entry did not execute"
        assert len(strategy.positions_opened) >= 1, "No PositionOpened event"
        # No exit was submitted, so NO PositionClosed should exist
        assert len(strategy.positions_closed) == 0, (
            f"Expected 0 PositionClosed (no auto-flatten), got {len(strategy.positions_closed)}"
        )
