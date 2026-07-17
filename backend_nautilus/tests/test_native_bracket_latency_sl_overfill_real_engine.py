"""PERMANENT real-engine regression for Finding A (CRITICAL fidelity under
``LatencyModel``): a partial TP1 close resizes the resting full-qty SL down to the
remainder via ``modify_order``. Under a venue ``LatencyModel`` (a SHIPPED
robustness tool, ``--latency-ms``) that ``modify_order`` is IN-FLIGHT when price
crosses the SL, so the SL fires with the STALE FULL qty against a REDUCED
position. Across a multi-slice thin-quote fill the SimulatedExchange ``reduce_only``
clamp reads a stale position between slices and OVERFILLS, leaving a naked REVERSE
position OPEN that rides to end-of-data and books a fabricated PnL. Real Binance
strictly caps reduce-only (no flip), so the backtest under latency LIES.

Why this file exists (the lesson that hid this bug class twice):
    The sibling real-engine test
    ``test_native_bracket_latency_partial_cancel_real_engine.py`` NEUTRALIZES
    ``_resize_bracket_sl_to_remaining`` in its subclass (declares it "orthogonal"),
    so the resize-vs-SL-fire race is UN-TESTED by design — a green test hiding the
    bug. This file does the OPPOSITE: it runs the REAL production
    ``_resize_bracket_sl_to_remaining`` (NOT neutralized) against a REAL
    ``BacktestEngine`` + a REAL ``LatencyModel`` with non-zero UPDATE (modify)
    latency, so the shrink command is genuinely in-flight when the SL triggers.
    Only entry bootstrapping is overridden; ALL exit-fill handling is the inherited
    production code under test.

Scenario (LONG):
    Entry MARKET 0.010 @ 50_000. Protective SL STOP_MARKET(49_000, FULL 0.010) +
    TP1 LIMIT(51_000, tp1_close_pct=50 → 0.005) + TP2 LIMIT(52_000, remainder
    0.005). Price touches 51_000 (fat) → TP1 partial closes 0.005 → position 0.005
    → ``_record_native_partial_close`` fires ``_resize_bracket_sl_to_remaining`` →
    ``modify_order(SL, quantity=0.005)`` queued with a LARGE update latency (still
    in-flight). Price then RETREATS to 49_000 through THIN (0.003) quotes → the SL
    STOP triggers with its STALE 0.010 qty and fills multi-slice against the reduced
    0.005 position.

    FAIL-before (Finding A): the stale reduce_only clamp OVERFILLS — the SL closes
    the 0.005 remainder AND opens a naked REVERSE (net != 0). The reverse rides to
    EOD and books a fabricated PnL (Fable measured booked -28.74 vs true ~-0.32).

    PASS-after (fix): a defensive overfill guard flattens any reverse the instant it
    appears, so the net position ends FLAT, quantities conserve, no orphan orders
    ride to EOD, and booked PnL == true Position.realized_pnl.

One ``BacktestEngine`` per process (F3: NautilusTrader's Rust logger is
process-global and panics on a second in-process engine): this file builds a
SINGLE engine and asserts the LONG path (the primary discriminator). The SHORT
mirror is a mechanical sign flip covered by the deterministic fake-cache units.

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest \\
        backend_nautilus/tests/test_native_bracket_latency_sl_overfill_real_engine.py -v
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
from nautilus_trader.backtest.models import LatencyModel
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
from backend_nautilus.backtest.latency import latency_nanos_from_ms
from backend_nautilus.data.catalog_helpers import INSTRUMENT_ID, make_instrument
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.yaml_signal_strategy import (
    YAMLSignalStrategy,
    YAMLSignalStrategyConfig,
)

_QTY = 0.010


class _RealBracketPartialThenSLStrategy(YAMLSignalStrategy):
    """REAL production strategy with ONLY entry bootstrapping overridden.

    The resize (``_resize_bracket_sl_to_remaining``) is NOT overridden: it runs
    REAL, so the in-flight ``modify_order`` under UPDATE latency reproduces the
    overfill race. Every exit fill is handled by the inherited production methods.
    """

    def __init__(self, config: YAMLSignalStrategyConfig, *, direction: str) -> None:
        super().__init__(config)
        self._probe_direction = direction  # "LONG" | "SHORT"
        self._probe_entered = False
        self.exit_fills: list[tuple[float, str, float]] = []  # (px, kind, qty)
        # Net position sampled right AFTER each exit fill was processed by the REAL
        # handler — the flip (net crossing to the opposite sign) is the smoking gun.
        self.net_after_exit_fill: list[float] = []

    def on_start(self) -> None:  # type: ignore[override]
        # Do NOT call super().on_start() (it loads YAML + subscribes 5m/4h bars).
        # __init__ already built the real native ledger + all _native_/_bracket_ state.
        self._instrument_id = INSTRUMENT_ID
        self._native_bracket_exits = True
        self._sim = None
        self.subscribe_trade_ticks(INSTRUMENT_ID)

    def on_trade_tick(self, tick: TradeTick) -> None:  # type: ignore[override]
        if self._probe_entered:
            return
        self._probe_entered = True
        is_long = self._probe_direction == "LONG"
        # Crafted logical position: PARTIAL TP1 (tp1_close_pct=50) + TP2 remainder,
        # so the TP1 fill triggers the production SL resize (the method under test).
        self._current_position = SimpleNamespace(
            direction=self._probe_direction,
            remaining_pct=100.0,
            tp1_hit=False,
            current_sl=49_000.0 if is_long else 51_000.0,
            tp1_price=51_000.0 if is_long else 49_000.0,
            tp2_price=52_000.0 if is_long else 48_000.0,
            exit_config=SimpleNamespace(tp1_close_pct=50.0),
        )
        self._pending_native_entry = {
            "strategy_name": "real_engine_overfill_probe",
            "signal_type": "LONG" if is_long else "SHORT",
            "intended_price": float(tick.price),
            "intended_time": tick.ts_event // 1_000_000,
            "convergence_score": 0,
            "market_mode": "",
            "intended_quantity": _QTY,
        }
        order = self.order_factory.market(
            instrument_id=INSTRUMENT_ID,
            order_side=OrderSide.BUY if is_long else OrderSide.SELL,
            quantity=Quantity.from_str(f"{_QTY:.3f}"),
        )
        self._record_submitted_client_order_id(order)
        self.submit_order(order)

    def on_order_filled(self, event) -> None:  # type: ignore[override]
        is_long = self._probe_direction == "LONG"
        exit_side = OrderSide.SELL if is_long else OrderSide.BUY
        cid = str(event.client_order_id)
        sl_id = str(self._bracket_sl_id) if self._bracket_sl_id is not None else None
        tp1_id = str(self._bracket_tp1_id) if self._bracket_tp1_id is not None else None
        tp2_id = str(self._bracket_tp2_id) if self._bracket_tp2_id is not None else None
        kind = (
            "SL" if cid == sl_id
            else "TP1" if cid == tp1_id
            else "TP2" if cid == tp2_id
            else "?"
        )

        # REAL production fill handling (submit brackets on entry; resize/finalize/
        # guard on exits). This is the code under test.
        super().on_order_filled(event)

        if event.order_side != exit_side:
            return  # entry fill
        self.exit_fills.append((float(event.last_px), kind, float(event.last_qty)))
        try:
            self.net_after_exit_fill.append(
                float(self.portfolio.net_position(INSTRUMENT_ID))
            )
        except Exception:
            pass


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


def _run(direction: str) -> _RealBracketPartialThenSLStrategy:
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.00055)

    # LARGE update (modify) latency: the SL-resize modify_order stays in-flight for
    # ~10s of sim time — long enough that price reaches the SL (a few 1s ticks after
    # the TP1 partial) BEFORE the shrink applies, so the SL fires at its STALE full
    # qty. cancel latency is also non-zero (mirrors the sibling test). Assert the
    # model is actually attached so the test can never silently fall back to zero.
    latency_kwargs = latency_nanos_from_ms(0.0, update_ms=10_000.0, cancel_ms=500.0)
    assert latency_kwargs is not None, "latency must produce a LatencyModel"

    engine = BacktestEngine(config=BacktestEngineConfig(
        trader_id=TraderId("BRACKET-OVERFILL-001"),
        logging=LoggingConfig(log_level="ERROR"),
    ))
    engine.add_venue(
        venue=Venue("BINANCE"),
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        base_currency=USDT,
        starting_balances=[Money(100_000.0, USDT)],
        default_leverage=Decimal("5"),
        latency_model=LatencyModel(**latency_kwargs),
    )
    engine.add_instrument(instrument)

    cfg = BacktestConfig(strategy_file="", initial_capital=1_000.0, leverage=5)
    strat = _RealBracketPartialThenSLStrategy(
        YAMLSignalStrategyConfig(
            strategies_dir="backend/signals/strategies",
            registry=RegistryAdapter(),
            backtest_config=cfg,
            execution_mode="nautilus_trade_fill",
        ),
        direction=direction,
    )
    engine.add_strategy(strat)

    is_long = direction == "LONG"
    _FAT = 1.000
    _THIN = 0.003
    tp1_level = 51_000.0 if is_long else 49_000.0
    sl_level = 49_000.0 if is_long else 51_000.0
    retreat = (
        [50_500.0, 50_000.0, 49_500.0] if is_long else [49_500.0, 50_000.0, 50_500.0]
    )
    # After the SL fires, price runs FAR AWAY from the SL (LONG: up to 55_000) and
    # stays there to end-of-data. FAIL-before: the naked reverse (a SHORT after a
    # LONG entry) rides this adverse move and is force-closed at EOD, booking a
    # FABRICATED loss (~ -30 on 0.005 * 6_000) — the Fable -28.74-vs-true class.
    # PASS-after: the guard flattens the reverse AT the SL the instant it appears,
    # so these runaway ticks act on a FLAT position and change nothing.
    runaway = [55_000.0] if is_long else [43_000.0]

    # Entry + protect settle (fat) → TP1 partial fills fat (one event, 0.005) →
    # price retreats → SL fires and fills across MANY THIN slices (the multi-slice
    # path that exposes the stale reduce_only clamp) while the resize modify is
    # still in-flight (update latency 10s >> the few seconds to reach the SL) →
    # price then runs away so a surviving reverse would book a large fabricated PnL.
    prices_sizes = (
        [(50_000.0, _FAT), (50_000.0, _FAT), (50_000.0, _FAT)]
        + [(tp1_level, _FAT)]
        + [(p, _FAT) for p in retreat]
        + [(sl_level, _THIN)] * 8
        + [(p, _FAT) for p in runaway] * 3
    )
    ticks, quotes = _mk_data(prices_sizes)
    engine.add_data(ticks)
    engine.add_data(quotes)
    engine.run()

    strat._probe_net_position = float(engine.portfolio.net_position(INSTRUMENT_ID))
    strat._probe_open_orders = list(engine.cache.orders_open(instrument_id=INSTRUMENT_ID))
    strat._probe_true_realized = sum(
        float(p.realized_pnl) for p in engine.cache.positions()
        if p.realized_pnl is not None
    )
    engine.dispose()
    return strat


def _booked_realized(strat: _RealBracketPartialThenSLStrategy) -> float:
    total = 0.0
    for t in strat.native_trade_history:
        if t.get("status") == "CLOSED" and t.get("realized_pnl") is not None:
            total += float(t["realized_pnl"])
    return total


def _analytic_faithful_pnl(taker_fee: float = 0.00055) -> float:
    """Real-Binance-faithful PnL for the LONG scenario: TP1 sells 0.005 @51_000
    (+5 gross), the reduce-only SL sells the 0.005 remainder @49_000 (-5 gross), and
    fees are paid on the entry 0.010 @50_000 + TP1 0.005 @51_000 + SL 0.005 @49_000.
    Real Binance strictly caps reduce-only (NO flip), so this is the whole trade."""
    gross = 0.005 * (51_000.0 - 50_000.0) + 0.005 * (49_000.0 - 50_000.0)  # 0.0
    fees = taker_fee * (0.010 * 50_000.0 + 0.005 * 51_000.0 + 0.005 * 49_000.0)
    return gross - fees


def _assert_no_overfill_flip(strat: _RealBracketPartialThenSLStrategy) -> None:
    fills = strat.exit_fills
    assert fills, "no exit fill recorded — the bracket never triggered"

    tp1_qty = sum(q for _, k, q in fills if k == "TP1")
    sl_qty = sum(q for _, k, q in fills if k == "SL")
    assert tp1_qty > 0.0, f"TP1 partial never filled: {fills}"
    assert sl_qty > 0.0, f"SL never filled: {fills}"

    # 0) SCENARIO VALIDITY: the stale-clamp overfill actually fired — an SL slice
    #    momentarily took net PAST flat into a reverse. If this is not observed the
    #    latency/thin-quote scenario did not exercise the bug at all.
    assert min(strat.net_after_exit_fill) < -1e-9, (
        "scenario did not reproduce the overfill: net never crossed below flat on an "
        f"SL slice (samples={strat.net_after_exit_fill}); the latency race did not fire"
    )
    # The guard must have fired a compensating flatten in response.
    assert strat._native_compensating_close_ids, (
        "overfill occurred but NO defensive flatten was submitted — the guard did not "
        "engage (this is the FAIL-before state: naked reverse left open)"
    )

    # 1) INVARIANT (end-state): after the full SL sequence + defensive flatten the
    #    net position is FLAT — NEVER a surviving naked reverse. FAIL-before: net
    #    stays at the overfilled reverse (e.g. -0.005) and rides to EOD.
    assert strat._probe_net_position == 0.0, (
        f"position not flat at end — net={strat._probe_net_position} (naked reverse "
        f"left open by the stale-clamp overfill)"
    )

    # 2) No orphan/working orders ride to EOD.
    assert not strat._probe_open_orders, (
        f"orphan/working orders left at end: {strat._probe_open_orders}"
    )
    assert strat.native_orphan_fills == [], (
        f"orphan fills recorded: {strat.native_orphan_fills}"
    )

    # 3) Every ledger trade row is CLOSED at a bracket level (TP1 51_000 / SL 49_000),
    #    NONE riding to the runaway EOD price (55_000) with a fabricated PnL.
    closed = [t for t in strat.native_trade_history if t.get("status") == "CLOSED"]
    assert closed, "no CLOSED ledger row — the trade never finalized"
    assert len(closed) == len(strat.native_trade_history), (
        f"an OPEN ledger row rode to EOD: {strat.native_trade_history}"
    )

    # 4) Booked ledger PnL is the REAL-BINANCE-FAITHFUL value (TP1 +5, SL -5, fees),
    #    a small number — NOT the fabricated ride-to-EOD loss (~ -30 on 0.005*6_000).
    #    (NB: the engine's raw cross-position realized is itself polluted by the
    #    transient overfill+unwind artifact, so the LEDGER — which books the faithful
    #    reduce-only outcome — is the correct fidelity reference here, not
    #    engine.realized_pnl.)
    booked = _booked_realized(strat)
    assert abs(booked) < 5.0, (
        f"booked PnL {booked} is not the small faithful value — a fabricated "
        f"ride-to-EOD reverse PnL likely survived"
    )
    assert abs(booked - _analytic_faithful_pnl()) < 0.05, (
        f"booked PnL {booked} != real-Binance-faithful {_analytic_faithful_pnl()} "
        f"(TP1 +5 / SL -5 / fees); the overfill unwind was not fidelity-clean"
    )

    # 5) PER-ROW QUANTITY CONSERVATION (Sonnet finding #3, r3): the terminal SL leg
    #    fires at its STALE full qty (0.010) and OVERFILLS the 0.005 remainder; the
    #    compensating flatten unwinds the 0.005 overfill (ledger-neutral). The SL
    #    ledger row must therefore record only the qty that actually closed THAT
    #    trade (its 0.005 remainder), NOT the inflated stale 0.010. Invariant:
    #    entry qty (0.010) == sum(exit_fill_quantity across the trade's rows).
    #    FAIL-before: 0.005 (TP1) + 0.010 (SL, stale) = 0.015. PASS-after: 0.010.
    total_entry_qty = sum(
        float(t.get("entry_quantity") or 0.0) for t in closed
    )
    total_exit_qty = sum(
        float(t.get("exit_fill_quantity") or 0.0) for t in closed
    )
    assert abs(total_entry_qty - _QTY) < 1e-9, (
        f"entry qty across rows {total_entry_qty} != {_QTY} (the split itself is off)"
    )
    assert abs(total_exit_qty - _QTY) < 1e-9, (
        f"exit_fill_quantity conservation broken: sum(exit_fill_quantity)="
        f"{total_exit_qty} but entry qty={_QTY}. The terminal SL row recorded the "
        f"stale/overfilling qty instead of the true remainder that closed the trade "
        f"(FAIL-before ~= 0.015)."
    )


def test_partial_tp1_then_sl_overfill_flip_real_engine_long() -> None:
    """LONG, real BacktestEngine + LatencyModel(update=10s, cancel=500ms): a partial
    TP1 (tp1_close_pct=50) resizes the SL while the modify is in-flight; the SL then
    fires at its stale full qty and overfills into a transient naked reverse. The
    defensive guard must flatten it immediately so the position ends FLAT, nothing
    rides to the runaway EOD price, and booked PnL is the faithful reduce-only
    outcome — NOT a fabricated loss."""
    strat = _run("LONG")
    _assert_no_overfill_flip(strat)
