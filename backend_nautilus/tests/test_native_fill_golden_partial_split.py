"""GOLDEN test (G3, optional) for the native fill lane -- partial TP1 + TP2
split. Pins the LEDGER SPLIT: NT nets the FULL entry commission into the
FIRST closed leg only (see design doc, "Verified mechanics").

See ``test_native_fill_golden_long.py`` (G1) and
``docs/NATIVE_FILL_GOLDEN_TEST_DESIGN.md`` for the full rationale, principle
(never adjust the oracle to match code output), and setup pattern. Separate
process/engine from G1/G2 (F3: NT's Rust logger panics on a second
in-process ``BacktestEngine``).

Scenario: LONG, capital 1000, qty 0.010 BTC entry @ 50_000. TP1 LIMIT @
51_000 closes 50% (0.005); TP2 LIMIT @ 52_000 closes the remainder (0.005).
maker_fee == taker_fee == 0.0004.

Hand-computed oracle (design doc "G3 partial TP1 50% + TP2"):
    Leg 1 (TP1, 0.005 @ 51_000):
        entry_notional = 0.010 * 50_000 = 500.0  (FULL entry fee attributed here)
        entry_fee      = 500.0 * 0.0004 = 0.200
        exit_notional  = 0.005 * 51_000 = 255.0
        exit_fee       = 255.0 * 0.0004 = 0.102
        pnl_gross      = 0.005 * (51_000 - 50_000) = 5.000
        pnl_net        = 5.000 - 0.200 - 0.102 = 4.698

    Leg 2 (TP2, 0.005 @ 52_000):
        entry_fee      = 0.0  (already booked to leg 1, the first-closed leg)
        exit_notional  = 0.005 * 52_000 = 260.0
        exit_fee       = 260.0 * 0.0004 = 0.104
        pnl_gross      = 0.005 * (52_000 - 50_000) = 10.000
        pnl_net        = 10.000 - 0.104 = 9.896

    Sum pnl_net    = 4.698 + 9.896 = 14.594
    total_fees     = 0.200 + 0.102 + 0.104 = 0.406
    final_capital  = 1000 + 14.594 = 1014.594

    Coverage parity with G1/G2 (this scenario is the MOST likely to desync the
    ledger from NT's netting accounting, so it carries at least their coverage):
      - NT cache transcription cross-check: sum(engine.cache.positions()
        realized_pnl) == 14.594 (see in-test comment: NOT an independent PnL
        source, verifies faithful per-leg transcription).
      - execution_haircut: each leg costed on its OWN 0.005 BTC notional (see
        in-test comment for the hand derivation from the verified per-leg
        entry_quantity attribution) -> total 0.1015.

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_native_fill_golden_partial_split.py -v
"""
from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

_NAUTILUS_ROOT = str(Path(__file__).resolve().parents[2])
_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
for _p in [_NAUTILUS_ROOT, _PROJECT_ROOT]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import QuoteTick, TradeTick
from nautilus_trader.model.enums import (
    AccountType,
    AggressorSide,
    OmsType,
    OrderSide,
)
from nautilus_trader.model.identifiers import TradeId, TraderId, Venue
from nautilus_trader.model.objects import Money, Price, Quantity

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.metrics import BacktestMetrics
from backend_nautilus.data.catalog_helpers import INSTRUMENT_ID, make_instrument
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.models import MacroEntryDecision
from backend_nautilus.signals.yaml_signal_strategy import (
    YAMLSignalStrategy,
    YAMLSignalStrategyConfig,
)

_QTY = 0.010
_ENTRY_PRICE = 50_000.0
_TP1_PRICE = 51_000.0
_TP2_PRICE = 52_000.0
_SL_PRICE = 49_000.0  # never touched
_FEE = 0.0004
_CAPITAL = 1_000.0


class _GoldenPartialSplitProbeStrategy(YAMLSignalStrategy):
    """REAL production strategy with ONLY entry bootstrapping overridden.
    tp1_close_pct=50 -> TP1 submits a real partial (0.005) and TP2 covers the
    confirmed remainder (0.005) -- see G1's twin class for the full
    rationale."""

    def __init__(self, config: YAMLSignalStrategyConfig) -> None:
        super().__init__(config)
        self._probe_entered = False

    def on_start(self) -> None:  # type: ignore[override]
        self._instrument_id = INSTRUMENT_ID
        self._native_bracket_exits = True
        self._sim = None
        self.subscribe_trade_ticks(INSTRUMENT_ID)

    def on_trade_tick(self, tick: TradeTick) -> None:  # type: ignore[override]
        if self._probe_entered:
            return
        self._probe_entered = True
        self._current_position = SimpleNamespace(
            direction="LONG",
            remaining_pct=100.0,
            tp1_hit=False,
            current_sl=_SL_PRICE,
            tp1_price=_TP1_PRICE,
            tp2_price=_TP2_PRICE,
            exit_config=SimpleNamespace(tp1_close_pct=50.0),
        )
        self._pending_native_entry = {
            "strategy_name": "native_fill_golden_probe_partial",
            "signal_type": "LONG",
            "intended_price": float(tick.price),
            "intended_time": tick.ts_event // 1_000_000,
            "convergence_score": 0,
            "market_mode": "",
            "intended_quantity": _QTY,
            "macro_entry_decision": MacroEntryDecision.ENFORCED_ALLOWED,
        }
        order = self.order_factory.market(
            instrument_id=INSTRUMENT_ID,
            order_side=OrderSide.BUY,
            quantity=Quantity.from_str(f"{_QTY:.3f}"),
        )
        self._record_submitted_client_order_id(order)
        self.submit_order(order)


def _mk_data(prices_sizes: list[tuple[float, float]]) -> tuple[list, list]:
    ts0 = 1_700_000_000_000_000_000
    ticks = [
        TradeTick(
            instrument_id=INSTRUMENT_ID,
            price=Price.from_str(f"{p:.1f}"),
            size=Quantity.from_str(f"{s:.3f}"),
            aggressor_side=AggressorSide.BUYER,
            trade_id=TradeId(f"T-{i:04d}"),
            ts_event=ts0 + i * 1_000_000_000,
            ts_init=ts0 + i * 1_000_000_000,
        )
        for i, (p, s) in enumerate(prices_sizes)
    ]
    quotes = [
        QuoteTick(
            instrument_id=INSTRUMENT_ID,
            bid_price=Price.from_str(f"{p:.1f}"),
            ask_price=Price.from_str(f"{p:.1f}"),
            bid_size=Quantity.from_str(f"{s:.3f}"),
            ask_size=Quantity.from_str(f"{s:.3f}"),
            ts_event=ts0 + i * 1_000_000_000,
            ts_init=ts0 + i * 1_000_000_000,
        )
        for i, (p, s) in enumerate(prices_sizes)
    ]
    return ticks, quotes


def _run() -> tuple[_GoldenPartialSplitProbeStrategy, "BacktestEngine"]:
    instrument = make_instrument(taker_fee=_FEE, maker_fee=_FEE)

    engine = BacktestEngine(config=BacktestEngineConfig(
        trader_id=TraderId("NATIVE-FILL-GOLDEN-PARTIAL-001"),
        logging=LoggingConfig(log_level="ERROR"),
    ))
    engine.add_venue(
        venue=Venue("BINANCE"),
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        base_currency=USDT,
        starting_balances=[Money(100_000.0, USDT)],
        default_leverage=Decimal("5"),
    )
    engine.add_instrument(instrument)

    cfg = BacktestConfig(strategy_file="", initial_capital=_CAPITAL, leverage=5)
    strat = _GoldenPartialSplitProbeStrategy(
        YAMLSignalStrategyConfig(
            strategies_dir="backend/signals/strategies",
            registry=RegistryAdapter(),
            backtest_config=cfg,
            execution_mode="nautilus_trade_fill",
        ),
    )
    engine.add_strategy(strat)

    _FAT = 1.000
    # Entry @50_000 (fat) -> TP1 @51_000 (fat, partial 0.005) -> bridge tick
    # @51_500 -> TP2 @52_000 (fat, remainder 0.005) -> end.
    prices_sizes = (
        [(_ENTRY_PRICE, _FAT)] * 3
        + [(_TP1_PRICE, _FAT)] * 3
        + [(51_500.0, _FAT)]
        + [(_TP2_PRICE, _FAT)] * 3
    )
    ticks, quotes = _mk_data(prices_sizes)
    engine.add_data(ticks)
    engine.add_data(quotes)
    engine.run()
    return strat, engine


def test_native_fill_golden_partial_split() -> None:
    """LONG, partial TP1 (50%) + TP2 remainder. Asserts the PER-LEG ledger
    split (full entry fee attributed to the first-closed leg only) against
    the hand-computed oracle. Any mismatch (beyond a documented ~1 ULP
    float-rounding tolerance bump) is a CRITICAL fidelity finding, not a
    reason to change the expected value."""
    strat, engine = _run()

    net_position = float(engine.portfolio.net_position(INSTRUMENT_ID))
    open_orders = list(engine.cache.orders_open(instrument_id=INSTRUMENT_ID))
    cache_realized = sum(
        float(p.realized_pnl) for p in engine.cache.positions()
        if p.realized_pnl is not None
    )
    orphan_fills = list(strat.native_orphan_fills)
    engine.dispose()

    rows = strat.native_trades_for_metrics()
    closed = [r for r in rows if r.get("status") == "CLOSED"]
    assert len(closed) == 2, f"expected exactly 2 CLOSED legs, got {len(closed)}: {rows}"

    leg1, leg2 = sorted(closed, key=lambda r: r["exit_price"])  # 51_000 then 52_000

    assert leg1["exit_price"] == 51_000.0, leg1
    assert leg1["exit_reason"] == "take_profit_1", leg1
    assert leg1["is_partial"] is True, leg1
    assert abs(leg1["entry_fee"] - 0.200) < 1e-9, leg1
    assert abs(leg1["exit_fee"] - 0.102) < 1e-9, leg1
    assert abs(leg1["pnl_gross"] - 5.000) < 1e-9, leg1
    assert abs(leg1["pnl_net"] - 4.698) < 1e-9, leg1

    assert leg2["exit_price"] == 52_000.0, leg2
    assert leg2["exit_reason"] == "take_profit_2", leg2
    assert abs(leg2["entry_fee"] - 0.0) < 1e-9, leg2
    assert abs(leg2["exit_fee"] - 0.104) < 1e-9, leg2
    assert abs(leg2["pnl_gross"] - 10.000) < 1e-9, leg2
    assert abs(leg2["pnl_net"] - 9.896) < 1e-9, leg2

    sum_pnl_net = leg1["pnl_net"] + leg2["pnl_net"]
    assert abs(sum_pnl_net - 14.594) < 1e-9, sum_pnl_net

    # ── NT cache transcription cross-check (NOT an independent PnL model) ───
    # G1/G2 twin assertion, extended to G3's 2-leg case. Under NETTING OMS the
    # partial close is a PositionChanged on the SAME Position (one position_id):
    # `engine.cache.positions()` exposes that single Position carrying its
    # CUMULATIVE `realized_pnl` = 14.594. Summing over the cache is
    # cardinality-agnostic (one netted Position here) and equals the SAME 14.594
    # total as the two ledger rows above. Both sides ultimately read NT's SAME
    # `Position.realized_pnl` (yaml_signal_strategy.py:1047-1049) via different
    # access paths -- this is NOT a second independent PnL source, it verifies the
    # project ledger's per-leg SPLIT (full entry fee on leg1, delta-booking on
    # leg2) faithfully TRANSCRIBES NT's cumulative realized_pnl without
    # double-counting or dropping either leg -- exactly the failure mode a
    # partial-split is most likely to introduce. The genuine independent oracle
    # is the hand-computed literal (14.594) above.
    assert abs(cache_realized - 14.594) < 1e-9, (
        f"engine.cache.positions() realized_pnl={cache_realized} != hand-computed "
        f"oracle 14.594"
    )

    equity_curve = strat._native_ledger.equity_snapshots
    metrics = BacktestMetrics.calculate_from_event_ledger(rows, _CAPITAL, equity_curve)
    assert metrics["total_trades"] == 2, metrics
    assert abs(metrics["total_fees"] - 0.406) < 1e-9, metrics
    assert abs(metrics["final_capital"] - 1014.594) < 1e-9, metrics
    assert abs(metrics["total_pnl"] - 14.594) < 1e-9, metrics

    reconciliation = BacktestMetrics.reconcile_three_way(metrics, rows, _CAPITAL)
    assert reconciliation["ok"] is True, reconciliation
    assert net_position == 0.0, f"position not flat at end: net={net_position}"
    assert not open_orders, f"orphan/working orders left at end: {open_orders}"
    assert orphan_fills == [], f"orphan fills recorded: {orphan_fills}"

    # ── Haircut (post-hoc metrics-layer cost model, never touches the ledger) ─
    # Hand-derived from the SAME formula G1/G2 use (`BacktestMetrics.execution_
    # haircut_per_trade`: cost = (entry_notional + exit_notional) * slip_frac per
    # CLOSED row, entry_notional == that row's OWN `position_size_usdt`), extended
    # to G3's 2-leg case using the per-leg quantity attribution VERIFIED from code
    # (`yaml_signal_strategy.py` ~3332-3378: the closed partial leg's
    # `entry_quantity` is set to ITS OWN `closed_qty` (0.005), and the remainder
    # leg's `entry_quantity` is set to ITS OWN `remaining_qty` (0.005) -- both
    # copy `entry_price` (50_000.0) unchanged from the original open row, per
    # `_native_position_size_usdt` == entry_price * entry_quantity). So EACH leg
    # is costed on its OWN 0.005 BTC leg notional, never the original 0.010 BTC:
    #   leg1: entry_notional = 0.005*50_000 = 250.0, exit_notional = 0.005*51_000 = 255.0
    #         cost = (250.0 + 255.0) * 0.0001 = 0.0505
    #   leg2: entry_notional = 0.005*50_000 = 250.0, exit_notional = 0.005*52_000 = 260.0
    #         cost = (250.0 + 260.0) * 0.0001 = 0.0510
    #   total = 0.0505 + 0.0510 = 0.1015
    haircut = BacktestMetrics.execution_haircut(rows, 0.01, _CAPITAL)
    assert abs(haircut["cost_usdt"] - 0.1015) < 1e-9, haircut
