"""FOK/IOC intrabar limit entries (S5) proven through a real BacktestEngine.

Synthetic quotes and trades only; no repository data, cache or raw L2 files are
read. Quote sizes are enlarged by the production feed helper only for runs that
use limit_fok/limit_ioc; the partial-fill cases build their own small quotes.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.strategy_loader import load_strategies
from backend_nautilus.tests.test_intrabar_evaluation import (
    _BASE_MS,
    _cli_net_position,
    _cli_stop_orders,
    _cli_tagged_orders,
    _run_cli_batch_engine,
    _write_yaml,
)

FEES_PCT = 0.055
TAKER_FEE = FEES_PCT / 100.0


def _run_tif_engine(
    tmp_path: Path,
    name: str,
    *,
    entry_order: str,
    direction: str,
    specs,
    max_slippage_bps: float = 10,
    mode: str = "interval",
    latency_ms: float = 0.0,
    cooldown_seconds: int = 3600,
    max_daily_trades: int = 10,
    extras: dict | None = None,
    **kwargs,
):
    extra = {
        "cooldown_seconds": cooldown_seconds,
        "max_daily_trades": max_daily_trades,
        "execution": {
            "entry_order": entry_order,
            "max_slippage_bps": max_slippage_bps,
        },
    }
    if extras:
        extra.update(extras)
    return _run_cli_batch_engine(
        tmp_path, name, mode=mode, direction=direction, specs=specs,
        latency_ms=latency_ms, extras=extra, **kwargs,
    )


def _entry_orders(engine):
    return _cli_tagged_orders(engine, "RTB-LEG:entry")


def _fill_events(order):
    from nautilus_trader.model.events import OrderFilled

    return [event for event in order.events if isinstance(event, OrderFilled)]


def _all_tagged_orders(engine, tag: str):
    return _cli_tagged_orders(engine, tag)


# ─────────────────────────────────────────────────────────────────────────────
# Price protection: never worse than the declared worst, rounding and latency
# ─────────────────────────────────────────────────────────────────────────────


class TestLimitTifPriceProtection:
    @pytest.mark.parametrize("entry_order", ["limit_fok", "limit_ioc"])
    @pytest.mark.parametrize("direction", ["LONG", "SHORT"])
    @pytest.mark.parametrize("latency_ms", [0.0, 50.0, 250.0])
    def test_fill_never_worse_than_worst_price_with_latency(
        self, tmp_path, entry_order, direction, latency_ms,
    ):
        if direction == "LONG":
            specs = [
                (0, 50000.0, "BUYER"),
                (1_000, 50000.0, "BUYER"),
                (2_000, 50040.0, "BUYER"),
                (2_300, 50045.0, "BUYER"),
                (2_600, 50048.0, "BUYER"),
                (3_000, 50049.0, "BUYER"),
            ]
            worst = 50000.0 * 1.001  # 10 bps adverse (up) for a LONG buy
            expected_limit = 50050.0
        else:
            specs = [
                (0, 50000.0, "SELLER"),
                (1_000, 50000.0, "SELLER"),
                (2_000, 49960.0, "SELLER"),
                (2_300, 49955.0, "SELLER"),
                (2_600, 49952.0, "SELLER"),
                (3_000, 49951.0, "SELLER"),
            ]
            worst = 50000.0 * 0.999  # 10 bps adverse (down) for a SHORT sell
            expected_limit = 49950.0

        engine, strat, _instrument = _run_tif_engine(
            tmp_path, f"price_{entry_order}_{direction}_{int(latency_ms)}",
            entry_order=entry_order, direction=direction, specs=specs,
            latency_ms=latency_ms,
        )
        try:
            assert len(strat.signals) == 1
            orders = _entry_orders(engine)
            assert len(orders) == 1
            order = orders[0]
            assert float(order.price) == pytest.approx(expected_limit)
            fills = _fill_events(order)
            assert fills, [(o.status.name, float(o.filled_qty)) for o in orders]
            assert float(order.filled_qty) == pytest.approx(float(order.quantity))
            for fill in fills:
                if direction == "LONG":
                    assert float(fill.last_px) <= worst + 1e-9
                else:
                    assert float(fill.last_px) >= worst - 1e-9
                # FOK/IOC limit entries are taker liquidity, not maker.
                assert str(fill.liquidity_side.name) == "TAKER"
                expected_fee = float(fill.last_px) * float(fill.last_qty) * TAKER_FEE
                assert float(fill.commission) == pytest.approx(expected_fee, rel=1e-9)
        finally:
            engine.dispose()

    @pytest.mark.parametrize("entry_order", ["limit_fok", "limit_ioc"])
    @pytest.mark.parametrize("direction", ["LONG", "SHORT"])
    def test_tick_rounding_never_worse_than_declared_worst(
        self, tmp_path, entry_order, direction,
    ):
        # 1.25 bps of 50000 = 50006.25 (buy) / 49993.75 (sell); tick 0.1.
        if direction == "LONG":
            worst = 50000.0 * 1.000125
            expected_limit = 50006.2
            specs = [
                (0, 50000.0, "BUYER"),
                (1_000, 50000.0, "BUYER"),
                (2_000, 50006.2, "BUYER"),
                (3_000, 50006.2, "BUYER"),
            ]
        else:
            worst = 50000.0 * 0.999875
            expected_limit = 49993.8
            specs = [
                (0, 50000.0, "SELLER"),
                (1_000, 50000.0, "SELLER"),
                (2_000, 49993.8, "SELLER"),
                (3_000, 49993.8, "SELLER"),
            ]
        engine, strat, _instrument = _run_tif_engine(
            tmp_path, f"round_{entry_order}_{direction}",
            entry_order=entry_order, direction=direction, specs=specs,
            max_slippage_bps=1.25, mode="on_change",
        )
        try:
            orders = _entry_orders(engine)
            assert len(orders) == 1
            order = orders[0]
            assert float(order.price) == pytest.approx(expected_limit)
            fills = _fill_events(order)
            assert fills
            fill_price = float(fills[0].last_px)
            if direction == "LONG":
                assert fill_price <= worst + 1e-9
                assert fill_price <= expected_limit + 1e-9
            else:
                assert fill_price >= worst - 1e-9
                assert fill_price >= expected_limit - 1e-9
        finally:
            engine.dispose()

    @pytest.mark.parametrize("entry_order", ["limit_fok", "limit_ioc"])
    @pytest.mark.parametrize("direction", ["LONG", "SHORT"])
    def test_next_tick_beyond_rounded_worst_is_killed(
        self, tmp_path, entry_order, direction,
    ):
        if direction == "LONG":
            specs = [
                (0, 50000.0, "BUYER"),
                (1_000, 50000.0, "BUYER"),
                (2_000, 50006.3, "BUYER"),  # one tick worse than rounded 50006.2
                (3_000, 50006.3, "BUYER"),
            ]
        else:
            specs = [
                (0, 50000.0, "SELLER"),
                (1_000, 50000.0, "SELLER"),
                (2_000, 49993.7, "SELLER"),  # one tick worse than rounded 49993.8
                (3_000, 49993.7, "SELLER"),
            ]
        engine, strat, _instrument = _run_tif_engine(
            tmp_path, f"round_kill_{entry_order}_{direction}",
            entry_order=entry_order, direction=direction, specs=specs,
            max_slippage_bps=1.25, mode="on_change",
        )
        try:
            orders = _entry_orders(engine)
            assert len(orders) == 1
            assert float(orders[0].filled_qty) == 0.0
            assert orders[0].status.name == "CANCELED"
            assert strat.signals == []
        finally:
            engine.dispose()


# ─────────────────────────────────────────────────────────────────────────────
# Killed entry leaves no state; the strategy can enter on a later event
# ─────────────────────────────────────────────────────────────────────────────


class TestLimitTifKilledEntry:
    @pytest.mark.parametrize("entry_order", ["limit_fok", "limit_ioc"])
    @pytest.mark.parametrize("direction", ["LONG", "SHORT"])
    @pytest.mark.parametrize("latency_ms", [0.0, 50.0, 250.0])
    def test_killed_entry_leaves_no_position_signal_cooldown_or_daily_slot(
        self, tmp_path, entry_order, direction, latency_ms,
    ):
        if direction == "LONG":
            beyond = 50200.0
            specs = [
                (0, 50000.0, "BUYER"),
                (1_000, 50000.0, "BUYER"),
                (2_000, beyond, "BUYER"),
                (3_000, beyond, "BUYER"),
                (4_000, beyond, "BUYER"),
            ]
        else:
            beyond = 49800.0
            specs = [
                (0, 50000.0, "SELLER"),
                (1_000, 50000.0, "SELLER"),
                (2_000, beyond, "SELLER"),
                (3_000, beyond, "SELLER"),
                (4_000, beyond, "SELLER"),
            ]
        engine, strat, instrument = _run_tif_engine(
            tmp_path, f"kill_{entry_order}_{direction}_{int(latency_ms)}",
            entry_order=entry_order, direction=direction, specs=specs,
            mode="on_change", latency_ms=latency_ms,
            cooldown_seconds=60, max_daily_trades=1,
        )
        try:
            orders = _entry_orders(engine)
            assert len(orders) == 1
            assert float(orders[0].filled_qty) == 0.0
            assert orders[0].status.name == "CANCELED"
            assert _fill_events(orders[0]) == []
            assert strat.signals == []
            assert strat._current_position is None
            assert strat._pending_native_entry is None
            assert strat._deferred_native_entry is None
            assert strat._open_native_position_id is None
            assert strat._native_open_trade is None
            assert all(count == 0 for count in strat._daily_count.values())
            assert strat._last_signal_time == {}
            assert strat._pending_entry_refund is None
            assert _cli_net_position(strat, instrument) == pytest.approx(0.0)
            assert _cli_stop_orders(engine) == []
            assert strat.native_trade_history == []
            meta = strat.entry_execution_result_metadata()
            assert meta["entries_killed"] == 1
            assert meta["limit_tif_entry"]["killed"] == 1
        finally:
            engine.dispose()

    @pytest.mark.parametrize("entry_order", ["limit_fok", "limit_ioc"])
    @pytest.mark.parametrize("direction", ["LONG", "SHORT"])
    def test_strategy_enters_again_on_a_later_event_after_kill(
        self, tmp_path, entry_order, direction,
    ):
        if direction == "LONG":
            specs = [
                (0, 50000.0, "BUYER"),
                (1_000, 50000.0, "BUYER"),
                (2_000, 50200.0, "BUYER"),  # kills the 50050 worst price
                (3_000, 50210.0, "BUYER"),  # within 50200 + 10 bps
            ]
        else:
            specs = [
                (0, 50000.0, "SELLER"),
                (1_000, 50000.0, "SELLER"),
                (2_000, 49800.0, "SELLER"),  # kills the 49950 worst price
                (3_000, 49790.0, "SELLER"),  # within 49800 - 10 bps
            ]
        engine, strat, _instrument = _run_tif_engine(
            tmp_path, f"reenter_{entry_order}_{direction}",
            entry_order=entry_order, direction=direction, specs=specs,
            cooldown_seconds=60, max_daily_trades=1,
        )
        try:
            orders = _entry_orders(engine)
            assert len(orders) == 2
            killed, filled = orders
            assert float(killed.filled_qty) == 0.0
            assert killed.status.name == "CANCELED"
            assert float(filled.filled_qty) == pytest.approx(float(filled.quantity))
            assert len(strat.signals) == 1
            # The surviving signal is the later decision (t=2000), not the killed one.
            assert strat.signals[0].timestamp == _BASE_MS + 2_000
            assert strat._daily_count[strat.signals[0].strategy_name] == 1
            assert strat._last_signal_time[strat.signals[0].strategy_name] == _BASE_MS + 2_000
            assert len(strat.native_trade_history) == 1
            assert strat.native_trade_history[0]["status"] == "OPEN"
            assert len(_cli_stop_orders(engine)) == 1
        finally:
            engine.dispose()


# ─────────────────────────────────────────────────────────────────────────────
# FOK never partial; IOC partial uses the filled quantity exactly once
# ─────────────────────────────────────────────────────────────────────────────


def _custom_quote_engine(tmp_path: Path, name: str, *, entry_order: str, direction: str, specs, extras=None):
    from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
    from nautilus_trader.common.actor import Actor
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.data import QuoteTick, TradeTick
    from nautilus_trader.model.enums import AccountType, AggressorSide, OmsType
    from decimal import Decimal

    from nautilus_trader.model.identifiers import TradeId, TraderId, Venue
    from nautilus_trader.model.objects import Money, Quantity

    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.signals.yaml_signal_strategy import (
        YAMLSignalStrategy,
        YAMLSignalStrategyConfig,
    )
    from backend_nautilus.tests._venue_helpers import add_fidelity_venue

    case_dir = tmp_path / name
    case_dir.mkdir(parents=True, exist_ok=True)
    extra = {
        "direction": direction,
        "cooldown_seconds": 3600,
        "max_daily_trades": 10,
        "required_conditions": [{
            "module": "general", "indicator": "entry_ready",
            "operator": "==", "value": True, "description": "entry gate",
        }],
        "stop_loss": {"type": "fixed_pct", "value": 0.5},
        "take_profit": {"type": "rr_ratio", "value": 2.0},
        "take_profit_2": {"type": "rr_ratio", "value": 3.0},
        "position_size": {"sizing_mode": "fixed_usd", "fixed_usd_amount": 1000.0},
        "exit_config": {
            "trailing": {"enabled": False},
            "tp1_close_pct": 50,
            "context_invalidation": False,
            "max_hold_seconds": 0,
        },
        "execution": {"entry_order": entry_order, "max_slippage_bps": 10},
    }
    if extras:
        extra.update(extras)
    _write_yaml(case_dir, name, evaluation={"mode": "on_change"}, extra=extra)

    instrument = make_instrument(taker_fee=TAKER_FEE, maker_fee=0.0002)
    registry = RegistryAdapter()
    config = BacktestConfig(
        strategy_file=str(case_dir),
        strategy_name=name,
        execution_mode="nautilus_trade_fill",
        initial_capital=100_000.0,
        leverage=5,
        native_bracket_exits=True,
        liquidation_halt_enabled=False,
        funding_settlement_enabled=False,
    )
    strat = YAMLSignalStrategy(YAMLSignalStrategyConfig(
        strategies_dir=str(case_dir),
        registry=registry,
        backtest_mode="precise",
        backtest_config=config,
        strategy_name=name,
        execution_mode="nautilus_trade_fill",
    ))
    strat._intrabar_replay_quotes_loaded = True

    class _Publisher(Actor):
        def on_start(self):
            self.subscribe_trade_ticks(instrument.id)

        def on_trade_tick(self, tick):
            price = float(tick.price)
            ts_ms = int(tick.ts_event // 1_000_000) - _BASE_MS
            registry.set("ohlcv_close", price)
            registry.set("entry_ready", ts_ms >= 1_000)

    engine = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId(f"TIF-{name[:16]}"),
        logging=LoggingConfig(bypass_logging=True),
    ))
    add_fidelity_venue(
        engine,
        venue=Venue("BINANCE"),
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        base_currency=USDT,
        starting_balances=[Money(100_000.0, USDT)],
        default_leverage=Decimal("5"),
    )
    engine.add_instrument(instrument)
    engine.add_actor(_Publisher())
    engine.add_strategy(strat)

    sides = {"BUYER": AggressorSide.BUYER, "SELLER": AggressorSide.SELLER}
    data = []
    for idx, (ts_ms, price, side, quote_size) in enumerate(specs):
        ts_ns = (_BASE_MS + ts_ms) * 1_000_000
        quote = QuoteTick(
            instrument_id=instrument.id,
            bid_price=instrument.make_price(price),
            ask_price=instrument.make_price(price),
            bid_size=Quantity.from_str(f"{quote_size:.3f}"),
            ask_size=Quantity.from_str(f"{quote_size:.3f}"),
            ts_event=ts_ns,
            ts_init=ts_ns,
        )
        trade = TradeTick(
            instrument_id=instrument.id,
            price=instrument.make_price(price),
            size=Quantity.from_str("0.001"),
            aggressor_side=sides[side],
            trade_id=TradeId(f"{ts_ms}-{idx}"),
            ts_event=ts_ns,
            ts_init=ts_ns,
        )
        data.extend([quote, trade])
    engine.add_data(data, sort=False)
    engine.sort_data()
    engine.run(streaming=True)
    return engine, strat, instrument


class TestLimitTifUnfilled:
    def test_fok_is_all_or_nothing_with_a_small_quote(self, tmp_path):
        specs = [
            (0, 50000.0, "BUYER", 1000.0),
            (1_000, 50000.0, "BUYER", 1000.0),
            (2_000, 50000.0, "BUYER", 0.01),  # below the ~0.1 BTC order size
            (3_000, 50000.0, "BUYER", 1000.0),  # must never fill the killed order
        ]
        engine, strat, instrument = _custom_quote_engine(
            tmp_path, "fok_no_partial_probe", entry_order="limit_fok",
            direction="LONG", specs=specs,
        )
        try:
            orders = _entry_orders(engine)
            assert len(orders) == 1
            assert float(orders[0].quantity) > 0.01
            assert float(orders[0].filled_qty) == 0.0
            assert orders[0].status.name == "CANCELED"
            assert _fill_events(orders[0]) == []
            assert strat.signals == []
            assert strat._current_position is None
            assert strat._pending_native_entry is None
            assert strat._native_open_trade is None
            assert _cli_net_position(strat, instrument) == pytest.approx(0.0)
            assert _cli_stop_orders(engine) == []
            assert strat.entry_execution_result_metadata()["entries_killed"] == 1
        finally:
            engine.dispose()

    def test_ioc_partial_uses_filled_quantity_for_position_protection_fees_and_ledger(
        self, tmp_path,
    ):
        specs = [
            (0, 50000.0, "BUYER", 1000.0),
            (1_000, 50000.0, "BUYER", 1000.0),
            (2_000, 50000.0, "BUYER", 0.01),
            (3_000, 50000.0, "BUYER", 1000.0),  # leftover must never fill later
        ]
        engine, strat, instrument = _custom_quote_engine(
            tmp_path, "ioc_partial_probe", entry_order="limit_ioc",
            direction="LONG", specs=specs,
        )
        try:
            orders = _entry_orders(engine)
            assert len(orders) == 1
            order = orders[0]
            full_qty = float(order.quantity)
            assert full_qty > 0.01
            fills = _fill_events(order)
            assert len(fills) == 1
            fill = fills[0]
            assert float(fill.last_qty) == pytest.approx(0.01)
            assert float(order.filled_qty) == pytest.approx(0.01)
            assert float(fill.commission) == pytest.approx(0.01 * 50000.0 * TAKER_FEE, rel=1e-9)

            # Position quantity, ledger row and fees use the accepted 0.01 exactly once.
            assert _cli_net_position(strat, instrument) == pytest.approx(0.01)
            assert strat._native_open_trade is not None
            trade = strat._native_open_trade
            assert float(trade["entry_quantity"]) == pytest.approx(0.01)
            assert float(trade["opening_quantity"]) == pytest.approx(0.01)
            assert float(trade["entry_fee"]) == pytest.approx(float(fill.commission))

            # Stop and targets are sized to the filled quantity, not the 0.1 intent.
            stops = _cli_stop_orders(engine)
            assert len(stops) == 1
            assert float(stops[0].quantity) == pytest.approx(0.01)
            tp1 = _all_tagged_orders(engine, "RTB-LEG:take_profit_1")[0]
            tp2 = _all_tagged_orders(engine, "RTB-LEG:take_profit_2")[0]
            assert float(tp1.quantity) == pytest.approx(0.005)
            assert float(tp2.quantity) == pytest.approx(0.005)
            assert float(tp1.quantity) + float(tp2.quantity) == pytest.approx(0.01)
            assert float(stops[0].quantity) == pytest.approx(
                float(tp1.quantity) + float(tp2.quantity)
            )
            # The later 1000-size quote did not fill the remainder.
            assert float(order.filled_qty) == pytest.approx(0.01)
            assert _cli_net_position(strat, instrument) == pytest.approx(0.01)
            meta = strat.entry_execution_result_metadata()
            assert meta["entries_killed"] == 0
            assert meta["limit_tif_entry"]["filled"] == 1
        finally:
            engine.dispose()


# ─────────────────────────────────────────────────────────────────────────────
# Protection immediately after fill
# ─────────────────────────────────────────────────────────────────────────────


class TestLimitTifProtection:
    @pytest.mark.parametrize("entry_order", ["limit_fok", "limit_ioc"])
    def test_stop_is_present_immediately_and_closes_next_trade(
        self, tmp_path, entry_order,
    ):
        specs = [
            (0, 50000.0, "BUYER"),
            (1_000, 50000.0, "BUYER"),
            (2_000, 50010.0, "BUYER"),  # fill here
            (3_000, 49500.0, "SELLER"),  # below the 0.5% stop
            (4_000, 49500.0, "SELLER"),
        ]
        engine, strat, instrument = _run_tif_engine(
            tmp_path, f"protect_{entry_order}", entry_order=entry_order,
            direction="LONG", specs=specs, mode="on_change",
        )
        try:
            entry = _entry_orders(engine)[0]
            assert float(entry.filled_qty) == pytest.approx(float(entry.quantity))
            stops = _cli_stop_orders(engine)
            assert len(stops) == 1
            assert stops[0].status.name == "FILLED"
            closed = [
                trade for trade in strat.native_trade_history
                if trade.get("status") == "CLOSED"
            ]
            assert len(closed) == 1
            assert closed[0]["exit_reason"] in ("stop_loss", "trailing_stop")
            assert _cli_net_position(strat, instrument) == pytest.approx(0.0)
            assert strat._pending_intrabar_protection is None
            assert strat._pending_intrabar_stop_exit is None
        finally:
            engine.dispose()


# ─────────────────────────────────────────────────────────────────────────────
# Quote size enlargement is isolated; metrics label the assumption
# ─────────────────────────────────────────────────────────────────────────────


class TestLimitTifFeedAndMetrics:
    def test_quotes_keep_trade_size_for_limit_tif_and_other_runs(self, tmp_path):
        from nautilus_trader.model.enums import AggressorSide

        from backend_nautilus.data.catalog_helpers import make_instrument
        from backend_nautilus.tests.test_intrabar_evaluation import _cli_batch_tick
        from scripts.run_backtest_nautilus import _add_replay_trade_batch

        instrument = make_instrument(taker_fee=TAKER_FEE, maker_fee=0.0002)
        tick = _cli_batch_tick(instrument, 1000, 50000.0, AggressorSide.BUYER, 1)

        def load_probe(dirname: str, *, is_tif: bool):
            directory = tmp_path / dirname
            directory.mkdir()
            name = dirname
            extra = {}
            evaluation = {"mode": "on_change"}
            if is_tif:
                extra["execution"] = {
                    "entry_order": "limit_fok", "max_slippage_bps": 10,
                }
            _write_yaml(directory, name, evaluation=evaluation, extra=extra)
            strategy = SimpleNamespace(
                _strategies=load_strategies(str(directory), strategy_name=name, strict=True),
                _intrabar_replay_quotes_loaded=False,
                _maker_replay_quotes_loaded=False,
            )
            return strategy

        class _FakeEngine:
            def __init__(self):
                self.data = []
                self.batches = []

            def add_data(self, data, sort=False):
                self.batches.append(list(data))
                self.data.extend(data)

        # A3-009: quotes keep the real trade size in every run; entry-only
        # taker liquidity lives in the venue FillModel, not in shared quotes.
        for label, is_tif in (("tif_feed_probe", True), ("market_feed_probe", False)):
            strategy = load_probe(label, is_tif=is_tif)
            engine = _FakeEngine()
            _add_replay_trade_batch(
                engine, instrument, [tick], feed_bracket_quotes=True,
                intrabar_strategy=strategy,
            )
            quotes = [item for item in engine.data if item.__class__.__name__ == "QuoteTick"]
            assert len(quotes) == 1
            assert float(quotes[0].bid_size) == pytest.approx(float(tick.size))
            assert float(quotes[0].ask_size) == pytest.approx(float(tick.size))

        engine3 = _FakeEngine()
        _add_replay_trade_batch(
            engine3, instrument, [tick], feed_bracket_quotes=True,
        )
        quotes3 = [item for item in engine3.data if item.__class__.__name__ == "QuoteTick"]
        assert len(quotes3) == 1
        assert float(quotes3[0].bid_size) == pytest.approx(float(tick.size))
        assert float(quotes3[0].ask_size) == pytest.approx(float(tick.size))

    def test_metrics_record_order_slippage_liquidity_assumption_and_killed(
        self, tmp_path,
    ):
        from scripts.run_backtest_nautilus import _save_outputs

        specs = [
            (0, 50000.0, "BUYER"),
            (1_000, 50000.0, "BUYER"),
            (2_000, 50200.0, "BUYER"),
            (3_000, 50200.0, "BUYER"),
        ]
        engine, strat, _instrument = _run_tif_engine(
            tmp_path, "metrics_tif_probe", entry_order="limit_fok",
            direction="LONG", specs=specs, mode="on_change",
            max_slippage_bps=10,
        )
        try:
            meta = strat.entry_execution_result_metadata()
            assert meta["entry_order"] == "limit_fok"
            assert meta["max_slippage_bps"] == 10.0
            assert meta["liquidity_assumption"] == "full_order_at_touch"
            assert meta["entries_killed"] == 1
            assert meta["limit_tif_entry"] == {
                "submitted": 1, "filled": 0, "killed": 1,
            }
            out = tmp_path / "metrics_out"
            out.mkdir()
            _save_outputs(
                str(out), "metrics_tif_probe", "2026-01-01", "2026-01-02",
                100000.0, 5, 0.0, FEES_PCT, "nautilus_trade_fill", [], {}, [],
                strategy_yaml_sha256="0" * 64, signal_strategy=strat,
            )
            metrics = json.loads((out / "metrics.json").read_text(encoding="utf-8"))
            assert metrics["entry_order"] == "limit_fok"
            assert metrics["max_slippage_bps"] == 10.0
            assert metrics["liquidity_assumption"] == "full_order_at_touch"
            assert metrics["entries_killed"] == 1
            assert metrics["limit_tif_entry"]["killed"] == 1
        finally:
            engine.dispose()

    def test_other_runs_keep_no_limit_tif_metadata(self, tmp_path):
        from backend_nautilus.tests.test_intrabar_evaluation import _make_wired_strategy
        from scripts.run_backtest_nautilus import _save_outputs

        strat = _make_wired_strategy(
            tmp_path, "plain_interval_probe",
            evaluation={"mode": "interval", "interval_seconds": 5},
        )
        assert strat.entry_execution_result_metadata() == {}
        out = tmp_path / "plain_out"
        out.mkdir()
        _save_outputs(
            str(out), "plain_interval_probe", "2026-01-01", "2026-01-02",
            100000.0, 5, 0.0, FEES_PCT, "nautilus_trade_fill", [], {}, [],
            strategy_yaml_sha256="0" * 64, signal_strategy=strat,
        )
        metrics = json.loads((out / "metrics.json").read_text(encoding="utf-8"))
        for key in (
            "entry_order", "max_slippage_bps", "liquidity_assumption",
            "entries_killed", "limit_tif_entry",
        ):
            assert key not in metrics


def test_limit_tif_helper_does_not_swallow_strategy_load_errors(tmp_path):
    """L20/L5: _strategy_uses_limit_tif must fail loud on a load error."""
    from types import SimpleNamespace
    from scripts.run_backtest_nautilus import _strategy_uses_limit_tif

    (tmp_path / "broken_tif_probe.yaml").write_text("name: [unclosed\n", encoding="utf-8")
    strategy = SimpleNamespace(
        _strategies={},
        _config=SimpleNamespace(
            strategies_dir=str(tmp_path), strategy_name="broken_tif_probe",
            preloaded_strategies=None,
        ),
    )
    with pytest.raises(ValueError):
        _strategy_uses_limit_tif(strategy)

    missing = SimpleNamespace(
        _strategies={},
        _config=SimpleNamespace(
            strategies_dir=str(tmp_path), strategy_name="does_not_exist",
            preloaded_strategies=None,
        ),
    )
    with pytest.raises(ValueError):
        _strategy_uses_limit_tif(missing)


# ─────────────────────────────────────────────────────────────────────────────
# Scope failures: bar_close / Cribado / compat / L2 / live
# ─────────────────────────────────────────────────────────────────────────────


class TestLimitTifScope:
    @pytest.mark.parametrize("entry_order", ["limit_fok", "limit_ioc"])
    def test_replay_cli_rejects_limit_tif_in_compat_mode(self, tmp_path, monkeypatch, capsys, entry_order):
        import sys
        from scripts import run_backtest_nautilus as replay_runner

        name = f"compat_tif_{entry_order}"
        _write_yaml(
            tmp_path, name, evaluation={"mode": "interval", "interval_seconds": 5},
            extra={"execution": {"entry_order": entry_order, "max_slippage_bps": 10}},
        )
        monkeypatch.setattr(sys, "argv", [
            "run_backtest_nautilus.py", "--strategy", name,
            "--from", "2026-03-10", "--to", "2026-03-10",
            "--strategies-dir", str(tmp_path),
            "--execution-mode", "compat_fixed_slippage",
        ])
        with pytest.raises(SystemExit) as exc:
            replay_runner.main()
        assert exc.value.code == 2
        captured = capsys.readouterr()
        combined = captured.out + captured.err
        assert name in combined
        assert entry_order in combined
        assert "compat_fixed_slippage" in combined

    @pytest.mark.parametrize("entry_order", ["limit_fok", "limit_ioc"])
    def test_replay_cli_rejects_limit_tif_in_cache_cribado(self, tmp_path, monkeypatch, capsys, entry_order):
        import sys
        from scripts import run_backtest_nautilus as replay_runner

        name = f"cache_tif_{entry_order}"
        _write_yaml(
            tmp_path, name, evaluation={"mode": "interval", "interval_seconds": 5},
            extra={"execution": {"entry_order": entry_order, "max_slippage_bps": 10}},
        )
        monkeypatch.setattr(sys, "argv", [
            "run_backtest_nautilus.py", "--strategy", name,
            "--from", "2026-03-10", "--to", "2026-03-10",
            "--strategies-dir", str(tmp_path), "--use-nautilus-cache",
        ])
        with pytest.raises(SystemExit) as exc:
            replay_runner.main()
        assert exc.value.code == 2
        captured = capsys.readouterr()
        combined = captured.out + captured.err
        assert name in combined
        assert entry_order in combined
        assert "cache" in combined.lower() or "cribado" in combined.lower()

    @pytest.mark.parametrize("entry_order", ["limit_fok", "limit_ioc"])
    def test_live_launcher_rejects_limit_tif_with_exit_2(
        self, tmp_path, monkeypatch, capsys, entry_order,
    ):
        import sys
        from scripts import run_live_nautilus as live_runner

        name = f"live_tif_{entry_order}"
        _write_yaml(
            tmp_path, name, evaluation={"mode": "on_change"},
            extra={"execution": {"entry_order": entry_order, "max_slippage_bps": 10}},
        )
        monkeypatch.setattr(live_runner, "_load_dotenv", lambda root: None)
        monkeypatch.setattr(
            live_runner, "_check_live_feed_coverage",
            lambda *a, **k: pytest.fail("crossed live startup boundary"),
        )
        monkeypatch.setattr(sys, "argv", [
            "run_live_nautilus.py", "--strategy", name,
            "--strategies-dir", str(tmp_path), "--real", "--session-id", "mainnet-tif-msg",
        ])
        with pytest.raises(SystemExit) as exc:
            live_runner.main()
        assert exc.value.code == 2
        captured = capsys.readouterr()
        combined = captured.out + captured.err
        assert name in combined
        assert entry_order in combined
        assert "mainnet" in combined.lower()

    @pytest.mark.parametrize("execution_mode", ["compat_fixed_slippage", "nautilus_l2_fill"])
    @pytest.mark.parametrize("entry_order", ["limit_fok", "limit_ioc"])
    def test_strategy_scope_rejects_limit_tif_outside_replay_native(
        self, tmp_path, execution_mode, entry_order,
    ):
        from backend_nautilus.signals.models import IntrabarEvaluationUnsupportedError
        from backend_nautilus.signals.yaml_signal_strategy import (
            YAMLSignalStrategy,
            YAMLSignalStrategyConfig,
        )

        name = f"scope_tif_{execution_mode}_{entry_order}"
        _write_yaml(
            tmp_path, name, evaluation={"mode": "interval", "interval_seconds": 5},
            extra={"execution": {"entry_order": entry_order, "max_slippage_bps": 10}},
        )
        loaded = load_strategies(str(tmp_path), strategy_name=name, strict=True)
        capability = (
            SimpleNamespace(validate_config=lambda _: (object(), ()))
            if execution_mode == "nautilus_l2_fill" else None
        )
        strategy = YAMLSignalStrategy(YAMLSignalStrategyConfig(
            strategies_dir=str(tmp_path),
            registry=RegistryAdapter(),
            execution_mode=execution_mode,
            l2_binding_capability=capability,
            preloaded_strategies=loaded,
        ))
        with pytest.raises((ValueError, IntrabarEvaluationUnsupportedError)) as exc:
            strategy.on_start()
        msg = str(exc.value)
        assert entry_order in msg
        assert execution_mode in msg


def test_limit_tif_keeps_trade_size_quotes_and_enlarges_only_entry_matching(tmp_path):
    """A3-009: enlargement is entry-only; quotes keep their real trade size."""
    from argparse import Namespace
    from nautilus_trader.core.uuid import UUID4
    from nautilus_trader.model.enums import AggressorSide, OrderSide, TimeInForce
    from nautilus_trader.model.identifiers import (
        ClientOrderId, StrategyId, TraderId,
    )
    from nautilus_trader.model.objects import Price, Quantity
    from nautilus_trader.model.orders import LimitOrder

    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.signals.tif_liquidity import EntryOnlyTakerFillModel
    from backend_nautilus.tests.test_intrabar_evaluation import _cli_batch_tick
    from scripts.run_backtest_nautilus import (
        _add_replay_trade_batch,
        _parse_args,
        _build_replay_venue_kwargs,
    )

    instrument = make_instrument(taker_fee=TAKER_FEE, maker_fee=0.0002)
    tick = _cli_batch_tick(instrument, 1000, 50000.0, AggressorSide.BUYER, 1)

    class _FakeEngine:
        def __init__(self):
            self.data = []

        def add_data(self, data, sort=False):
            self.data.extend(data)

    _write_yaml(
        tmp_path, "tif_fill_probe", evaluation={"mode": "on_change"},
        extra={"execution": {"entry_order": "limit_fok", "max_slippage_bps": 10}},
    )
    strategy = SimpleNamespace(
        _strategies=load_strategies(
            str(tmp_path), strategy_name="tif_fill_probe", strict=True,
        ),
        _intrabar_replay_quotes_loaded=False,
    )
    engine = _FakeEngine()
    _add_replay_trade_batch(
        engine, instrument, [tick], feed_bracket_quotes=True,
        intrabar_strategy=strategy,
    )
    quotes = [item for item in engine.data if item.__class__.__name__ == "QuoteTick"]
    assert len(quotes) == 1
    assert float(quotes[0].bid_size) == pytest.approx(float(tick.size))
    assert float(quotes[0].ask_size) == pytest.approx(float(tick.size))

    args = _parse_args(["--strategy", "tif_fill_probe"])
    kwargs = _build_replay_venue_kwargs(args, None, include_entry_liquidity=True)
    model = kwargs["fill_model"]
    assert isinstance(model, EntryOnlyTakerFillModel)
    # Non-TIF runs get no extra fill model.
    assert "fill_model" not in _build_replay_venue_kwargs(args, None)

    def _order(cid, tif, price, tags):
        return LimitOrder(
            trader_id=TraderId("TIF-FILL"), strategy_id=StrategyId("S-1"),
            instrument_id=instrument.id, client_order_id=ClientOrderId(cid),
            order_side=OrderSide.BUY, quantity=Quantity.from_str("0.100"),
            price=instrument.make_price(price), time_in_force=tif,
            tags=tags, init_id=UUID4(), ts_init=1_000,
        )

    best_bid = instrument.make_price(50_000.0)
    best_ask = instrument.make_price(50_001.0)
    entry = _order("ENTRY-1", TimeInForce.FOK, 50_050.0, ["RTB-LEG:entry"])
    book = model.get_orderbook_for_fill_simulation(
        instrument, entry, best_bid, best_ask,
    )
    assert book is not None
    assert float(book.best_ask_size()) >= float(entry.quantity)
    # Non-marketable entry is not granted simulated liquidity.
    passive = _order("ENTRY-2", TimeInForce.FOK, 49_900.0, ["RTB-LEG:entry"])
    assert model.get_orderbook_for_fill_simulation(
        instrument, passive, best_bid, best_ask,
    ) is None
    # Stops, targets and market exits keep the real sheet size (default path).
    exit_order = _order(
        "TP-1", TimeInForce.GTC, 50_000.0, ["RTB-LEG:take_profit_1"],
    )
    assert model.get_orderbook_for_fill_simulation(
        instrument, exit_order, best_bid, best_ask,
    ) is None
