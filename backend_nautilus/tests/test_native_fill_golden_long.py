"""GOLDEN test (G1) for the native fill lane (`nautilus_trade_fill`).

Independent, HAND-COMPUTED oracle for the end-to-end MONEY path of a clean
native trade: fill -> `native_trade_history` -> `native_trades_for_metrics()`
-> `BacktestMetrics.calculate_from_event_ledger` -> `reconcile_three_way`.

Design doc (read first, full rationale + oracle derivation):
    docs/NATIVE_FILL_GOLDEN_TEST_DESIGN.md

PRINCIPLE (do not violate): the expected values below were derived BY HAND in
the design doc, independently of this test's code. If the real
`BacktestEngine` output does not match them exactly, that is a CRITICAL
FINDING to report -- never adjust the oracle to match the code's output. A
tolerance bump beyond 1e-9 (e.g. to 1e-8, for a ~1 ULP float-rounding drift
on an 8dp Money field) is NOT pre-authorized by this clause alone: it MUST
be accompanied by a fresh re-derivation of the oracle confirming the
discrepancy is genuinely float representation noise (not a real money
difference) BEFORE the bump is made -- citing this docstring is not
sufficient justification on its own.

Scenario: LONG, capital 1000, qty 0.010 BTC, MARKET entry @ 50_000, TP2 LIMIT
exit @ 52_000 (TP1 disabled via tp1_close_pct=0 -- fix8: a 0% TP1 rounds to a
zero quantity and is never submitted, so TP2 covers the full remainder).
maker_fee == taker_fee == 0.0004 (D2: removes maker/taker classification
ambiguity from the oracle).

Hand-computed oracle (see design doc for the full derivation):
    entry_notional = 0.010 * 50_000       = 500.0
    exit_notional   = 0.010 * 52_000      = 520.0
    entry_fee       = 500.0 * 0.0004      = 0.200
    exit_fee        = 520.0 * 0.0004      = 0.208
    pnl_gross       = 0.010 * (52_000 - 50_000) = 20.000
    pnl_net         = 20.000 - 0.200 - 0.208     = 19.592
    final_capital   = 1000 + 19.592              = 1019.592
    total_fees      = 0.408
    haircut (slip 0.01%/side, roundtrip) = (500 + 520) * 0.0001 = 0.102

Setup pattern copied from
``test_native_bracket_latency_sl_overfill_real_engine.py``: a probe subclass
overriding ONLY entry bootstrapping (``on_start`` + the synthetic
``_current_position``/``_pending_native_entry``); every fill/ledger/metrics
code path exercised below is PRODUCTION code, not mocked.

One ``BacktestEngine`` per process (NT's Rust logger is process-global and
panics on a second in-process engine) -- this is why G1/G2/G3 each live in
their own file.

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_native_fill_golden_long.py -v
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
_TP2_PRICE = 52_000.0
_SL_PRICE = 49_000.0  # never touched
_FEE = 0.0004
_CAPITAL = 1_000.0


class _GoldenLongProbeStrategy(YAMLSignalStrategy):
    """REAL production strategy with ONLY entry bootstrapping overridden.

    All fill/ledger/bracket handling below entry is the inherited PRODUCTION
    code under test (``on_order_filled``, ``_submit_protective_orders``, the
    TP2 finalize path, the native ledger, ``native_trades_for_metrics``).
    """

    def __init__(self, config: YAMLSignalStrategyConfig) -> None:
        super().__init__(config)
        self._probe_entered = False

    def on_start(self) -> None:  # type: ignore[override]
        # Do NOT call super().on_start() (it loads YAML + subscribes 5m/4h
        # bars). __init__ already built the real native ledger + all
        # _native_/_bracket_ state.
        self._instrument_id = INSTRUMENT_ID
        self._native_bracket_exits = True
        self._sim = None
        self.subscribe_trade_ticks(INSTRUMENT_ID)

    def on_trade_tick(self, tick: TradeTick) -> None:  # type: ignore[override]
        if self._probe_entered:
            return
        self._probe_entered = True
        # tp1_close_pct=0 -> TP1 leg rounds to a zero quantity and is never
        # submitted (fix8, `_safe_native_quantity` rejects qty<=0); TP2 then
        # covers the FULL remainder (see `_submit_protective_orders`, the
        # `partial and tp2_level is not None` branch is decoupled from
        # whether TP1 itself submitted).
        self._current_position = SimpleNamespace(
            direction="LONG",
            remaining_pct=100.0,
            tp1_hit=False,
            current_sl=_SL_PRICE,
            tp1_price=_TP2_PRICE,  # truthy sentinel only -> TP1 qty rounds to 0
            tp2_price=_TP2_PRICE,
            exit_config=SimpleNamespace(tp1_close_pct=0.0),
        )
        self._pending_native_entry = {
            "strategy_name": "native_fill_golden_probe",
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


def _run() -> tuple[_GoldenLongProbeStrategy, "BacktestEngine"]:
    instrument = make_instrument(taker_fee=_FEE, maker_fee=_FEE)

    engine = BacktestEngine(config=BacktestEngineConfig(
        trader_id=TraderId("NATIVE-FILL-GOLDEN-LONG-001"),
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
    strat = _GoldenLongProbeStrategy(
        YAMLSignalStrategyConfig(
            strategies_dir="backend/signals/strategies",
            registry=RegistryAdapter(),
            backtest_config=cfg,
            execution_mode="nautilus_trade_fill",
        ),
    )
    engine.add_strategy(strat)

    _FAT = 1.000
    # Entry @50_000 (fat, 3 ticks so the entry + protective-order settle both
    # process) -> a bridge tick @51_000 -> TP2 @52_000 (fat, 3 ticks so the
    # LIMIT fill + close settle deterministically) -> end. bid==ask==price so
    # the fill lands EXACTLY on the level (no price improvement).
    prices_sizes = (
        [(_ENTRY_PRICE, _FAT)] * 3
        + [(51_000.0, _FAT)]
        + [(_TP2_PRICE, _FAT)] * 3
    )
    ticks, quotes = _mk_data(prices_sizes)
    engine.add_data(ticks)
    engine.add_data(quotes)
    engine.run()
    return strat, engine


def test_native_fill_golden_long() -> None:
    """LONG, real BacktestEngine, MARKET entry -> TP2 LIMIT exit. Asserts the
    full money path against the hand-computed oracle in the design doc and
    this file's module docstring. Any mismatch (beyond a documented ~1 ULP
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

    # ── Exported ledger row (native_trades_for_metrics) ─────────────────────
    rows = strat.native_trades_for_metrics()
    assert len(rows) == 1, f"expected exactly 1 exported row, got {len(rows)}: {rows}"
    row = rows[0]

    assert row["status"] == "CLOSED", row
    assert row["direction"] == "LONG", row
    assert row["entry_price"] == 50_000.0, row
    assert row["exit_price"] == 52_000.0, row
    assert row["exit_reason"] == "take_profit_2", row
    assert row["is_partial"] is False, row
    assert abs(row["entry_fee"] - 0.200) < 1e-9, row
    assert abs(row["exit_fee"] - 0.208) < 1e-9, row
    assert abs(row["pnl_gross"] - 20.000) < 1e-9, row
    assert abs(row["pnl_net"] - 19.592) < 1e-9, row
    assert abs(row["position_size_usdt"] - 500.0) < 1e-9, row
    assert abs(row["accrued_funding"] - 0.0) < 1e-9, row

    # ── NT cache transcription cross-check (NOT an independent PnL model) ───
    # `engine.cache.positions()` and the ledger row above both ultimately read
    # NT's SAME `Position.realized_pnl` (yaml_signal_strategy.py:1047-1049),
    # just via different access paths -- this does NOT re-derive PnL from a
    # second source. It verifies the project ledger faithfully TRANSCRIBES
    # NT's realized_pnl (catches strategy-side baseline-delta bookkeeping
    # bugs, e.g. a stale/duplicated partial-close baseline). The genuine
    # independent oracle is the hand-computed literal (19.592) above.
    assert abs(cache_realized - 19.592) < 1e-9, (
        f"engine.cache.positions() realized_pnl={cache_realized} != hand-computed "
        f"oracle 19.592"
    )

    # ── Metrics (calculate_from_event_ledger) ───────────────────────────────
    equity_curve = strat._native_ledger.equity_snapshots
    metrics = BacktestMetrics.calculate_from_event_ledger(rows, _CAPITAL, equity_curve)
    assert metrics["total_trades"] == 1, metrics
    assert metrics["winners"] == 1, metrics
    assert abs(metrics["total_fees"] - 0.408) < 1e-9, metrics
    assert abs(metrics["final_capital"] - 1019.592) < 1e-9, metrics
    assert abs(metrics["total_pnl"] - 19.592) < 1e-9, metrics
    assert metrics.get("liquidation_halts", 0) == 0, metrics
    assert metrics.get("liquidated", False) is False, metrics

    # ── Structural: 3-way reconciliation + flat/no-orphan end state ─────────
    reconciliation = BacktestMetrics.reconcile_three_way(metrics, rows, _CAPITAL)
    assert reconciliation["ok"] is True, reconciliation
    assert net_position == 0.0, f"position not flat at end: net={net_position}"
    assert not open_orders, f"orphan/working orders left at end: {open_orders}"
    assert orphan_fills == [], f"orphan fills recorded: {orphan_fills}"

    # ── Haircut (post-hoc metrics-layer cost model, never touches the ledger) ─
    haircut = BacktestMetrics.execution_haircut(rows, 0.01, _CAPITAL)
    assert abs(haircut["cost_usdt"] - 0.102) < 1e-9, haircut
