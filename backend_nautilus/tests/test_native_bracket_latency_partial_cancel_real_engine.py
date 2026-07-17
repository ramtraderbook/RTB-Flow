"""PERMANENT real-engine regression for BUG 1 (CRITICAL fidelity): a terminal
bracket leg that PARTIALLY fills its first slice must NOT prematurely cancel the
SL; on a price retreat the SL stays ACTIVE and the remainder closes AT the SL.

Why this file exists (judgment-day R2 rigor gap):
    BUG 1 was found by an ad-hoc, throwaway real-``BacktestEngine`` +
    ``LatencyModel`` probe, but the COMMITTED regression
    (``test_native_bracket_terminal_leg_premature_cancel.py``) drives the real
    ``on_order_filled`` through a fake-cache / ``__new__`` harness with a
    controllable ``is_closed`` flag. That harness proves the branch logic but
    never exercises the *real* Nautilus SimulatedExchange fill/cancel/latency
    semantics that produced the bug in the first place. This file locks the
    critical with the SAME rigor that FOUND it: a real ``BacktestEngine``, a real
    ``LatencyModel`` with non-zero cancel latency, thin (~0.002) trade liquidity
    at the terminal-leg level, and — crucially — the REAL
    ``YAMLSignalStrategy.on_order_filled`` / ``_submit_protective_orders`` /
    ``_cancel_bracket_orders`` / ``_record_native_partial_close`` handling every
    fill. It is NOT a mirror probe: the strategy under test subclasses the
    production strategy and overrides ONLY entry bootstrapping (``on_start`` +
    the first-tick forced entry, per mem #2493), delegating ALL exit-fill
    handling to the inherited production methods.

Scenario (LONG; SHORT mirror below):
    Entry MARKET 0.010 @ 50_000. Protective SL STOP_MARKET(49_000, full qty) +
    TP1 LIMIT(51_000, full qty — ``tp1_close_pct=100`` → TP1 is a TERMINAL leg,
    ``_bracket_close_pct=100``). Price touches 51_000 with a THIN 0.002 trade so
    the terminal TP1 only PARTIALLY fills its first slice; price then RETREATS
    and falls to the SL at 49_000.

    FAIL-before (BUG 1): ``on_order_filled`` fired ``_cancel_bracket_orders()`` on
    the terminal leg's FIRST fill event → the SL is cancelled while the position
    is still open → the surviving remainder rides UNPROTECTED to the end of data
    (max_hold / EOD) at an arbitrary price the real system (SL intact) never
    takes → ``net_position != 0`` at the end, no stop_loss fill at 49_000.

    PASS-after (fix, commit 52887b8a): the sibling-cancel is deferred until the
    terminal leg's own order ``is_closed`` (position actually flattened). On the
    partial first slice the SL stays ACTIVE (and is resized to the remainder by
    ``_record_native_partial_close``); the SL then fills the remainder AT 49_000
    and the position ends FLAT with zero orphan/working orders.

One ``BacktestEngine`` per process (F3: NautilusTrader's Rust logger is
process-global and panics on a second in-process engine), so this file builds a
SINGLE engine and asserts the LONG path — the primary discriminator. The SHORT
mirror is covered by the deterministic fake-cache unit
``test_partial_tp2_first_slice_keeps_sl_active_short``.

Scope note (honest): the production SL-resize (mem #2558) ``modify_order``s the
resting SL down to the remainder on every TP1 partial, and empirically that
modify re-runs the venue match cycle and DRAINS a touched terminal LIMIT to a
full TP close in a synthetic thin feed — which would prevent staging a partial
that survives to the SL. That resize is ORTHOGONAL to BUG 1 (a different method),
so this test neutralizes it in the subclass (see ``_resize_bracket_sl_to_remaining``
override) to keep the terminal leg a genuine PARTIAL. Everything under test — the
``on_order_filled`` sibling-cancel gate, ``_cancel_bracket_orders``,
``_bracket_leg_order_is_closed`` — runs REAL against real Nautilus fills.

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest \\
        backend_nautilus/tests/test_native_bracket_latency_partial_cancel_real_engine.py -v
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
from nautilus_trader.model.identifiers import ClientOrderId, TradeId, TraderId, Venue
from nautilus_trader.model.objects import Money, Price, Quantity

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.latency import latency_nanos_from_ms
from backend_nautilus.data.catalog_helpers import INSTRUMENT_ID, make_instrument
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.models import Signal, SignalType
from backend_nautilus.signals.yaml_signal_strategy import (
    YAMLSignalStrategy,
    YAMLSignalStrategyConfig,
)

_QTY = 0.010


class _RealBracketEntryStrategy(YAMLSignalStrategy):
    """REAL production strategy with ONLY entry bootstrapping overridden.

    Per mem #2493: to drive the production order-submission + ledger + bracket
    path deterministically WITHOUT wiring the full signal/indicator pipeline,
    subclass ``YAMLSignalStrategy``, force a crafted ``_current_position`` and a
    plain MARKET entry on the first tick, and let the inherited production
    ``on_order_filled`` submit + manage the protective bracket. Every exit fill
    is handled by the REAL inherited methods — this is NOT a re-implementation.
    """

    def __init__(self, config: YAMLSignalStrategyConfig, *, direction: str) -> None:
        super().__init__(config)
        self._probe_direction = direction  # "LONG" | "SHORT"
        self._probe_entered = False
        # Observations for the assertions.
        self.exit_fills: list[tuple[float, str, float]] = []  # (px, kind, qty)
        # SL working-state snapshots taken right AFTER each terminal-leg partial
        # fill was processed by the real handler: True == SL still active.
        self.sl_active_after_partial: list[bool] = []

    # -- isolate BUG 1 from the orthogonal SL-resize (mem #2558) ------------------
    def _resize_bracket_sl_to_remaining(self, remaining) -> None:  # type: ignore[override]
        """Neutralize the SL-qty resize for THIS test only.

        The production SL-resize (mem #2558) ``modify_order``s the resting SL down
        to the confirmed remainder on every TP1 partial. Empirically that modify
        re-runs the SimulatedExchange match cycle against the terminal level, which
        DRAINS a touched terminal LIMIT to a full close in a synthetic thin feed —
        making the "partial terminal slice, price retreats to the SL" scenario
        impossible to stage. The resize is ORTHOGONAL to BUG 1 (it lives in
        ``_record_native_partial_close``, not the ``on_order_filled`` sibling-cancel
        gate under test). Suppressing it here lets the terminal leg stay a genuine
        PARTIAL so the SL can protect and close the remainder — while the REAL
        ``on_order_filled`` / ``_cancel_bracket_orders`` / ``_bracket_leg_order_is_closed``
        still run against real Nautilus fills. The SL is submitted at the full qty
        and closes the remainder in ONE fat-quote event, so ``reduce_only`` caps it
        correctly (mem #2470 single-event case) — no overfill masking.
        """
        return

    # -- entry bootstrapping only (no signal pipeline) ----------------------------
    def on_start(self) -> None:  # type: ignore[override]
        # Deliberately do NOT call super().on_start(): that loads YAML strategies
        # and subscribes to 5m/4h bars for the full evaluate() pipeline. Here we
        # force a deterministic entry instead. __init__ already built the real
        # native ledger + all _native_* / _bracket_* state.
        self._instrument_id = INSTRUMENT_ID
        self._native_bracket_exits = True
        self._sim = None
        self.subscribe_trade_ticks(INSTRUMENT_ID)

    def on_trade_tick(self, tick: TradeTick) -> None:  # type: ignore[override]
        if self._probe_entered:
            return
        self._probe_entered = True

        is_long = self._probe_direction == "LONG"
        # Crafted logical position (terminal TP1: tp1_close_pct=100, no TP2). The
        # production bracket path reads these attributes via getattr, so a
        # SimpleNamespace is faithful data — the code under test is the fill
        # handling, not this container (matches the proven unit-test harness).
        self._current_position = SimpleNamespace(
            direction=self._probe_direction,
            remaining_pct=100.0,
            tp1_hit=False,
            current_sl=49_000.0 if is_long else 51_000.0,
            tp1_price=51_000.0 if is_long else 49_000.0,
            tp2_price=None,
            exit_config=SimpleNamespace(tp1_close_pct=100.0),
        )
        # Pending-entry metadata the real on_order_filled reads to build the trade
        # row and to size the protective orders to the FULL intended position.
        self._pending_native_entry = {
            "strategy_name": "real_engine_probe",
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

    # -- observation only: delegate to the REAL handler, then snapshot -----------
    def on_order_filled(self, event) -> None:  # type: ignore[override]
        is_long = self._probe_direction == "LONG"
        exit_side = OrderSide.SELL if is_long else OrderSide.BUY
        cid = str(event.client_order_id)
        # Capture the leg kind BEFORE the real handler runs (it clears bracket ids
        # on a full close).
        sl_id = str(self._bracket_sl_id) if self._bracket_sl_id is not None else None
        tp1_id = str(self._bracket_tp1_id) if self._bracket_tp1_id is not None else None
        kind = "SL" if cid == sl_id else ("TP1" if cid == tp1_id else "?")

        # REAL production fill handling (submit brackets on entry; resize/finalize
        # /cancel on exits). This is the code under test.
        super().on_order_filled(event)

        if event.order_side != exit_side:
            return  # entry fill — nothing to record
        self.exit_fills.append((float(event.last_px), kind, float(event.last_qty)))

        # If this was a partial TP1 (terminal leg) slice and the position is still
        # open, snapshot whether the SL survived (BUG 1: it must stay ACTIVE).
        net = float(self.portfolio.net_position(INSTRUMENT_ID))
        if kind == "TP1" and net != 0.0:
            sl_now = self._bracket_sl_id
            active = False
            if sl_now is not None:
                try:
                    o = self.cache.order(ClientOrderId(str(sl_now)))
                    active = o is not None and not o.is_closed
                except Exception:
                    active = False
            self.sl_active_after_partial.append(active)


def _mk_ticks(
    trade_ps: list[tuple[float, float]],
    quote_ps: list[tuple[float, float]],
) -> tuple[list, list]:
    """Build parallel trade + quote streams.

    Trades and quotes are decoupled ON PURPOSE at the terminal-leg touch: the
    resting TP1 LIMIT is filled by an aggressing TRADE tick (fill size capped by
    the trade's OWN size — thin → PARTIAL), while the QUOTE at that instant is
    held NON-crossing so it does not top up the LIMIT to a full fill. Everywhere
    else the quote mirrors the trade so the SL STOP triggers (F2).
    """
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
        for i, (p, s) in enumerate(trade_ps)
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
        for i, (p, s) in enumerate(quote_ps)
    ]
    return ticks, quotes


def _run(direction: str) -> _RealBracketEntryStrategy:
    """Build a SINGLE real BacktestEngine with a non-zero cancel-latency
    LatencyModel and run the terminal-leg-partial-then-SL scenario."""
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.00055)

    # Non-zero CANCEL latency: this is the exact knob that makes a premature
    # cancel dangerous (BUG 2) — a cancel command that wins the race against an
    # in-flight fill would truncate it. latency_nanos_from_ms returns kwargs for
    # LatencyModel; assert it is actually attached (non-None) so the test can
    # never silently degrade to the zero-latency baseline.
    latency_kwargs = latency_nanos_from_ms(0.0, cancel_ms=500.0)
    assert latency_kwargs is not None, "cancel latency must produce a LatencyModel"

    engine = BacktestEngine(config=BacktestEngineConfig(
        trader_id=TraderId("BRACKET-LAT-001"),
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
    strat = _RealBracketEntryStrategy(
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
    _THIN = 0.002
    # LONG: entry 50k, terminal TP1 @51k, SL @49k. SHORT: entry 50k, terminal TP1
    # @49k, SL @51k.
    tp_level = 51_000.0 if is_long else 49_000.0
    sl_level = 49_000.0 if is_long else 51_000.0

    # CRITICAL feed design (empirical, mem #2493):
    #   - The resting terminal-leg LIMIT partial-fills against a THIN aggressing
    #     TRADE (size 0.002) whose OWN size CAPS the fill — a genuine partial that
    #     leaves the position open. (A CROSSING QUOTE instead fills the LIMIT in
    #     full regardless of quote size, so it cannot stage a partial.)
    #   - The QUOTE at that instant is held NON-crossing (below the terminal level
    #     for a LONG) so it does not top the LIMIT up.
    #   - The SL STOP (LAST_PRICE) then fires when the TRADE stream reaches the SL
    #     level, closing the surviving remainder in ONE fat-quote event.
    tp_quote = 50_900.0 if is_long else 49_100.0  # non-crossing quote at TP touch
    retreat = (
        [50_500.0, 50_000.0, 49_500.0] if is_long else [49_500.0, 50_000.0, 50_500.0]
    )
    trade_ps = (
        [(50_000.0, _FAT), (50_000.0, _FAT), (50_000.0, _FAT)]  # entry + protect
        + [(tp_level, _THIN)]                                   # terminal TP1 partial
        + [(p, _FAT) for p in retreat]                          # price retreats
        + [(sl_level, _FAT), (sl_level, _FAT), (sl_level, _FAT)]  # SL fires + fills
    )
    quote_ps = list(trade_ps)
    quote_ps[3] = (tp_quote, _THIN)  # non-crossing quote at the TP touch
    ticks, quotes = _mk_ticks(trade_ps, quote_ps)
    engine.add_data(ticks)
    engine.add_data(quotes)
    engine.run()
    strat._probe_net_position = float(engine.portfolio.net_position(INSTRUMENT_ID))
    strat._probe_open_orders = list(engine.cache.orders_open(instrument_id=INSTRUMENT_ID))
    engine.dispose()
    return strat


def _assert_bug1_invariants(strat: _RealBracketEntryStrategy, sl_level: float) -> None:
    fills = strat.exit_fills
    assert fills, "no exit fill recorded — the bracket never triggered"

    # 1) A terminal TP1 leg partially filled its FIRST slice (position still open).
    tp1_fills = [(px, q) for px, k, q in fills if k == "TP1"]
    assert tp1_fills, f"terminal TP1 leg never partially filled: {fills}"
    tp1_qty = sum(q for _, q in tp1_fills)
    assert 0.0 < tp1_qty < _QTY, (
        f"TP1 must be a PARTIAL first slice (0 < qty < {_QTY}); got {tp1_qty} in {fills}"
    )

    # 2) BUG 1: through EVERY partial TP1 slice the SL stayed ACTIVE.
    assert strat.sl_active_after_partial, (
        "no SL snapshot captured on the TP1 partial — scenario did not exercise "
        "the partial-first-slice path"
    )
    assert all(strat.sl_active_after_partial), (
        "BUG 1: the SL was cancelled on a PARTIAL terminal-leg slice (remainder "
        f"left unprotected); snapshots={strat.sl_active_after_partial}"
    )

    # 3) The SL fired and closed the REMAINDER at the SL level (not riding to EOD).
    sl_fills = [(px, q) for px, k, q in fills if k == "SL"]
    assert sl_fills, f"the SL never filled — remainder rode unprotected: {fills}"
    sl_qty = sum(q for _, q in sl_fills)
    assert abs((tp1_qty + sl_qty) - _QTY) < 1e-9, (
        f"quantity not conserved: TP1 {tp1_qty} + SL {sl_qty} != {_QTY} ({fills})"
    )
    for px, _ in sl_fills:
        assert abs(px - sl_level) < 1e-6, (
            f"SL remainder must close AT the SL level {sl_level}, got {px} ({fills})"
        )

    # 4) Position ends FLAT with zero orphan/working orders.
    assert strat._probe_net_position == 0.0, (
        f"position not flat at end — net={strat._probe_net_position} (SL was "
        f"stranded and the remainder never closed)"
    )
    assert not strat._probe_open_orders, (
        f"orphan/working orders left at end: {strat._probe_open_orders}"
    )
    assert strat.native_orphan_fills == [], (
        f"orphan fills recorded: {strat.native_orphan_fills}"
    )


def test_terminal_tp1_partial_keeps_sl_active_real_engine_long() -> None:
    """LONG, real BacktestEngine + LatencyModel(cancel=500ms): a terminal TP1
    (tp1_close_pct=100) partially fills @51_000, price retreats, and the SL
    closes the remainder AT 49_000 with the SL never prematurely cancelled.

    ONE engine per process (F3): this single test builds the only engine in the
    module; the LONG path is the primary discriminator (SHORT is a mechanical
    mirror covered by the fake-cache unit test
    ``test_partial_tp2_first_slice_keeps_sl_active_short``).
    """
    strat = _run("LONG")
    _assert_bug1_invariants(strat, sl_level=49_000.0)
