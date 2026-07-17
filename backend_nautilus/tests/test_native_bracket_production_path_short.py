"""SHORT-side sibling of test_native_bracket_production_path.py.

JD cleanup batch (SUGGESTION, both judges): the SL-resize fix (df0f294,
``_resize_bracket_sl_to_remaining`` — mem #2558) was only permanently regression-
tested on the LONG side. ``_resize_bracket_sl_to_remaining`` itself is direction-
agnostic (it only ever shrinks an order's ``quantity``, never inspects side), but
the end-to-end production wiring (entry SHORT, TP1 BUY partial, SL BUY stop,
``reduce_only`` clamp) was unexercised for a SHORT position. This file drives the
same production-mirroring probe as the LONG test, with SELL/BUY sides swapped and
trigger direction inverted, to certify the identical no-overfill/no-flip property
holds for SHORT.

SEPARATE FILE (F3): NautilusTrader's Rust logger is process-global and panics on a
second in-process ``BacktestEngine`` — each test file that builds an engine must
run as its own pytest process/file; keep this test isolated from
test_native_bracket_production_path.py (which already builds one).

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_native_bracket_production_path_short.py -v
"""
from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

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
    TriggerType,
)
from nautilus_trader.model.identifiers import TradeId, TraderId, Venue
from nautilus_trader.model.objects import Money, Price, Quantity
from nautilus_trader.trading.strategy import Strategy, StrategyConfig

from backend_nautilus.data.catalog_helpers import INSTRUMENT_ID, make_instrument

_QTY = "0.010"


class _ProductionMirrorProbeShort(Strategy):
    """SHORT-side mirror of ``_ProductionMirrorProbe``: entry SELL, protective
    orders BUY (SL STOP_MARKET above entry + TP1/TP2 LIMIT below entry), and the
    same ``_resize_bracket_sl_to_remaining``-mirroring resize-on-partial gate,
    gated identically to production (only on a genuine partial-exit-fill
    PositionChanged, never on entry-growth, never re-firing on the SL's own fill)."""

    def __init__(self, sl: float, tp1: float, tp2: float) -> None:
        super().__init__(config=StrategyConfig(strategy_id="PROD-MIRROR-SHORT"))
        self._sl, self._tp1, self._tp2 = sl, tp1, tp2
        self._entered = False
        self._protected = False
        self._sl_id = None
        self._tp1_id = None
        self._tp2_id = None
        self.exit_fills: list[tuple[float, str, float]] = []  # (price, kind, qty)
        self.position_opens: list[float] = []  # signed qty of each PositionOpened
        self._last_exit_kind: str | None = None

    def on_start(self) -> None:
        self.subscribe_trade_ticks(INSTRUMENT_ID)

    def on_trade_tick(self, tick: TradeTick) -> None:
        if not self._entered:
            self._entered = True
            self.submit_order(self.order_factory.market(
                instrument_id=INSTRUMENT_ID, order_side=OrderSide.SELL,
                quantity=Quantity.from_str(_QTY),
            ))

    def on_position_changed(self, event) -> None:  # type: ignore[override]
        # Same gate as the LONG mirror (test_native_bracket_production_path.py):
        # only resize on a genuine partial-exit-fill PositionChanged (a pending
        # exit reason was just recorded), and never on the SL's own fill.
        if self._last_exit_kind is None or self._last_exit_kind == "SL":
            return
        if self._sl_id is None:
            return
        order = self.cache.order(self._sl_id)
        if order is None or order.is_closed:
            return
        remaining = Quantity.from_str(f"{float(event.quantity):.3f}")
        if float(order.quantity) <= float(remaining):
            return
        self.modify_order(order, quantity=remaining)

    def on_position_opened(self, event) -> None:  # type: ignore[override]
        self.position_opens.append(float(event.quantity))
        if self._protected:
            return
        self._protected = True
        # SHORT: SL is a BUY STOP_MARKET triggered ABOVE entry (price rising
        # against the short); TP1/TP2 are BUY LIMIT orders BELOW entry.
        sl = self.order_factory.stop_market(
            instrument_id=INSTRUMENT_ID, order_side=OrderSide.BUY,
            quantity=Quantity.from_str("0.010"),
            trigger_price=Price.from_str(f"{self._sl:.1f}"),
            trigger_type=TriggerType.LAST_PRICE, reduce_only=True,
        )
        tp1 = self.order_factory.limit(
            instrument_id=INSTRUMENT_ID, order_side=OrderSide.BUY,
            quantity=Quantity.from_str("0.005"),
            price=Price.from_str(f"{self._tp1:.1f}"), reduce_only=True,
        )
        tp2 = self.order_factory.limit(
            instrument_id=INSTRUMENT_ID, order_side=OrderSide.BUY,
            quantity=Quantity.from_str("0.005"),
            price=Price.from_str(f"{self._tp2:.1f}"), reduce_only=True,
        )
        self._sl_id, self._tp1_id, self._tp2_id = (
            sl.client_order_id, tp1.client_order_id, tp2.client_order_id,
        )
        self.submit_order(sl)
        self.submit_order(tp1)
        self.submit_order(tp2)

    def on_order_filled(self, event) -> None:  # type: ignore[override]
        if event.order_side != OrderSide.BUY:
            return  # entry SELL
        cid = event.client_order_id
        kind = "SL" if cid == self._sl_id else (
            "TP1" if cid == self._tp1_id else ("TP2" if cid == self._tp2_id else "?")
        )
        self.exit_fills.append((float(event.last_px), kind, float(event.last_qty)))
        self._last_exit_kind = kind

    def on_position_closed(self, event) -> None:  # type: ignore[override]
        for cid in (self._sl_id, self._tp1_id, self._tp2_id):
            if cid is None:
                continue
            order = self.cache.order(cid)
            if order is not None and not order.is_closed:
                self.cancel_order(order)
        self._sl_id = self._tp1_id = self._tp2_id = None


def _build_engine(probe: Strategy, prices: list[float]) -> BacktestEngine:
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.00055)
    engine = BacktestEngine(config=BacktestEngineConfig(
        trader_id=TraderId("PROD-PATH-SHORT-001"),
        logging=LoggingConfig(log_level="ERROR"),
    ))
    engine.add_venue(
        venue=Venue("BINANCE"), oms_type=OmsType.NETTING, account_type=AccountType.MARGIN,
        base_currency=USDT, starting_balances=[Money(100_000.0, USDT)],
        default_leverage=Decimal("5"),
    )
    engine.add_instrument(instrument)
    engine.add_strategy(probe)
    ts = 1_700_000_000_000_000_000
    ticks = [TradeTick(
        instrument_id=INSTRUMENT_ID, price=Price.from_str(f"{p:.1f}"),
        size=Quantity.from_str("1.000"), aggressor_side=AggressorSide.SELLER,
        trade_id=TradeId(f"T-{i:04d}"), ts_event=ts + i * 1_000_000_000,
        ts_init=ts + i * 1_000_000_000,
    ) for i, p in enumerate(prices)]
    # Synthetic quotes so the SL STOP_MARKET triggers (F2 resolution). Thin size
    # (0.003) reproduces the multi-slice fill path, exactly like the LONG test.
    quotes = [QuoteTick(
        instrument_id=INSTRUMENT_ID, bid_price=Price.from_str(f"{p:.1f}"),
        ask_price=Price.from_str(f"{p:.1f}"), bid_size=Quantity.from_str("0.003"),
        ask_size=Quantity.from_str("0.003"), ts_event=ts + i * 1_000_000_000,
        ts_init=ts + i * 1_000_000_000,
    ) for i, p in enumerate(prices)]
    engine.add_data(ticks)
    engine.add_data(quotes)
    return engine


def test_production_path_short_partial_tp1_then_sl_no_tp2_orphan() -> None:
    """SHORT-side counterpart of
    test_native_bracket_production_path.py::test_production_path_partial_tp1_then_sl_no_tp2_orphan.

      1. Entry SELL 0.010 at 50000 (SHORT).
      2. TP1 BUY LIMIT (partial, 0.005) fills when price falls to 49000 →
         remaining SHORT position 0.005.
      3. SL BUY STOP fires on the REMAINDER when price RISES to 51000 → position
         flat. Under the thin (0.003) synthetic-quote feed the triggered STOP
         becomes a MARKET order and fills across MULTIPLE slices — the exact
         property mem #2558 certifies: the SL, submitted at the full 0.010 and
         resized DOWN to the remainder via ``_resize_bracket_sl_to_remaining`` on
         the TP1 partial, must close EXACTLY 0.005 — never overfill into a naked
         LONG flip.
      4. Price then FALLS to the TP2 level (48000) — TP2 must NOT fill (cancelled
         on the full close); ``reduce_only`` is the backstop.
    """
    probe = _ProductionMirrorProbeShort(sl=51_000.0, tp1=49_000.0, tp2=48_000.0)
    engine = _build_engine(probe, prices=(
        [50_000.0, 50_000.0, 50_000.0]   # entry settles
        + [49_000.0] * 4                 # TP1 partial (0.005) fills
        + [49_500.0, 50_500.0]
        + [51_000.0] * 4                 # rise to SL; remainder fills across slices
        + [51_050.0]
        + [48_000.0, 48_000.0]           # fall to TP2 level — must NOT orphan-fill
    ))
    engine.run()
    net_position = float(engine.portfolio.net_position(INSTRUMENT_ID))
    engine.dispose()

    kinds_seen = [k for _, k, _ in probe.exit_fills]
    assert set(kinds_seen) == {"TP1", "SL"}, (
        f"unexpected exit kinds {probe.exit_fills}: expected only TP1 + SL (no TP2 "
        f"orphan on the flat account)."
    )
    assert kinds_seen == sorted(kinds_seen, key=lambda k: {"TP1": 0, "SL": 1}[k]), (
        f"TP1 must fully precede SL, got {kinds_seen}."
    )
    tp1_qty = sum(q for _, k, q in probe.exit_fills if k == "TP1")
    sl_qty = sum(q for _, k, q in probe.exit_fills if k == "SL")
    # The SL (a triggered STOP -> MARKET order) is the multi-slice leg — this is
    # the condition that exposed the overfill bug (mem #2558). Pin it so a future
    # quote-feed change can't silently stop certifying the multi-slice property.
    sl_slices = sum(1 for _, k, _ in probe.exit_fills if k == "SL")
    assert sl_slices > 1, (
        f"SL should fill across MULTIPLE slices (the overfill-exposing condition), "
        f"got {sl_slices} — the multi-slice property is no longer exercised."
    )
    assert abs(tp1_qty - 0.005) < 1e-9, f"TP1 should close exactly 0.005, got {tp1_qty}"
    # FIDELITY REGRESSION (mem #2558), SHORT side: the SL, submitted at the full
    # 0.010 and resized to the remainder on the TP1 partial, must close EXACTLY
    # the surviving 0.005 — never the stale full 0.010 that overfills and flips
    # into a naked LONG.
    assert abs(sl_qty - 0.005) < 1e-9, (
        f"SL overfilled: expected exactly 0.005 (the post-TP1 remainder), got {sl_qty}. "
        f"A larger aggregate is the reduce_only stale-clamp overfill (mem #2558)."
    )
    # No naked reverse position: the account is FLAT and only ONE position ever
    # opened (a naked LONG flip would show a second PositionOpened / non-zero net).
    assert net_position == 0.0, (
        f"position not flat after SL — net={net_position} (naked reverse from overfill)."
    )
    assert len(probe.position_opens) == 1, (
        f"a reverse position was opened (overfill+flip): opens={probe.position_opens}."
    )
